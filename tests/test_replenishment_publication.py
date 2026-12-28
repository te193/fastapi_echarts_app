"""Publication and reader compatibility. Opt-in tests use a fresh, randomly named schema."""
from datetime import date, timedelta
from decimal import Decimal
import os
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
import pymysql
import pytest

from app import main
from app.services.replenishment_publication import StaleReplenishment, read_publication, empty_dates
from app.services.replenishment_trial_export import attach_trial_decisions, attach_trial_export_actions
from dashboard_core.database import SchemaConfig, connect_target, render_sql
from etl import replenishment_update as update
from etl.replenishment_publication import record_publication

DAY = date(2026, 12, 25)
PARAMS = {"snapshot_date": DAY, "biz_date": DAY - timedelta(days=1)}
ADVICE = dict(country_category="欧洲站", store="Demo", msku="X1", stage_id=1, stage_name="试销",
              first_sellable_date=date(2026, 12, 16), prerequisite_met=1, purchase_status="not_ordered",
              recommended_purchase_qty=Decimal("100"), reason="满足试销条件")


def test_legacy_database_only_handles_missing_table():
    conn = MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value
    cur.execute.side_effect = pymysql.err.ProgrammingError(1146, "no table")
    marker = read_publication(conn, DAY)
    assert marker.advice(conn) is None and marker.token == "20261225-legacy-legacy"
    assert empty_dates(conn) == []
    cur.execute.side_effect = pymysql.err.ProgrammingError(1142, "no access")
    with pytest.raises(pymysql.err.ProgrammingError):
        read_publication(conn, DAY)


def test_previous_day_republish_invalidates_comparison_and_cache():
    conn = MagicMock()
    rows = [dict(snapshot_date=DAY, batch_id="a", trial_count=None),
            dict(snapshot_date=DAY-timedelta(days=1), batch_id="b")]
    conn.cursor.return_value.__enter__.return_value.fetchall.return_value = rows
    marker = read_publication(conn, DAY)
    rows[1]["batch_id"] = "c"
    with pytest.raises(StaleReplenishment):
        read_publication(conn, DAY, marker.token)


@pytest.mark.parametrize("path,method", [
    ("country-metrics", "get_country_metrics"), ("level-flow", "get_level_flow"), ("export", "get_export_payload"),
])
def test_stale_list_never_serves_a_new_batch_under_an_old_selection(path, method):
    with patch("app.replenishment_routes.replenishment_service") as service:
        getattr(service, method).side_effect = StaleReplenishment("已重新发布")
        response = TestClient(main.app).get("/api/replenishment/" + path, params={"batch_id": "old"})
    assert response.status_code == 409 and response.json()["detail"] == "已重新发布"
    assert response.headers["cache-control"] == "no-store"
    assert getattr(service, method).call_args.kwargs["batch_id"] == "old"
    service.get_non_replenishment_stores.assert_not_called()


def test_empty_trial_snapshot_does_not_fall_back_to_current_source():
    source = MagicMock(side_effect=AssertionError("must use this batch"))
    attach_trial_export_actions([{}], DAY, source, advice={})
    attach_trial_decisions([dict(country="A", store="B", msku="C")], DAY, source, None, advice={})
    source.assert_not_called()


@pytest.fixture
def database():
    if os.getenv("DASHBOARD_PUBLICATION_MYSQL_TEST") != "1":
        pytest.skip("isolated MySQL opt-in for replenishment publication")
    schema = "test_publish_" + uuid4().hex[:16]
    schemas = SchemaConfig(schema, "etl_datasync", "dwd_datasync", "temporary_dwd")
    with connect_target() as writer, connect_target() as other, writer.cursor() as q:
        q.execute(f"create database {schema} character set utf8mb4 collate utf8mb4_0900_ai_ci")
        try:
            writer.select_db(schema)
            other.select_db(schema)
            for sql in (update.CREATE_PUBLICATION_SQL, update.CREATE_TRIAL_EVIDENCE_SQL,
                        update.CREATE_COUNTRY_METRICS_SQL, update.CREATE_CLEARANCE_AUDIT_SQL):
                q.execute(render_sql(sql, schemas))
            q.execute("""create table dashboard_pur_plan_replenish_data (
                cur_date date, country_category varchar(64), seller_name_new varchar(128),
                seller_sku_adj varchar(128), executable_replenish_qty int, executable_replenish_cost decimal(18,4)
                ) engine=InnoDB""")
            q.execute("""create table dashboard_product_performance_daily (
                dt_date date, country_category varchar(64), country varchar(64), seller_name_new varchar(128),
                seller_sku_adj varchar(128), local_sku varchar(64), sales_qty int, afn_fulfillable_quantity int,
                sales_amount int, order_gross_profit int, ranking int, sessions_total int, ad_spend int,
                ad_orders int, ad_sales int, ad_clicks int, ad_impressions int) engine=InnoDB""")
            q.execute("""create table dashboard_listing_price_daily_snapshot (
                snapshot_date date, country_category varchar(64), country varchar(64),
                seller_name_new varchar(128), seller_sku varchar(128), price decimal(18,4)
                ) engine=InnoDB""")
            q.execute("insert into dashboard_pur_plan_replenish_data values(%s,'欧洲站','Demo','X1',100,215)", (DAY,))
            q.execute("""insert into dashboard_product_performance_daily values(
                %s,'欧洲站','德国','Demo','X1','SK1',4,20,50,15,2,10,5,2,20,2,20)""", (PARAMS["biz_date"],))
            q.execute("""insert into dashboard_listing_price_daily_snapshot
                values(%s,'欧洲站','德国','Demo','X1',22.1)""", (DAY,))
            writer.commit()
            yield writer, other, schemas
        finally:
            writer.rollback()
            other.rollback()
            q.execute(f"drop database {schema}")


def test_real_country_refresh_and_evidence_are_one_transaction(database):
    writer, other, schemas = database
    with writer.cursor() as q, other.cursor() as r:
        count = update._country_metrics_in_transaction(writer, schemas, PARAMS)
        assert count == 5
        first = record_publication(writer, schemas, PARAMS, written=1, country_rows=count, trial_advice=[ADVICE])
        writer.commit()
        old = read_publication(other, DAY)
        assert first == old.marker["batch_id"]
        r.execute("select period_days,listing_price from dashboard_replenishment_country_metrics")
        assert {x["period_days"] for x in r.fetchall() if x["listing_price"] == Decimal("22.10")} == {7,14,30,90,180}
        advice = old.advice(other)
        source = MagicMock(side_effect=AssertionError("no remote reads"))
        item = dict(country="欧洲站", store="Demo", msku="X1")
        attach_trial_decisions([item], DAY, source, None, advice=advice)
        assert item["trial_advice"]["valid_qty"] == 100
        row = dict(country_category="欧洲站", seller_name_new="Demo", seller_sku_adj="X1", replenish_qty=100)
        attach_trial_export_actions([row], DAY, source, advice=advice)
        assert row["trial_replenishment_action"] == "直接补货"
        source.assert_not_called()
        other.rollback()
        q.execute("update dashboard_pur_plan_replenish_data set executable_replenish_qty=200")
        q.execute("update dashboard_product_performance_daily set sales_qty=9")
        q.execute("""insert into dashboard_replenishment_clearance_audit
                  (snapshot_date,country_category,seller_name_new,seller_sku_adj,reference_qty)
                  values(%s,'欧洲站','Demo','X2',10)""", (DAY,))
        count = update._country_metrics_in_transaction(writer, schemas, PARAMS)
        record_publication(writer, schemas, PARAMS, written=1, country_rows=count, trial_advice=[])
        # A new reader after all writes but before commit still sees the prior generation.
        assert read_publication(other, DAY).token == old.token
        r.execute("select executable_replenish_qty as qty from dashboard_pur_plan_replenish_data")
        assert r.fetchone()["qty"] == 100
        r.execute("select max(sales_qty) as qty from dashboard_replenishment_country_metrics")
        assert r.fetchone()["qty"] == 4
        r.execute("select count(*) as n from dashboard_replenishment_clearance_audit")
        assert r.fetchone()["n"] == 0
        other.rollback()
        writer.rollback()
        assert read_publication(other, DAY).advice(other) == advice
        assert read_publication(other, DAY).token == old.token
        # Maintenance changes the token, but a reader within a transaction keeps its original view.
        second = record_publication(writer, schemas, PARAMS)
        writer.commit()
        assert second != first and read_publication(other, DAY).token == old.token
        other.rollback()
        with pytest.raises(StaleReplenishment):
            read_publication(other, DAY, old.token)
        assert read_publication(other, DAY).advice(other) == advice


def test_incomplete_metrics_and_negative_orders_are_rejected_but_empty_batch_is_dated(database):
    conn, other, schemas = database
    with conn.cursor() as q:
        with pytest.raises(ValueError, match="国家表现"):
            record_publication(conn, schemas, PARAMS, written=1)
        update._country_metrics_in_transaction(conn, schemas, PARAMS)
        with pytest.raises(ValueError, match="行数"):
            record_publication(conn, schemas, PARAMS, country_rows=4)
        with pytest.raises(ValueError, match="周期结束"):
            record_publication(conn, schemas, dict(PARAMS, biz_date=DAY))
        q.execute("update dashboard_pur_plan_replenish_data set executable_replenish_qty=-1")
        with pytest.raises(ValueError, match="负"):
            record_publication(conn, schemas, PARAMS)
        conn.rollback()
        q.execute("delete from dashboard_pur_plan_replenish_data")
        record_publication(conn, schemas, PARAMS, written=0, country_rows=0, trial_advice=[])
        conn.commit()
    assert empty_dates(other) == [DAY]
    assert read_publication(other, DAY).advice(other) == {}


def test_trial_only_batch_uses_persisted_evidence_even_without_regular_rows():
    from app.services.replenishment_data import ReplenishmentDataService
    from app.services.replenishment_publication import Publication

    service = ReplenishmentDataService.__new__(ReplenishmentDataService)
    row = dict(country="欧洲站", store="Demo", msku="X1", replenish_qty=100)
    service.connect = MagicMock()
    service.connect_source = MagicMock(side_effect=AssertionError("unexpected upstream lookup"))
    service._regular_snapshot_columns = MagicMock(return_value=frozenset())
    service._summary = MagicMock(return_value={})
    service._level_summary = MagicMock(return_value=[])
    service._level_flow_summary = MagicMock(return_value={})
    service._attach_level_flow_summary = MagicMock()
    service._items = MagicMock(return_value=([row], 1))
    service._capacity_demand_items = MagicMock(return_value=[])
    service._capacity_service = MagicMock()
    service._attach_product_tags = MagicMock()
    service._meta = MagicMock(return_value={})
    pub = Publication(DAY, dict(biz_date=PARAMS["biz_date"], batch_id="trial", trial_count=1))
    with patch("app.services.replenishment_data.read_publication", return_value=pub), patch.object(
            Publication, "advice", return_value={("欧洲站", "demo", "x1"): ADVICE}):
        payload = service.get_payload(snapshot_date=str(DAY))
    assert payload["items"][0]["trial_advice"]["valid_qty"] == 100
    service.connect_source.assert_not_called()
