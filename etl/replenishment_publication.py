"""Final checks and dated publication marker. Only the caller can commit these writes."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
import os
from uuid import uuid4

from dashboard_core.runtime import version
from etl.daily_update_guard import assert_daily_lock
from etl.replenishment_advance import schema_name

CREATE_PUBLICATION_SQL = """
create table if not exists etl_datasync_test.dashboard_replenishment_publication (
    snapshot_date date not null primary key,
    biz_date date not null,
    batch_id char(32) not null,
    run_stamp varchar(32) not null,
    release_id varchar(32) not null,
    result_rows bigint unsigned not null,
    country_rows bigint unsigned not null,
    audit_rows bigint unsigned not null,
    executable_qty decimal(28,4) not null,
    executable_cost decimal(28,4) not null,
    trial_count int unsigned null,
    published_at datetime(6) not null,
    unique key (batch_id)
) engine=InnoDB default charset=utf8mb4
"""

CREATE_TRIAL_EVIDENCE_SQL = """
create table if not exists etl_datasync_test.dashboard_replenishment_trial_evidence (
    snapshot_date date not null,
    position_in_batch int not null,
    evidence json not null,
    primary key (snapshot_date, position_in_batch)
) engine=InnoDB default charset=utf8mb4
"""


def _json_value(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(f"unexpected advice field type: {type(value).__name__}")


def _store_advice(cursor, schema, day, advice):
    table = f"{schema}.dashboard_replenishment_trial_evidence"
    cursor.execute(f"delete from {table} where snapshot_date=%s", (day,))
    if advice:
        cursor.executemany(
            f"insert into {table} (snapshot_date,position_in_batch,evidence) values (%s,%s,%s)",
            [(day, i, json.dumps(row, default=_json_value, ensure_ascii=False, allow_nan=False))
             for i, row in enumerate(advice)],
        )
        if cursor.rowcount != len(advice):
            raise ValueError("新品采购建议快照写入不完整")


def record_publication(conn, schemas, params, *, written=None, country_rows=None, trial_advice=None):
    """Partial maintenance also invalidates open tabs, without replacing dated 302 evidence."""
    schema = schema_name(schemas.target_schema)
    day = params["snapshot_date"]
    publication = f"{schema}.dashboard_replenishment_publication"
    batch = uuid4().hex
    with conn.cursor() as cursor:
        cursor.execute(f"""select count(*) as n, coalesce(sum(executable_replenish_qty),0) as qty,
            coalesce(sum(executable_replenish_cost),0) as cost,
            coalesce(sum(executable_replenish_qty < 0),0) as negative_qty
            from {schema}.dashboard_pur_plan_replenish_data where cur_date=%s""", (day,))
        result = cursor.fetchone()
        if (written is not None and result["n"] != written) or result["negative_qty"]:
            raise ValueError("发布前补货行数发生变化或存在负的可执行数量")
        cursor.execute(f"""select count(*) as n, min(period_end) as first_day, max(period_end) as last_day
            from {schema}.dashboard_replenishment_country_metrics where snapshot_date=%s""", (day,))
        metrics = cursor.fetchone()
        if country_rows is not None and metrics["n"] != country_rows:
            raise ValueError("国家表现写入行数与校验结果不一致")
        if metrics["n"] and (metrics["first_day"] != params["biz_date"] or metrics["last_day"] != params["biz_date"]):
            raise ValueError("国家表现周期结束日与本批业务日不一致")
        if result["n"] and not metrics["n"]:
            raise ValueError("补货结果非空但未取得国家表现，保留上次完整批次")
        cursor.execute(f"""select count(*) as n from {schema}.dashboard_replenishment_clearance_audit
                            where snapshot_date=%s""", (day,))
        audit_rows = cursor.fetchone()["n"]
        if trial_advice is not None:
            _store_advice(cursor, schema, day, trial_advice)
            trial_count = len(trial_advice)
        else:
            cursor.execute(f"select trial_count from {publication} where snapshot_date=%s", (day,))
            trial_count = (cursor.fetchone() or {}).get("trial_count")
        cursor.execute(f"delete from {publication} where snapshot_date=%s", (day,))
        cursor.execute(f"""insert into {publication}
            (snapshot_date,biz_date,batch_id,run_stamp,release_id,result_rows,country_rows,
             audit_rows,executable_qty,executable_cost,trial_count,published_at)
            values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now(6))""",
            (day, params["biz_date"], batch, os.getenv("DASHBOARD_RUN_STAMP", ""), version(),
             result["n"], metrics["n"], audit_rows, result["qty"], result["cost"], trial_count))
    assert_daily_lock(conn)
    return batch
