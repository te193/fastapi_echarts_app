"""Opt-in MySQL 8 regression cases, using only disposable tables and synthetic rows."""
from datetime import date, timedelta
from decimal import Decimal
import os
from pathlib import Path
from uuid import uuid4

import pytest
from pymysql.err import IntegrityError

from etl import replenishment_update as update
from etl.daily_update_runner import load_dashboard_environment
from etl.projected_source_delta import sync_projection
from etl.replenishment_sales_spike import _write_spike_flags

pytestmark = pytest.mark.skipif(os.getenv("REPLENISHMENT_PERF_MYSQL_TEST") != "1",
                                reason="isolated MySQL opt-in")
DAY = date(2026, 12, 31)


@pytest.fixture
def db():
    load_dashboard_environment(Path.cwd())
    name = "repl_perf_" + uuid4().hex[:16]
    config = update.SchemaConfig(name, "etl", "dwd", "pricing")
    with update.connect_target() as conn, conn.cursor() as cursor:
        cursor.execute(f"create database {name} character set utf8mb4 collate utf8mb4_0900_ai_ci")
        try:
            conn.select_db(name)
            yield conn, cursor, config
        finally:
            conn.rollback()
            cursor.execute(f"drop database {name}")


def test_projection_repairs_changed_backfilled_and_deleted_keys_atomically(db):
    conn, q, _ = db
    q.execute("""create table items (
        sku varchar(128) primary key, qty decimal(8,2), tag varchar(30),
        synced_at datetime default current_timestamp) engine=InnoDB""")
    q.execute("""insert into items values
        ('A', 1, 'abc', '2026-01-01'), ('B', 2, 'old', '2026-01-01'),
        ('C', 3, null, '2026-01-01'), ('D', 4, 'ABC', '2026-01-01')""")
    conn.commit()
    q.execute("create temporary table input_rows (sku varchar(128), qty decimal(8,2), tag varchar(30))")
    q.execute("""insert into input_rows values
        ('a', 1, 'abc'), ('C', 3, null), ('D', null, 'abc'), ('E', 0, null)""")
    conn.commit()

    def refresh():
        with conn.cursor() as source:
            return sync_projection(source, q, query="select * from input_rows", params={},
                                   table="items", columns=("sku", "qty", "tag"), keys=("sku",), batch_size=2)

    def rows():
        q.execute("select * from items order by sku")
        return q.fetchall()

    old = rows()
    assert refresh() == 4
    changed = rows()
    assert [r["sku"] for r in changed] == ["a", "C", "D", "E"]
    assert changed[1] == old[2] and changed[2]["qty"] is None and changed[2]["tag"] == "abc"
    conn.rollback()
    assert rows() == old
    q.execute("insert into input_rows values ('A', 0, 'duplicate')")
    with pytest.raises(IntegrityError, match="Duplicate entry"):
        refresh()
    conn.rollback()
    assert rows() == old
    refresh()
    conn.commit()
    q.execute("update items set synced_at='2001-01-01'")
    stable = rows()
    refresh()
    assert stable == rows()
    q.execute("delete from input_rows")
    assert refresh() == 0
    assert not rows()


def test_spike_join_and_moq_respect_exact_sku_day_and_rollback(db):
    conn, q, schema = db
    for ddl in (update.CREATE_REPLENISHMENT_RESULT_SQL, update.CREATE_SUPPLIER_MOQ_SYNC_SQL):
        q.execute(update.render_replenishment_sql(ddl, schema))
    table = "dashboard_pur_plan_replenish_data"
    for i, asin in enumerate(("Aa", "aa", "Aa ", "Aa", "中文", None, "Aa")):
        q.execute(f"""insert into {table}
            (cur_date,country_category,seller_name_new,seller_sku_adj,max_asin,max_sku,replenish_qty)
            values (%s,'EU','shop',%s,%s,%s,12)""",
                  (DAY if i < 6 else DAY - timedelta(days=1), str(i), asin, asin))
    q.execute("""insert into dashboard_replenishment_supplier_moq_sync
                 (snapshot_date,sku,supplier_moq) values (%s,'Aa',20)""", (DAY,))
    conn.commit()
    q.execute(update.render_replenishment_sql(update.MOQ_GATING_SQL, schema), {"snapshot_date": DAY})
    flags = [dict(country_category="EU", max_asin=asin, sales_spike_status="suspected", sales_spike_flag=1,
                  sales_spike_date=DAY, sales_spike_qty=Decimal("20.125"), sales_spike_baseline=None,
                  sales_spike_score=Decimal("1.123456"), sales_spike_reason="test") for asin in ("Aa", "中文")]
    assert _write_spike_flags(q, table, DAY, flags) == 3
    q.execute(f"""select sales_spike_flag, executable_replenish_qty, replenish_qty
                  from {table} order by seller_sku_adj""")
    values = q.fetchall()
    assert [row["sales_spike_flag"] for row in values] == [1, 0, 0, 1, 1, 0, 0]
    assert [row["executable_replenish_qty"] for row in values] == [0, 12, 12, 0, 12, 12, None]
    assert {row["replenish_qty"] for row in values} == {12}
    conn.rollback()
    q.execute(f"select sum(sales_spike_flag) flags, count(moq_status) checked from {table}")
    assert q.fetchone() == {"flags": 0, "checked": 0}


def test_rolling_periods_count_distinct_stock_dates_and_keep_follower_sales(db):
    conn, q, schema = db
    q.execute("""create table dashboard_product_performance_daily (
        dt_date date, country_category varchar(64), seller_name_new varchar(128), seller_sku_adj varchar(128),
        sales_qty decimal(18,4), sales_amount decimal(18,4), order_gross_profit decimal(18,4),
        afn_fulfillable_quantity decimal(18,4))""")
    q.execute("""create table dashboard_inventory_daily_snapshot (
        snapshot_date date, country_category varchar(64), seller_name_new varchar(128),
        seller_sku_adj varchar(128), available_total decimal(18,4))""")
    q.execute(update.render_replenishment_sql(update.CREATE_SALABLE_DAYS_STAT_SQL, schema))
    records = [(DAY - timedelta(days=offset), "A", qty, stock) for offset, qty, stock in
               [(0, 2, 1), (0, 3, 4), (1, 5, -9999), (2, 7, 0), (6, 9, 1), (7, 11, 1),
                (29, 13, 1), (30, 15, 1), (89, 17, 1), (90, 19, 1), (179, 21, 1), (180, 1000, 1)]]
    records.append((DAY - timedelta(days=1), "follower", 7, 1))
    q.executemany("""insert into dashboard_product_performance_daily
                     values (%s,'EU','shop',%s,%s,2.1234,-1.2345,%s)""", records)
    params = dict(biz_date=DAY, snapshot_date=DAY, candidate_start_date=DAY,
                  product_start_date=DAY - timedelta(days=179))
    update._prepare_periods(conn, schema, params)
    q.execute("select * from tmp_repl_periods order by seller_sku_adj")
    a, follower = q.fetchall()
    assert follower["sales_3"] == 7
    assert [a[f"sales_{n}"] for n in (3, 7, 14, 30, 90, 180)] == [17, 26, 37, 50, 82, 122]
    assert [a[f"r_{n}d_salable_days"] for n in (3, 7, 14, 30, 90, 180)] == [1, 2, 3, 4, 6, 8]
    assert a["amount_180"] == Decimal("2.1234") * 11
    assert a["pprofit_30"] == Decimal("-1.2345") * 7
    for statement in [update.PREPARED_SALABLE_SQL, update.INSERT_SALABLE_DAYS_SQL]:
        q.execute(update.render_replenishment_sql(statement, schema), params)
        q.execute("select seller_sku_adj, sales_30, r_180d_salable_days from pur_plan_prod_perf_salable_days_stat")
        assert list(q.fetchall()) == [dict(seller_sku_adj="A", sales_30=50, r_180d_salable_days=8)]
        q.execute("delete from pur_plan_prod_perf_salable_days_stat")


def test_country_price_exact_match_after_lookup_and_date_scope(db):
    _, q, schema = db
    q.execute("""create table dashboard_replenishment_country_metrics (
        snapshot_date date, country_category varchar(64), seller_name_new varchar(128), country varchar(64),
        seller_sku_adj varchar(128), listing_price decimal(18,4))""")
    q.execute(update.CREATE_COUNTRY_LISTING_PRICE_SQL)
    q.execute("""insert into tmp_replenishment_country_listing_price
                 values ('EU','shop','DE','QLk',19.50)""")
    q.executemany("""insert into dashboard_replenishment_country_metrics
        values (%s,'EU','shop','DE',%s,5)""",
        [(DAY, "QLk"), (DAY, "QLK"), (DAY, "QLk "), (DAY - timedelta(days=1), "QLk")])
    q.execute(update.render_replenishment_sql(update.UPDATE_COUNTRY_METRICS_LISTING_PRICE_SQL, schema),
              {"snapshot_date": DAY})
    q.execute("select snapshot_date, seller_sku_adj, listing_price from dashboard_replenishment_country_metrics")
    prices = {(r["snapshot_date"], r["seller_sku_adj"]): r["listing_price"] for r in q.fetchall()}
    assert prices == {(DAY, "QLk"): Decimal("19.50"), (DAY, "QLK"): None,
                      (DAY, "QLk "): None, (DAY - timedelta(days=1), "QLk"): 5}
