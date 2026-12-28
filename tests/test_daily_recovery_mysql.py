"""Round-trip a checkpoint through real aggregate SQL, including equal-count edits."""
from datetime import date
import json
import os
from uuid import uuid4

import pytest

from dashboard_core.database import build_schema_config, connect_source, connect_target, render_sql
from etl import daily_checkpoint as cp, dashboard_daily_update as daily
from etl import label_local_sources as sources, shared_product_inputs as shared
from etl.label_incremental_sources import read_fingerprints


pytestmark = pytest.mark.skipif(
    os.getenv("DASHBOARD_PUBLICATION_MYSQL_TEST") != "1",
    reason="requires an isolated disposable MySQL service",
)

DAY = date(2026, 12, 28)
STAMP = "20261228_083002"
OLD = "d" * 32
NEW = "e" * 32


@pytest.fixture
def warehouse(monkeypatch):
    schema = "test_daily_" + uuid4().hex[:16]
    with connect_target() as conn, conn.cursor() as q:
        q.execute(f"create database {schema} character set utf8mb4 collate utf8mb4_0900_ai_ci")
        try:
            conn.select_db(schema)
            for name in ("DB_NAME", "TARGET_SCHEMA", "DWD_SOURCE_SCHEMA", "ETL_SOURCE_SCHEMA", "SOURCE_DB_NAME"):
                monkeypatch.setenv("DASHBOARD_" + name, schema)
            for suffix in ("HOST", "PORT", "USER", "PASSWORD"):
                monkeypatch.setenv("DASHBOARD_SOURCE_DB_" + suffix, os.environ["DASHBOARD_DB_" + suffix])
            monkeypatch.setenv(cp.RUN_ENV, OLD)
            monkeypatch.setenv("DASHBOARD_RUN_STAMP", STAMP)

            class TestSource(sources.SourceSpec):
                @property
                def reference(self):
                    return shared.SOURCE_REFERENCE

            spec = TestSource(schema, "lx_statistics_product_performance", shared.LOCAL_TABLE)
            monkeypatch.setattr(sources, "source_specs", lambda: (spec,))
            _seed(q, spec)
            conn.commit()
            yield conn, q
        finally:
            conn.rollback()
            q.execute(f"drop database {schema}")


def _seed(q, spec):
    for sql in (daily.CREATE_LOG_TABLE_SQL, daily.CREATE_PRODUCT_DAILY_SQL, daily.CREATE_RESTOCK_SQL,
                daily.CREATE_INVENTORY_SQL, daily.CREATE_LISTING_PRICE_SQL):
        q.execute(render_sql(sql, build_schema_config()))
    q.execute("""create table dashboard_replenishment_publication (
        snapshot_date date, batch_id char(32), run_stamp varchar(32), result_rows bigint unsigned)""")
    q.execute("insert into dashboard_replenishment_publication values(%s, %s, %s, 10039)", (DAY, "a"*32, STAMP))
    q.execute("""create table dashboard_product_consumer_partition (
        consumer_key varchar(50), dt_date date, revision int)""")
    q.execute("insert into dashboard_product_consumer_partition values('product_performance_daily','2026-12-27',1)")
    q.execute("""create table etl_dispose_lx_replenishment_suggest_restocking as
        select date('2026-12-28') create_time, '欧洲站' country_category, 'SKU1' seller_sku_adj,
        'seller' seller_name_new, 5 sc_quantity_local_valid, 0 sc_quantity_purchase_shipping,
        15 sc_quantity_purchase_plan, 0 sc_quantity_local_qc""")
    q.execute("""create table etl_dispose_lx_product_local_product_info as
        select 'SKU1' seller_sku, '欧洲站' country_category, 'seller' seller_name_new, 5 cg_price, 2 cg_transport_costs""")
    fields = daily.STEPS["inventory_snapshot"].target_columns[5:-2]
    columns = ",".join("1 " + ("available_total_price" if c == "available_price" else c) for c in fields)
    q.execute(f"""create table etl_dispose_lx_storage_fba_warehouse_detail as
        select date('2026-12-28') create_time, '欧洲站' country_category, 'SKU1' seller_sku_adj,
        'seller' seller_name_new, {columns}""")
    q.execute("""create table lx_sales_mws_listing as select date('2026-12-28') create_time,
        'seller-DE' seller_name, 'SKU1' seller_sku, '德国' marketplace, '15.00' landed_price""")
    q.execute("create table lx_basic_currency as select '欧元' name, '2026-12' date, 7.4 rate_org")
    q.execute("create table dashboard_label_local_input (singleton int primary key,manifest_json json)")
    strings = {"country", "seller_sku", "seller_name", "local_sku"}
    types = {name: "varchar(80)" for name in strings}
    types["start_date"] = "date"
    definitions = ",".join(f"`{c}` {types.get(c, 'int')}" for c in shared.PRODUCT_COLUMNS)
    q.execute(f"create table {spec.table} ({definitions}) engine=InnoDB")
    q.execute(f"""insert into {spec.table} (id, country, seller_sku, seller_name, local_sku, start_date, volume, amount)
        values(1,'德国','SKU1','seller-DE','LOCAL','2026-12-27',2,20)""")
    q.execute(f"create table {shared.LOCAL_TABLE} like {spec.table}")
    q.execute(f"insert into {shared.LOCAL_TABLE} select * from {spec.table}")
    names = list(shared.PRODUCT_COLUMNS)
    parts = read_fingerprints(q.connection, spec, names, f"select * from {shared.LOCAL_TABLE}")
    item = dict(local_name=shared.LOCAL_TABLE, columns=names, partitions=parts,
                shared_acquisition=dict(run_id=OLD, version=shared.CONTRACT_VERSION))
    q.execute("insert into dashboard_label_local_input values(1,%s)", (json.dumps({"sources": [item]}),))


def test_only_verified_data_can_resume(warehouse, tmp_path, monkeypatch, capsys):
    conn, q = warehouse
    args = cp.pin_dates((), DAY)
    check = cp.Checkpoints(tmp_path, args, DAY)
    schemas = check.schemas
    params = dict(check.params, period_start=check.params["biz_date"], period_end=check.params["biz_date"],
                  product_start_date=check.params["product_start"], next_product_end_date=DAY, product_full_load=0)
    stage = daily.STEPS["product_performance_daily"]
    # Materialize a one-row result using the real product projection.
    sql = render_sql(stage.source_select_statement, schemas)
    table = render_sql(stage.target_table, schemas)
    q.execute(f"insert into {table} ({','.join(stage.target_columns)}) " + sql, params)
    daily.log_task(conn, schemas, stage.name, params, "success", 1, "2026-12-28 08:30:04")
    with connect_source() as source:
        for key in cp.SNAPSHOTS:
            assert daily.execute_source_load_step(conn, source, schemas, daily.STEPS[key], params, 10) == 1
    log = tmp_path / "load.log"
    log.write_text(capsys.readouterr().out, encoding="utf8")
    check.capture("dashboard", log, STAMP)
    check.capture("replenishment", log, STAMP)
    assert check.state["result_rows"] == 10039
    parent = {"checkpoint": json.loads(json.dumps(check.state)),
              "steps": [{"key": key, "status": "success"} for key in ("dashboard", "replenishment")]}

    def can_reuse():
        monkeypatch.setenv(cp.RUN_ENV, NEW)
        return cp.Checkpoints(tmp_path, args, DAY, parent).validate(print)

    assert can_reuse() == {"dashboard", "replenishment"}
    assert os.environ[cp.RUN_ENV] == OLD
    for name, field in (("lx_sales_mws_listing", "landed_price"),
                        ("dashboard_inventory_daily_snapshot", "total"),
                        ("lx_statistics_product_performance", "volume"),
                        ("dashboard_label_source_performance", "volume"),
                        ("dashboard_product_performance_daily", "sales_qty"),
                        ("dashboard_product_consumer_partition", "revision")):
        q.execute(f"select {field} old_value from {name}")
        original = q.fetchone()["old_value"]
        q.execute(f"update {name} set {field}=3")
        conn.commit()
        assert not can_reuse(), name
        assert os.environ[cp.RUN_ENV] == NEW
        q.execute(f"update {name} set {field}=%s", (original,))
        conn.commit()
    q.execute("update dashboard_replenishment_publication set batch_id=%s", ("b" * 32,))
    conn.commit()
    assert can_reuse() == {"dashboard"}
