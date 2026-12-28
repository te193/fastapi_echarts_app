"""Evidence for continuing a guarded daily run. Nothing here publishes or repairs facts."""
from __future__ import annotations

from datetime import date, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from dashboard_core.database import build_schema_config, connect_source, connect_target, render_sql
from dashboard_core.runtime import version
from etl.shared_product_inputs import LOCAL_TABLE, RUN_ENV, read_shared_item

SNAPSHOTS = ("restock_snapshot", "inventory_snapshot", "listing_price_snapshot")
RECEIPT = "[input-receipt] "
STAMP = re.compile(r"[0-9]{8}_[0-9]{6}")
PROTOCOL = 1


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


class RowDigest:
    """An order-independent multiset of the actual transferred rows, excluding load timestamps."""
    def __init__(self, columns):
        self.columns = tuple(c for c in columns if c not in ("created_at", "updated_at"))
        self.total = self.count = 0

    def add(self, rows):
        for row in rows:
            self.total += int(_digest([row[c] for c in self.columns]), 16)
            self.count += 1

    def result(self):
        return _digest([self.columns, self.count, self.total])


def _read_rows(conn, sql, params, columns):
    digest = RowDigest(columns)
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        while rows := cursor.fetchmany(1000):
            digest.add(rows)
    if not digest.count:
        raise ValueError("empty snapshot cannot be used for recovery")
    return digest.result()


def _date_option(args, option, default):
    matches = [arg.split("=", 1)[1] if "=" in arg else args[i+1]
               for i, arg in enumerate(args) if arg.split("=", 1)[0] == option]
    if len(matches) > 1:
        raise ValueError(f"重复的日期参数 {option}，请只指定一次")
    return date.fromisoformat(matches[0]) if matches else default


def run_dates(args, today):
    return {"biz_date": _date_option(args, "--biz-date", today - timedelta(days=1)),
            "snapshot_date": _date_option(args, "--snapshot-date", today)}


def pin_dates(args, today):
    args = list(args)
    for name, day in run_dates(args, today).items():
        key = "--" + name.replace("_", "-")
        if not any(arg.split("=")[0] == key for arg in args):
            args.extend((key, day.isoformat()))
    return tuple(args)


def scope(root, args):
    # Capture even uncommitted development changes; never persist credentials, parameters or SQL.
    files = [(p.relative_to(root).as_posix(), sha256(p.read_bytes()).hexdigest())
             for pattern in ("app/**/*.py", "etl/**/*.py", "etl/sql/**/*.sql", "etl/label_local_dictionary.json",
                             "dashboard_core/**/*.py", "sqlcode/**/*.sql", "config/replenishment_*.json")
             for p in sorted(root.glob(pattern))]
    endpoints = [os.getenv(k) for k in (
        "DASHBOARD_DB_HOST", "DASHBOARD_DB_PORT", "DASHBOARD_DB_NAME", "DASHBOARD_TARGET_SCHEMA",
        "DASHBOARD_ETL_SOURCE_SCHEMA", "DASHBOARD_DWD_SOURCE_SCHEMA", "DASHBOARD_PRICING_SOURCE_SCHEMA",
        "DASHBOARD_SOURCE_DB_HOST", "DASHBOARD_SOURCE_DB_PORT", "DASHBOARD_SOURCE_DB_NAME")]
    return _digest([PROTOCOL, version(), args, files, endpoints])


def read_parent(directory: Path, stamp: str):
    if not STAMP.fullmatch(stamp):
        raise ValueError("续跑批次格式应为 YYYYMMDD_HHMMSS")
    path = directory / f"etl_run_summary_{stamp}.json"
    if not path.is_file() or path.is_symlink():
        raise ValueError("找不到续跑批次")
    report = json.loads(path.read_bytes())
    if (not isinstance(report, dict) or report.get("run_stamp") != stamp
            or report.get("dry_run") is not False or report.get("status") not in ("running", "failed")):
        raise ValueError("只能续跑真实的失败批次或已中断的批次")
    return report


def _shared_revision(target, schema):
    item = read_shared_item(target, schema)
    return item, _digest([item["shared_acquisition"], item["columns"], item["partitions"]])


def _local_proof(conn, schemas, params):
    from etl.dashboard_daily_update import STEPS
    _, revision = _shared_revision(conn, schemas.target_schema)
    evidence = [revision]
    with conn.cursor() as cur:
        cur.execute("select @@server_uuid as server_id, database() as db")
        evidence.append(cur.fetchone())
        # Actual published input generations, including same-day replacements.
        cur.execute(f"""select task_name,max(id) as revision from {schemas.target_schema}.dashboard_etl_task_log
            where task_name in ('product_performance_daily','restock_snapshot','inventory_snapshot','listing_price_snapshot')
              and snapshot_date=%(snapshot_date)s and biz_date=%(biz_date)s and status='success'
            group by task_name order by task_name""", params)
        jobs = cur.fetchall()
        if len(jobs) != 4:
            raise ValueError("missing successful dashboard markers")
        evidence.append(jobs)
        cur.execute(f"""select * from {schemas.target_schema}.dashboard_product_consumer_partition
            where consumer_key='product_performance_daily' and dt_date between %(product_start)s and %(biz_date)s
            order by dt_date""", params)
        states = cur.fetchall()
        if not states:
            raise ValueError("missing consumer revision")
        evidence.append(states)
    for name in SNAPSHOTS:
        step = STEPS[name]
        table = render_sql(step.target_table, schemas)
        evidence.append(_read_rows(conn, f"select * from {table} where snapshot_date=%(snapshot_date)s",
                                   params, step.target_columns))
    return _digest(evidence)


def _source_proof(source, schemas, params):
    from etl.dashboard_daily_update import STEPS
    return {name: _read_rows(source, render_sql(STEPS[name].source_select_statement, schemas),
                             params, STEPS[name].target_columns) for name in SNAPSHOTS}


def _check_raw_product(source, target, schemas):
    # Full same-count changes and late corrections must not bypass the original ETL validation.
    from etl.label_local_sources import source_select_sql, source_specs, project_columns, read_metadata
    from etl.label_incremental_sources import read_fingerprint_pair
    item, _ = _shared_revision(target, schemas.target_schema)
    spec = next(s for s in source_specs() if s.local_name == LOCAL_TABLE)
    metadata, indexes = read_metadata(source, spec)
    names = [c["column_name"] for c in project_columns(spec.reference, metadata, indexes)]
    if names != item["columns"]:
        return False
    sql, args = source_select_sql(spec, names)
    live = f"{schemas.target_schema}.{LOCAL_TABLE}"
    remote, local, *_ = read_fingerprint_pair(source, target, spec, names, sql, args, live)
    return remote == local == item["partitions"]


def _check_product_facts(target, schemas, params):
    """Even an in-place edit with unchanged row counts must invalidate the rolling output."""
    from etl.dashboard_daily_update import STEPS
    from etl.product_history_fingerprints import load_fingerprints, local_rows_sql
    from etl.shared_product_inputs import local_product_sql
    step = STEPS["product_performance_daily"]
    sql = local_product_sql(render_sql(step.source_select_statement, schemas),
                            schemas.dwd_source_schema, schemas.target_schema)
    lookup = dict(params, product_start_date=params["product_start"], product_end_date=params["biz_date"],
                  next_product_end_date=params["biz_date"] + timedelta(days=1), product_full_load=0)
    calculated = load_fingerprints(target, sql, lookup)
    stored = load_fingerprints(target, local_rows_sql(render_sql(step.target_table, schemas)), lookup)
    return calculated == stored and params["biz_date"] in stored


def _publication(conn, schemas, day):
    with conn.cursor() as q:
        q.execute(f"""select batch_id, run_stamp, result_rows from {schemas.target_schema}.dashboard_replenishment_publication
                       where snapshot_date=%s""", (day,))
        return q.fetchone()


class Checkpoints:
    """Reuse only the verified input snapshot and an already committed replenishment publication."""
    def __init__(self, root, args, today, parent=None):
        self.parent = parent or {}
        self.full_load = '--product-full-load' in args
        self.schemas = build_schema_config()
        dates = run_dates(args, today)
        self.params = dict(dates, next_snapshot_date=dates["snapshot_date"]+timedelta(days=1))
        from etl.dashboard_daily_update import DEFAULT_PRODUCT_REFRESH_DAYS
        refresh = DEFAULT_PRODUCT_REFRESH_DAYS
        for i, arg in enumerate(args):
            if arg.split("=")[0] == "--product-refresh-days":
                refresh = int(arg.split("=")[1] if "=" in arg else args[i+1])
        self.params["product_start"] = dates["biz_date"] - timedelta(days=refresh-1)
        self.state = {"scope": scope(root, args), "shared_run": os.environ[RUN_ENV]}

    def capture(self, key, log, stamp):
        if self.full_load:
            return
        if key == "dashboard":
            receipts = {}
            for line in log.read_text(encoding="utf8").splitlines():
                if line.startswith(RECEIPT):
                    name, fingerprint = line[len(RECEIPT):].split()
                    receipts[name] = fingerprint
            if set(receipts) == set(SNAPSHOTS):
                with connect_target() as target:
                    proof = _local_proof(target, self.schemas, self.params)
                self.state.update(inputs=receipts, local=proof)
        elif key == "replenishment":
            with connect_target() as target:
                row = _publication(target, self.schemas, self.params["snapshot_date"])
                if row and row["run_stamp"] == stamp:
                    self.state.update(publication=row["batch_id"], result_rows=row["result_rows"])

    def validate(self, emit):
        if self.full_load:
            emit("[续跑] 已指定全量刷新，按完整流程运行。")
            return set()
        old = self.parent.get("checkpoint") or {}
        if old.get("scope") != self.state["scope"]:
            emit("[续跑] 代码、日期、参数或环境不一致，重新运行全部依赖。")
            return set()
        candidates = {s["key"] for s in self.parent["steps"] if s["status"] in ("success", "reused")}
        if not old.get("local") or not old.get("inputs") or "dashboard" not in candidates:
            emit("[续跑] 没有可验证的公共快照，按完整流程运行。")
            return set()
        previous_id = os.environ[RUN_ENV]
        accepted = set()
        try:
            if not re.fullmatch("[0-9a-f]{32}", old.get("shared_run", "")):
                return accepted
            os.environ[RUN_ENV] = old["shared_run"]
            with connect_target() as target, connect_source() as source:
                if old["local"] != _local_proof(target, self.schemas, self.params):
                    return accepted
                with target.cursor() as q:
                    q.execute("set session time_zone='+08:00'")
                with source.cursor() as q:
                    q.execute("set session time_zone='+08:00'")
                    q.execute("set transaction isolation level repeatable read")
                    q.execute("start transaction with consistent snapshot, read only")
                if _source_proof(source, self.schemas, self.params) != old["inputs"]:
                    return accepted
                emit("[续跑] 正在核对共享产品输入与远端逐日指纹。")
                if not _check_raw_product(source, target, self.schemas):
                    return accepted
                emit("[续跑] 正在校验产品日表业务字段。")
                if not _check_product_facts(target, self.schemas, self.params):
                    return accepted
                publication = None
                if old.get("publication") and "replenishment" in candidates:
                    publication = _publication(target, self.schemas, self.params["snapshot_date"])
            # Check the generation a second time after the long scan in a fresh read view.
            with connect_target() as check:
                if old["local"] != _local_proof(check, self.schemas, self.params):
                    return accepted
                if publication and publication != _publication(check, self.schemas, self.params["snapshot_date"]):
                    return accepted
            self.state.update(local=old["local"], inputs=old["inputs"], shared_run=old["shared_run"])
            accepted.add("dashboard")
            if publication and publication["batch_id"] == old["publication"]:
                self.state.update(publication=publication["batch_id"], result_rows=publication["result_rows"])
                accepted.add("replenishment")
            return accepted
        finally:
            if not accepted:
                os.environ[RUN_ENV] = previous_id
