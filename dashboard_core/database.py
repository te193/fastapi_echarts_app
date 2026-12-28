"""Database configuration and SQL rendering shared by readers and jobs."""
from __future__ import annotations

import configparser
from dataclasses import dataclass
from datetime import date, datetime
import os
from pathlib import Path
import re
import sys
import time

import pymysql

from dashboard_core.runtime import db_ini


@dataclass(frozen=True)
class SchemaConfig:
    target_schema: str
    etl_source_schema: str
    dwd_source_schema: str
    pricing_source_schema: str


def parse_day(value: str) -> date:
    return datetime.strptime(value, "%Y-%m-%d").date()


def connect_with_retry(label: str, **kwargs):
    max_attempts = int(os.getenv("DASHBOARD_DB_CONNECT_ATTEMPTS", "10"))
    permanent_error_codes = {1044, 1045, 1049}
    for attempt in range(1, max_attempts + 1):
        try:
            return pymysql.connect(**kwargs)
        except pymysql.err.OperationalError as exc:
            if exc.args and exc.args[0] in permanent_error_codes:
                raise
            if attempt == max_attempts:
                raise
            print(f"[warn] {label} connection failed: {exc}; retrying...", file=sys.stderr)
            time.sleep(min(30, 3 * attempt))


class ReaderConnections:
    """Shared dashboard settings, separate from the ETL's streaming and retry policy."""

    def __init__(self, config=None):
        target = config["target"] if config and config.has_section("target") else {}
        source = config["source"] if config and config.has_section("source") else {}

        def value(key, legacy, default):
            field = "database" if key == "NAME" else key.lower()
            return os.getenv("DASHBOARD_DB_" + key, os.getenv(legacy, target.get(field, default)))

        self.host = value("HOST", "MYSQL_HOST", "127.0.0.1")
        self.port = int(value("PORT", "MYSQL_PORT", "3306"))
        self.user = value("USER", "MYSQL_USER", "")
        self.password = value("PASSWORD", "MYSQL_PASSWORD", "")
        self.database = value("NAME", "MYSQL_DATABASE", "etl_datasync_test")
        self.charset = os.getenv("DASHBOARD_DB_CHARSET", target.get("charset", "utf8mb4"))
        self.source_host = os.getenv("DASHBOARD_SOURCE_DB_HOST", source.get("host", self.host))
        self.source_port = int(os.getenv("DASHBOARD_SOURCE_DB_PORT", source.get("port", str(self.port))))
        self.source_user = os.getenv("DASHBOARD_SOURCE_DB_USER", source.get("user", self.user))
        self.source_password = os.getenv("DASHBOARD_SOURCE_DB_PASSWORD", source.get("password", self.password))
        self.source_database = os.getenv("DASHBOARD_SOURCE_DB_NAME", source.get("database", "")) or None
        self.source_charset = os.getenv("DASHBOARD_SOURCE_DB_CHARSET", source.get("charset", self.charset))

    def connect(self, autocommit=False, **options):
        return pymysql.connect(host=self.host, port=self.port, user=self.user,
                               password=self.password, database=self.database, charset=self.charset,
                               cursorclass=pymysql.cursors.DictCursor, autocommit=autocommit, **options)

    def source_connect(self, autocommit=True, *, use_database=True, **options):
        return pymysql.connect(host=self.source_host, port=self.source_port, user=self.source_user,
                               password=self.source_password, charset=self.source_charset,
                               database=self.source_database if use_database else None,
                               cursorclass=pymysql.cursors.DictCursor, autocommit=autocommit, **options)


def connect_target():
    return connect_with_retry(
        "target",
        host=os.getenv("DASHBOARD_DB_HOST", os.getenv("MYSQL_HOST", "127.0.0.1")),
        port=int(os.getenv("DASHBOARD_DB_PORT", os.getenv("MYSQL_PORT", "3306"))),
        user=os.getenv("DASHBOARD_DB_USER", os.getenv("MYSQL_USER", "")),
        password=os.getenv("DASHBOARD_DB_PASSWORD", os.getenv("MYSQL_PASSWORD", "")),
        database=os.getenv("DASHBOARD_DB_NAME", os.getenv("MYSQL_DATABASE", "etl_datasync_test")) or None,
        charset=os.getenv("DASHBOARD_DB_CHARSET", "utf8mb4"),
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
        connect_timeout=20,
        read_timeout=3600,
        write_timeout=3600,
    )


def connect_source():
    return connect_with_retry(
        "source",
        host=os.getenv("DASHBOARD_SOURCE_DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DASHBOARD_SOURCE_DB_PORT", "3306")),
        user=os.getenv("DASHBOARD_SOURCE_DB_USER", ""),
        password=os.getenv("DASHBOARD_SOURCE_DB_PASSWORD", ""),
        database=os.getenv("DASHBOARD_SOURCE_DB_NAME", "") or None,
        charset=os.getenv("DASHBOARD_SOURCE_DB_CHARSET", os.getenv("DASHBOARD_DB_CHARSET", "utf8mb4")),
        cursorclass=pymysql.cursors.SSDictCursor,
        autocommit=True,
        connect_timeout=20,
        read_timeout=3600,
        write_timeout=3600,
    )


def ensure_live_source_connection(source_conn) -> None:
    source_conn.ping(reconnect=True)


def clean_identifier(value: str, fallback: str) -> str:
    name = (value or fallback).strip()
    if not re.fullmatch(r"[A-Za-z0-9_]+", name):
        raise SystemExit(f"Unsafe schema name: {name!r}")
    return name


def build_schema_config() -> SchemaConfig:
    default_database = os.getenv("DASHBOARD_DB_NAME", os.getenv("MYSQL_DATABASE", "")) or "etl_datasync"
    return SchemaConfig(
        target_schema=clean_identifier(os.getenv("DASHBOARD_TARGET_SCHEMA", default_database), "etl_datasync"),
        etl_source_schema=clean_identifier(os.getenv("DASHBOARD_ETL_SOURCE_SCHEMA", "etl_datasync"), "etl_datasync"),
        dwd_source_schema=clean_identifier(os.getenv("DASHBOARD_DWD_SOURCE_SCHEMA", "dwd_datasync"), "dwd_datasync"),
        pricing_source_schema=clean_identifier(os.getenv("DASHBOARD_PRICING_SOURCE_SCHEMA", "temporary_dwd"), "temporary_dwd"),
    )


def render_sql(sql: str, schemas: SchemaConfig) -> str:
    rendered = sql
    canonical_create_schema = "create schema if not exists etl_datasync_test"
    legacy_create_schema = "create schema if not exists etl_datasync"
    if canonical_create_schema in rendered:
        rendered = rendered.replace(
            canonical_create_schema,
            f"create schema if not exists {schemas.target_schema}",
        )
    else:
        rendered = rendered.replace(
            legacy_create_schema,
            f"create schema if not exists {schemas.target_schema}",
        )
    rendered = rendered.replace("etl_datasync_test.dashboard_", f"{schemas.target_schema}.dashboard_")
    rendered = rendered.replace("etl_datasync.dashboard_", f"{schemas.target_schema}.dashboard_")
    rendered = rendered.replace("etl_datasync.etl_dispose_", f"{schemas.etl_source_schema}.etl_dispose_")
    rendered = rendered.replace("dwd_datasync.", f"{schemas.dwd_source_schema}.")
    rendered = rendered.replace("temporary_APP.", f"{schemas.pricing_source_schema}.")
    rendered = rendered.replace("temporary_dwd.", f"{schemas.pricing_source_schema}.")
    return rendered


CONFIG_ENV_MAP = {
    "target": {
        "host": "DASHBOARD_DB_HOST",
        "port": "DASHBOARD_DB_PORT",
        "user": "DASHBOARD_DB_USER",
        "password": "DASHBOARD_DB_PASSWORD",
        "database": "DASHBOARD_DB_NAME",
        "charset": "DASHBOARD_DB_CHARSET",
    },
    "source": {
        "host": "DASHBOARD_SOURCE_DB_HOST",
        "port": "DASHBOARD_SOURCE_DB_PORT",
        "user": "DASHBOARD_SOURCE_DB_USER",
        "password": "DASHBOARD_SOURCE_DB_PASSWORD",
        "database": "DASHBOARD_SOURCE_DB_NAME",
        "charset": "DASHBOARD_SOURCE_DB_CHARSET",
    },
}

SCHEMA_ENV_MAP = {
    "target_schema": "DASHBOARD_TARGET_SCHEMA",
    "etl_source_schema": "DASHBOARD_ETL_SOURCE_SCHEMA",
    "dwd_source_schema": "DASHBOARD_DWD_SOURCE_SCHEMA",
    "pricing_source_schema": "DASHBOARD_PRICING_SOURCE_SCHEMA",
}


def is_real_config_value(value: str | None) -> bool:
    if not value:
        return False
    upper_value = value.strip().upper()
    return not (
        upper_value.startswith("REMOTE_")
        or upper_value in {"YOUR_USER", "YOUR_PASSWORD", "CHANGE_ME"}
    )


def apply_database_ini_env(config_path: Path = Path("config/database.ini")) -> None:
    if config_path == Path("config/database.ini"):
        config_path = db_ini(Path.cwd())
    parser = configparser.ConfigParser()
    if not config_path.exists():
        return
    parser.read(config_path, encoding="utf-8")

    for section, option_map in CONFIG_ENV_MAP.items():
        if not parser.has_section(section):
            continue
        for option, env_name in option_map.items():
            value = parser[section].get(option)
            if is_real_config_value(value):
                os.environ.setdefault(env_name, value.strip())

    if parser.has_section("target"):
        target = parser["target"]
        target_schema = target.get("target_schema", "").strip() or target.get("database", "").strip()
        if is_real_config_value(target_schema):
            os.environ.setdefault("DASHBOARD_TARGET_SCHEMA", target_schema)

    if parser.has_section("schemas"):
        for option, env_name in SCHEMA_ENV_MAP.items():
            value = parser["schemas"].get(option)
            if is_real_config_value(value):
                os.environ.setdefault(env_name, value.strip())

    opt_lyt_fallbacks = {
        "DASHBOARD_SOURCE_DB_HOST": "OPT_LYT_DB_HOST",
        "DASHBOARD_SOURCE_DB_PORT": "OPT_LYT_DB_PORT",
        "DASHBOARD_SOURCE_DB_USER": "OPT_LYT_DB_USER",
        "DASHBOARD_SOURCE_DB_PASSWORD": "OPT_LYT_DB_PASSWORD",
    }
    for target_env, source_env in opt_lyt_fallbacks.items():
        if not os.getenv(target_env) and os.getenv(source_env):
            os.environ[target_env] = os.environ[source_env]
