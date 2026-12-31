"""Reconcile label input partitions without transferring unchanged history."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import date, datetime, timedelta, timezone
import hashlib
from itertools import groupby
import json
from time import monotonic, sleep

from pymysql.err import OperationalError

from etl.label_fba_source import NORMALIZATION_VERSION, fba_columns, fba_indexes
from etl.label_local_sql import quote
from etl.label_local_sources import (
    SourceSpec,
    configure_source_keepalive,
    project_columns,
    read_metadata,
    source_select_sql,
    source_specs,
    source_table_ddl,
    validate_source_count,
)
from etl.product_row_delta import (
    ProductDelta, row_hash_sql, stage_product_delta, supports_product_delta,
)


FINGERPRINT_VERSION = "sha256_partition_sums_v1"
DATE_COLUMNS = {
    "dashboard_label_source_performance": "start_date",
    "dashboard_label_source_fba": "create_time",
    "dashboard_label_source_restock": "create_time",
    "dashboard_label_source_inventory": "\u6570\u636e\u65e5\u671f",
    "dashboard_label_source_price_history": "\u6570\u636e\u65e5\u671f",
}


def partition_expression(local_name: str) -> str:
    if local_name in DATE_COLUMNS:
        return (
            f"coalesce(cast(date({quote(DATE_COLUMNS[local_name])}) as char), "
            "'__NULL__')"
        )
    if local_name == "dashboard_label_source_orders":
        return "coalesce(cast(floor(`id` / 50000) as char), '__NULL__')"
    return "'all'"


def fingerprint_sql(spec: SourceSpec, names: list[str], select_sql: str) -> str:
    # JSON preserves nulls, field boundaries and types; two independent 64-bit
    # sums plus count preserve duplicate multiplicity without depending on order.
    row_hash = row_hash_sql(names)
    # The shared product scan is large. Materialize its narrow per-row hash so
    # the optimizer does not inline and recompute JSON/SHA for both hash sums.
    hint = "/*+ NO_MERGE(hashed) */ " if spec.local_name == "dashboard_label_source_performance" else ""
    return (
        f"select {hint}partition_key,count(*) as rows_count,"
        "sum(cast(conv(substr(row_hash,1,16),16,10) as decimal(20,0))) as hash_1,"
        "sum(cast(conv(substr(row_hash,17,16),16,10) as decimal(20,0))) as hash_2 "
        f"from (select {partition_expression(spec.local_name)} as partition_key,"
        f"{row_hash} as row_hash from ({select_sql}) projected) hashed "
        "group by partition_key"
    )


def read_fingerprints(conn, spec, names, select_sql, params=()) -> dict:
    with conn.cursor() as cursor:
        cursor.execute(fingerprint_sql(spec, names, select_sql), params or None)
        return {
            str(row["partition_key"]): {
                "rows": int(row["rows_count"]),
                "hash_1": str(int(row["hash_1"] or 0)),
                "hash_2": str(int(row["hash_2"] or 0)),
            }
            for row in cursor.fetchall()
        }


def read_fingerprint_pair(source, target, spec, names, select_sql, params, live):
    def timed_read(conn, sql, bound=()):
        started = monotonic()
        result = read_fingerprints(conn, spec, names, sql, bound)
        return result, monotonic() - started

    # One reader per connection; the remote snapshot remains open throughout.
    # The context also joins a remote reader if the local scan fails, so the
    # caller can safely roll back/reconnect without racing an active cursor.
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="label-fingerprint") as pool:
        remote_read = pool.submit(timed_read, source, select_sql, params)
        local, local_seconds = timed_read(target, f"select * from {live}")
        remote, remote_seconds = remote_read.result()
    return remote, local, remote_seconds, local_seconds


def changed_partitions(previous: dict, current: dict) -> tuple[str, ...]:
    return tuple(
        key
        for key in sorted(previous.keys() | current.keys())
        if previous.get(key) != current.get(key)
    )


def product_text_dates_are_canonical(source, spec, columns) -> bool:
    if spec.local_name != "dashboard_label_source_performance" or not any(
        column["column_name"] == "start_date" and column["column_type"].lower().startswith("varchar(")
        for column in columns
    ):
        return False
    # Use the same source snapshot as the delta. Binary distinct keeps values
    # that compare equal under the column collation from masking bad dates.
    try:
        with source.cursor() as cursor:
            cursor.execute(
                "select /*+ MAX_EXECUTION_TIME(30000) */ distinct "
                "cast(`start_date` as binary) as raw_date "
                f"from {quote(spec.schema)}.{quote(spec.table)}"
            )
            dates = cursor.fetchall()
    except OperationalError as error:
        if error.args[0] != 3024:
            raise
        return False
    for row in dates:
        raw_date = row["raw_date"]
        if not isinstance(raw_date, bytes):
            return False
        try:
            value = raw_date.decode("ascii")
            if date.fromisoformat(value).isoformat() != value:
                return False
        except ValueError:
            return False
    return bool(dates)


def partition_filter(spec, keys, columns=(), *, canonical_text_dates=False):
    """Use index ranges only where the date representation is proven safe.

    NULL/zero dates and unverified strings still use the canonical partition
    expression. Keep fingerprint identities unchanged.
    """
    column = DATE_COLUMNS.get(spec.local_name)
    if spec.local_name == "dashboard_label_source_orders":
        column = "id"
    kind = next(
        (c["column_type"].lower().split("(")[0].split()[0]
         for c in columns if c["column_name"] == column), ""
    )
    temporal = kind in {"date", "datetime", "timestamp"}
    iso_text = (
        canonical_text_dates
        and spec.local_name == "dashboard_label_source_performance"
        and kind == "varchar"
    )
    integral = column == "id" and kind in {
        "tinyint", "smallint", "mediumint", "int", "bigint",
    }
    clauses, params, fallback = [], [], []
    for key in keys:
        try:
            if temporal or iso_text:
                start = date.fromisoformat(key)
                end = start + timedelta(days=1)
                if key != start.isoformat():
                    raise ValueError("noncanonical date")
                if iso_text:
                    start, end = start.isoformat(), end.isoformat()
            elif integral:
                bucket = int(key)
                if key != str(bucket):
                    raise ValueError("noncanonical bucket")
                start, end = bucket * 50000, (bucket + 1) * 50000
            else:
                fallback.append(key)
                continue
        except (ValueError, OverflowError):
            fallback.append(key)
            continue
        clauses.append(f"({quote(column)} >= %s and {quote(column)} < %s)")
        params.extend((start, end))
    if fallback:
        placeholders = ",".join("%s" for _ in fallback)
        clauses.append(f"{partition_expression(spec.local_name)} in ({placeholders})")
        params.extend(fallback)
    return "(" + " or ".join(clauses) + ")" if clauses else "0=1", tuple(params)


def delta_select_sql(spec, names, keys, *, raw_fba_date, columns=(), canonical_text_dates=False):
    sql, params = source_select_sql(spec, names, raw_fba_date=raw_fba_date)
    if not params:
        sql = sql.replace("%", "%%")
    predicate, partition_params = partition_filter(spec, keys, columns, canonical_text_dates=canonical_text_dates)
    return (
        f"select * from ({sql}) projected where {predicate}",
        (*params, *partition_params),
    )


def validate_delta(expected: dict, actual: dict, keys) -> None:
    wanted = {key: expected[key] for key in keys if key in expected}
    if actual != wanted:
        raise RuntimeError("incremental staging fingerprint mismatch; inputs unchanged")


def manifest_hash(items: list[dict]) -> str:
    return hashlib.sha256(
        json.dumps(items, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def validate_fba_normalization(local_name: str, contract: dict) -> None:
    if (
        local_name == "dashboard_label_source_fba"
        and contract.get("normalization_version") != NORMALIZATION_VERSION
    ):
        raise RuntimeError("FBA normalization changed; use explicit full sync")


def validate_manifest(manifest: dict) -> None:
    if manifest_hash(manifest["sources"]) != manifest.get("input_hash"):
        raise RuntimeError("local input manifest checksum mismatch")
    expected = {(s.reference, s.local_name) for s in source_specs()}
    actual = {(s["source"], s["local_name"]) for s in manifest["sources"]}
    if actual != expected or len(manifest["sources"]) != len(expected):
        raise RuntimeError("local input manifest has an incomplete source contract")
    # Check the saved version before any database work or partition transfers.
    for item in manifest["sources"]:
        validate_fba_normalization(item["local_name"], item)


def validate_source_contract(spec, old: dict, names: list[str]) -> None:
    if old.get("source") != spec.reference:
        raise RuntimeError("source identity changed; use explicit full sync")
    if old.get("columns") != names:
        raise RuntimeError("source columns changed; use explicit full sync")
    validate_fba_normalization(spec.local_name, old)


def _column_contract(columns) -> list[tuple]:
    return [
        tuple(
            str(row.get(key) or "").lower()
            for key in (
                "column_name", "column_type", "is_nullable",
                "character_set_name", "collation_name",
            )
        )
        for row in columns
    ]


def _index_contract(indexes, names) -> dict:
    grouped = {}
    for row in indexes:
        grouped.setdefault(row["index_name"].lower(), []).append(row)
    return {
        name: [
            (int(r["non_unique"]), r["column_name"], r.get("sub_part"))
            for r in sorted(rows, key=lambda r: int(r["seq_in_index"]))
        ]
        for name, rows in grouped.items()
        if all(r["column_name"] in names for r in rows)
    }


def validate_local_table(conn, schema, spec, columns, indexes, old) -> dict:
    local_columns, local_indexes = read_metadata(
        conn, SourceSpec(schema, spec.local_name, spec.local_name)
    )
    names = [row["column_name"] for row in columns]
    if _column_contract(local_columns) != _column_contract(columns):
        raise RuntimeError("local source types/collations changed; use explicit full sync")
    required = _index_contract(indexes, names)
    actual = _index_contract(local_indexes, names)
    if any(actual.get(name) != definition for name, definition in required.items()):
        raise RuntimeError("local source indexes changed; use explicit full sync")
    with conn.cursor() as cursor:
        cursor.execute(
            "select engine as engine_name from information_schema.tables "
            "where table_schema=%s and table_name=%s",
            (schema, spec.local_name),
        )
        if str(cursor.fetchone()["engine_name"]).lower() != "innodb":
            raise RuntimeError("incremental input publication requires InnoDB")
        cursor.execute(
            f"select count(*) as n from {quote(schema)}.{quote(spec.local_name)}"
        )
        if int(cursor.fetchone()["n"]) != int(old["rows"]):
            raise RuntimeError("local source row count mismatch; use explicit full sync")
    return actual


def validate_control_tables(conn, schema) -> None:
    required = {
        "dashboard_label_local_input": {
            "columns": {"singleton": "tinyint", "manifest_json": "json"},
            "primary": ["singleton"],
        },
        "dashboard_label_local_source_batch": {
            "columns": {
                "batch_id": "varchar(36)", "source_name": "varchar(180)",
                "local_name": "varchar(64)", "row_count": "bigint",
                "content_sha256": "char(64)", "contract_json": "json",
            },
            "primary": ["batch_id", "local_name"],
        },
    }
    for name, contract in required.items():
        with conn.cursor() as cursor:
            cursor.execute(
                "select engine as engine_name from information_schema.tables "
                "where table_schema=%s and table_name=%s", (schema, name),
            )
            row = cursor.fetchone()
            if not row or str(row["engine_name"]).lower() != "innodb":
                raise RuntimeError("incremental control tables require InnoDB")
        columns, indexes = read_metadata(conn, SourceSpec(schema, name, name))
        by_name = {c["column_name"]: c for c in columns}
        for column, kind in contract["columns"].items():
            field = by_name.get(column, {})
            if field.get("column_type") != kind or field.get("is_nullable") != "NO":
                raise RuntimeError("control table columns changed; use explicit full sync")
        primary = sorted(
            [i for i in indexes if i["index_name"].lower() == "primary"],
            key=lambda i: int(i["seq_in_index"]),
        )
        if [i["column_name"] for i in primary] != contract["primary"]:
            raise RuntimeError("control table primary key changed; use explicit full sync")


def stage_delta(source, target, schema, spec, columns, keys, remote, raw_date, progress):
    names = [row["column_name"] for row in columns]
    stage = f"{quote(schema)}.{quote(spec.local_name + '__delta')}"
    with target.cursor() as cursor:
        cursor.execute(f"drop table if exists {stage}")
        cursor.execute(source_table_ddl(stage, columns))
    target.commit()
    count = 0
    if any(key in remote for key in keys):
        canonical_text_dates = product_text_dates_are_canonical(source, spec, columns)
        sql, params = delta_select_sql(
            spec, names, keys, raw_fba_date=raw_date, columns=columns,
            canonical_text_dates=canonical_text_dates,
        )
        insert = (
            f"insert into {stage} ({','.join(quote(n) for n in names)}) "
            f"values ({','.join('%s' for _ in names)})"
        )
        with source.cursor() as reader:
            reader.execute(sql, params)
            while rows := reader.fetchmany(5000):
                with target.cursor() as writer:
                    writer.executemany(insert, [tuple(r[n] for n in names) for r in rows])
                target.commit()
                count += len(rows)
                progress({
                    "stage": "source_delta_copy",
                    "source": spec.reference, "rows": count,
                })
    actual = read_fingerprints(target, spec, names, f"select * from {stage}")
    validate_delta(remote, actual, keys)
    return stage, count


def publish_incremental(target, schema, previous, result, replacements) -> None:
    marker = f"{quote(schema)}.dashboard_label_local_input"
    try:
        # No DDL/commits in this transaction: all source replacements, the
        # manifest and batch ledger become visible together or not at all.
        with target.cursor() as cursor:
            cursor.execute(f"select manifest_json from {marker} where singleton=1 for update")
            current = json.loads(cursor.fetchone()["manifest_json"])
            if current.get("input_hash") != previous["input_hash"]:
                raise RuntimeError("input batch changed during incremental sync")
            for spec, names, keys, stage, columns in replacements:
                live = f"{quote(schema)}.{quote(spec.local_name)}"
                if isinstance(stage, ProductDelta):
                    stage.apply(cursor, live, names)
                    # Verify the complete changed days, including untouched records.
                    # Any mismatch rolls back the patch, ledger and generation together.
                    expected = next(item["partitions"] for item in result["sources"]
                                    if item["local_name"] == spec.local_name)
                    actual = read_fingerprints(
                        target, spec, names, f"select * from {live} where start_date in %s", (keys,)
                    )
                    validate_delta(expected, actual, keys)
                    continue
                predicate, params = partition_filter(spec, keys, columns)
                cursor.execute(
                    f"delete from {live} where {predicate}", params,
                )
                fields = ",".join(quote(n) for n in names)
                cursor.execute(f"insert into {live} ({fields}) select {fields} from {stage}")
            for item in result["sources"]:
                cursor.execute(
                    f"insert into {quote(schema)}.dashboard_label_local_source_batch "
                    "(batch_id,source_name,local_name,row_count,content_sha256,contract_json) "
                    "values (%s,%s,%s,%s,%s,%s)",
                    (
                        result["batch_id"], item["source"], item["local_name"],
                        item["rows"], item["sha256"],
                        json.dumps(item, ensure_ascii=False),
                    ),
                )
            cursor.execute(
                f"update {marker} set manifest_json=%s where singleton=1",
                (json.dumps(result, ensure_ascii=False),),
            )
        target.commit()
    except Exception:
        target.rollback()
        raise
    finally:
        for _, _, _, stage, _ in replacements:
            if isinstance(stage, ProductDelta):
                with suppress(Exception):
                    stage.drop(target)


def stage_source(source, target, schema, spec, old, raw_date, progress, *, allow_shared=True):
    started = monotonic()
    metadata, indexes = read_metadata(source, spec)
    if spec.local_name == "dashboard_label_source_fba":
        columns, indexes = fba_columns(metadata), fba_indexes()
    else:
        columns = project_columns(spec.reference, metadata, indexes)
    names = [row["column_name"] for row in columns]
    validate_source_contract(spec, old, names)
    local_indexes = validate_local_table(target, schema, spec, columns, indexes, old)
    if spec.local_name == "dashboard_label_source_performance":
        from etl.shared_product_inputs import run_id, can_reuse, read_shared_item
        if run_id() and allow_shared:
            current = read_shared_item(target, schema)
            if not can_reuse(old) or current['sha256'] != old['sha256']:
                raise RuntimeError("shared product input changed before label consumption")
            return old, None, 0, False, {
                "stage": "source_shared_reused", "source": spec.reference,
                "local_name": spec.local_name, "rows": old['rows'],
                "transferred_rows": 0, "seconds": round(monotonic() - started, 3),
            }
    progress({
        "stage": "source_partition_check", "source": spec.reference,
        "local_name": spec.local_name,
    })
    sql, params = source_select_sql(spec, names, raw_fba_date=raw_date)
    live = f"{quote(schema)}.{quote(spec.local_name)}"
    remote, local, remote_seconds, local_seconds = read_fingerprint_pair(
        source, target, spec, names, sql, params, live
    )
    total = sum(p["rows"] for p in remote.values())
    validate_source_count(spec.local_name, total)
    adopted = old.get("fingerprint_version") != FINGERPRINT_VERSION
    if not adopted:
        if old.get("partition_expression") != partition_expression(spec.local_name):
            raise RuntimeError("partition contract changed; use explicit full sync")
    else:
        progress({"stage": "source_adopt_local", "local_name": spec.local_name})
    keys = changed_partitions(local, remote)
    by_key = supports_product_delta(spec, columns, keys, _index_contract(indexes, names), local_indexes)
    candidates = sum(remote[k]["rows"] for k in keys if k in remote)
    progress({
        "stage": "source_partition_plan", "local_name": spec.local_name,
        "changed_partitions": len(keys), "candidate_rows": candidates,
        **({} if by_key else {"planned_transfer_rows": candidates}),
    })
    replacement, count = None, 0
    details = {}
    if keys:
        stage = None
        if by_key:
            stage = stage_product_delta(
                source, target, schema, spec, names, keys, remote, local, progress
            )
            if stage is None:
                progress({"stage": "source_row_fallback", "local_name": spec.local_name,
                          "reason": "noncanonical product dates"})
        if stage is None:
            stage, count = stage_delta(
                source, target, schema, spec, columns, keys, remote, raw_date, progress
            )
        else:
            count = stage.transferred_rows
            details = {"inserted_rows": stage.inserted_rows, "updated_rows": stage.updated_rows,
                       "deleted_rows": stage.deleted_rows, "rekeyed_days": len(stage.rekeyed),
                       "rekeyed_rows": stage.rekeyed_rows}
        replacement = (spec, names, keys, stage, columns)
    item = {
        **old, "rows": total, "partitions": remote,
        "fingerprint_version": FINGERPRINT_VERSION,
        "partition_expression": partition_expression(spec.local_name),
        "raw_fba_date": str(raw_date),
        "sha256": hashlib.sha256(
            json.dumps(remote, sort_keys=True).encode()
        ).hexdigest(),
    }
    complete = {
        "stage": "source_incremental_complete", "source": spec.reference,
        "local_name": spec.local_name, "rows": total,
        "transferred_rows": count, "changed_partitions": len(keys),
        "retained_rows": total - count, **details,
        "seconds": round(monotonic() - started, 3),
        "remote_fingerprint_seconds": round(remote_seconds, 3),
        "local_fingerprint_seconds": round(local_seconds, 3),
    }
    return item, replacement, count, adopted, complete


def sync_incremental_sources(source, target, schema, batch_id, previous, *, progress):
    validate_manifest(previous)
    validate_control_tables(target, schema)
    old_sources = {s["local_name"]: s for s in previous["sources"]}
    manifests, replacements = [], []
    transferred = 0
    adopted = False
    with target.cursor() as cursor:
        cursor.execute("set session time_zone='+08:00'")
    source.autocommit(True)
    with source.cursor() as cursor:
        cursor.execute("set session transaction isolation level repeatable read")
        cursor.execute("set session time_zone='+08:00'")
    source.autocommit(False)
    try:
        configure_source_keepalive(source)
        raw_date = None
        # Each physical source gets a fresh snapshot. Keep the adjacent raw FBA
        # and normalized projections together so they describe the same input.
        for reference, grouped in groupby(source_specs(), key=lambda s: s.reference):
            specs = tuple(grouped)
            reconnect_source = False
            for attempt in range(1, 4):
                try:
                    if reconnect_source:
                        # Reconnect only between complete source attempts. The
                        # lost snapshot and partial delta must never be reused.
                        source.ping(reconnect=True)
                        source.autocommit(True)
                        with source.cursor() as cursor:
                            cursor.execute("set session transaction isolation level repeatable read")
                            cursor.execute("set session time_zone='+08:00'")
                        configure_source_keepalive(source)
                        source.autocommit(False)
                        reconnect_source = False
                    source.rollback()
                    for spec in specs:
                        if spec.local_name == "dashboard_label_source_raw_fba":
                            with source.cursor() as cursor:
                                cursor.execute(
                                    "select date(max(create_time)) as snapshot_date "
                                    f"from {quote(spec.schema)}.{quote(spec.table)}"
                                )
                                raw_date = cursor.fetchone()["snapshot_date"]
                    staged = [
                        stage_source(
                            source, target, schema, spec, old_sources[spec.local_name],
                            raw_date, progress,
                        )
                        for spec in specs
                    ]
                    source.commit()
                    break
                except OperationalError as exc:
                    code = exc.args[0] if exc.args else None
                    disconnected = code in {2006, 2013} and not source.open
                    if code != 1412 and not disconnected:
                        raise
                    if disconnected:
                        # Losing the target session also loses our publication
                        # lock. Never reconnect it or continue under a new lock.
                        target.ping(reconnect=False)
                        reconnect_source = True
                    with suppress(Exception):
                        source.rollback()
                    target.rollback()
                    if attempt == 3:
                        reason = "connection lost" if disconnected else "table definition changed"
                        raise OperationalError(
                            code, f"source {reference}: {reason} "
                            f"after {attempt} attempts; inputs unchanged",
                        ) from exc
                    progress({
                        "stage": "source_transaction_retry", "source": reference,
                        "attempt": attempt, "max_attempts": 3, "error_code": code,
                        "error": str(exc),
                    })
                    sleep(attempt)
            for item, replacement, count, was_adopted, complete in staged:
                manifests.append(item)
                if replacement is not None:
                    replacements.append(replacement)
                transferred += count
                adopted |= was_adopted
                progress(complete)
        for item in manifests:
            item["raw_fba_date"] = str(raw_date)
        if not replacements and not adopted and manifests == previous["sources"]:
            progress({"stage": "inputs_reused", "batch_id": previous["batch_id"],
                      "transferred_rows": 0})
            return previous
        result = {
            "batch_id": batch_id, "input_hash": manifest_hash(manifests),
            "sources": manifests, "sync_mode": "incremental",
            "input_consistency": "partition_reconciled_across_transactions",
            "reused_input_batch": previous["batch_id"],
            "transferred_rows": transferred,
            "synced_at": datetime.now(timezone.utc).isoformat(),
        }
        publish_incremental(target, schema, previous, result, replacements)
        for _, _, _, stage, _ in replacements:
            if isinstance(stage, ProductDelta):
                continue  # Session-local tables are cleaned by the publisher.
            try:
                with target.cursor() as cursor:
                    cursor.execute(f"drop table {stage}")
            except Exception as exc:
                progress({"stage": "source_cleanup_warning", "table": stage,
                          "error": str(exc)})
        with suppress(Exception):
            target.commit()
        return result
    except Exception:
        with suppress(Exception):
            source.rollback()
        with suppress(Exception):
            target.rollback()
        raise
    finally:
        with suppress(Exception):
            source.autocommit(True)
