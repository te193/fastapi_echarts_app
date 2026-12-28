from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from unittest.mock import MagicMock

import pytest
from openpyxl import load_workbook
from test_label_local_store_mysql import local_store

from app.main import build_replenishment_xlsx
from etl.dashboard_daily_update import SchemaConfig
from etl.replenishment_trial_quantity import (
    TRIAL_ADVICE_SQL,
    apply_fixed_trial_quantities,
    fixed_trial_quantity,
    load_trial_advice,
    trial_daily_sales,
    trial_decision,
)


@pytest.mark.parametrize("stage,met,qty,status,expected", [
    (1, 1, 100, "not_ordered", 100), (2, 1, 200, "not_ordered", 200),
    (1, 0, None, "not_eligible", 0), (1, 1, None, "ordered", 0),
    (1, 1, 200, "not_ordered", 0), (3, 1, 200, "not_ordered", 0),
    (1, 1, 100, "ordered", 0), (1, 0, 100, "not_eligible", 0),
])
def test_only_explicit_current_stage_advice_can_trigger(stage, met, qty, status, expected):
    assert fixed_trial_quantity(dict(stage_id=stage, prerequisite_met=met,
        target_purchase_qty=100, recommended_purchase_qty=qty, purchase_status=status)) == expected


def test_export_marks_saved_trial_quantity_without_needing_current_status():
    report = build_replenishment_xlsx({
        "columns": [{"name": "replenish_qty", "label": "补货数量"}],
        "rows": [{"replenish_qty": Decimal("100"), "trial_fixed_replenish_qty": 100}],
    })
    sheet = load_workbook(BytesIO(report)).active
    assert sheet.cell(2, 1).value == 100
    assert "测款首补 100 件" in sheet.cell(2, 2).value


def test_only_current_advice_and_new_inventory_gap_can_replenish(local_store, monkeypatch):
    from etl.replenishment_update import CREATE_REPLENISHMENT_RESULT_SQL, render_replenishment_work_table

    conn, schema = local_store
    conn.select_db(schema)
    schemas = SchemaConfig(schema, schema, schema, schema)
    monkeypatch.setattr("dashboard_core.replenishment_inputs.TRIAL_ADVICE_SQL",
                        TRIAL_ADVICE_SQL.replace("dws_datasync.", f"`{schema}`."))
    with conn.cursor() as cursor:
        cursor.execute("""create temporary table dws_product_operation_status_daily (
            data_date date, entity_type varchar(30), status_id int, country_category varchar(40),
            store varchar(40), msku varchar(40))""")
        cursor.execute("""create temporary table dws_product_new_product_purchase_advice (
            data_date date, country_category varchar(40), store varchar(40), msku varchar(40),
            stage_id int, stage_name varchar(40), prerequisite_met int, recommended_purchase_qty int,
            purchase_status varchar(40), reason varchar(64), first_sellable_date date)""")
        cursor.execute(CREATE_REPLENISHMENT_RESULT_SQL.replace(
            "create table if not exists etl_datasync_test.", "create temporary table "))
        cursor.execute("""create temporary table dashboard_product_performance_daily (
            dt_date date, country_category varchar(40), seller_name_new varchar(40),
            seller_sku_adj varchar(40), sales_qty int, afn_fulfillable_quantity int)""")
        groups = render_replenishment_work_table("tmp_asin_merge_groups", schemas)
        links = render_replenishment_work_table("tmp_asin_merge_assignments", schemas)
        cursor.execute(f"""create temporary table {groups} (
            country_category varchar(40), max_asin varchar(40), group_support_inventory_qty int)""")
        cursor.execute(f"""create temporary table {links} (
            country_category varchar(40), max_asin varchar(40), seller_name_new varchar(40), seller_sku_adj varchar(40))""")
        cursor.execute(f"insert into {groups} values ('欧洲站','merged',250)")
        cursor.execute("create temporary table dashboard_replenishment_disabled_store_sync (seller_name_new varchar(40), country_category varchar(64))")
        cursor.execute("insert into dashboard_replenishment_disabled_store_sync values ('disabled','欧洲站'), ('first','北美站')")
        # Old computed quantity must neither block a genuine gap nor manufacture one.
        for sku, stage, qty, old_qty, stock in [
            ("first", 1, 100, 0, 100), ("second", 2, 200, 60, 2), ("third", 3, None, 150, 1),
            ("no-need", 1, 100, 300, 101), ("disabled", 1, 100, 60, 1), ("normal", 0, None, 80, 1),
            ("no-advice", 1, None, 60, 1), ("missing", 1, None, 60, 1), ("gap", 1, 100, 50, 4),
            ("origin", 1, 100, 100, 80), ("target", 1, 100, 0, 170), ("other", 1, 100, 0, 0),
        ]:
            cursor.execute("""insert into dws_product_operation_status_daily
                values ('2026-12-10','sales_key',%s,'欧洲站',%s,%s)""", (302 if stage else 301, sku, sku))
            if sku != "missing":
                cursor.execute("""insert into dws_product_new_product_purchase_advice
                    values ('2026-12-10','欧洲站',%s,%s,%s,'test',%s,%s,'not_ordered','test','2026-12-09')""",
                    (sku, sku, stage, int(bool(qty)), qty))
            merged = sku in ("origin", "target", "other")
            if merged:
                cursor.execute(f"insert into {links} values ('欧洲站','merged',%s,%s)", (sku, sku))
            cursor.execute("""insert into dashboard_pur_plan_replenish_data
                (cur_date,country_category,seller_name_new,seller_sku_adj,support_inventory_qty,
                 effective_purchase_lead_days,replenish_qty,max_cg_box_pcs,replenish_box_qty,replenish_cost,
                 max_cg_price,max_cg_transport_costs,history_recovery_flag,asin_merge_flag,asin_merge_target,
                 max_asin,followed_flag)
                values ('2026-12-11','欧洲站',%s,%s,%s,10,%s,50,1,1,2,1,1,%s,%s,%s,%s)""",
                (sku, sku, stock, old_qty, int(merged), "target/target" if merged else None,
                 "merged" if merged else sku, int(sku == "origin")))
            for day in (8, 9, 10, 11):
                if sku == "gap" and day == 9:
                    continue
                cursor.execute("""insert into dashboard_product_performance_daily
                    values (%s,'欧洲站',%s,%s,%s,1)""", (date(2026,12,day), sku, sku, 1 if day in (9,10) else 90))
    biz = date(2026, 12, 10)
    with pytest.raises(ValueError, match="缺少 1 条新品采购建议"):
        load_trial_advice(conn, biz, require_coverage=True)
    advice = load_trial_advice(conn, biz)
    assert len(advice) == 11
    apply_fixed_trial_quantities(conn, schemas, date(2026, 12, 11), advice, biz_date=biz)
    with conn.cursor() as cursor:
        cursor.execute("select * from dashboard_pur_plan_replenish_data")
        results = {r["seller_sku_adj"]: r for r in cursor.fetchall()}
    assert {k:v["replenish_qty"] for k,v in results.items() if v["replenish_qty"]} == {
        "first":100, "second":200, "normal":80, "target":100}
    assert results["normal"]["history_recovery_flag"] == 1
    assert all(v["history_recovery_flag"] == 0 for k,v in results.items() if k != "normal")
    assert results["first"]["arrival_inventory_support_days"] == 90
    assert results["first"]["trial_post_support_days"] == 190
    assert results["first"]["trial_fixed_replenish_qty"] == 100
    assert results["no-need"]["support_replenish_level_sort"] == 4
    assert results["second"]["replenish_box_qty"] == 4
    assert results["second"]["replenish_cost"] == 600
    assert results["target"]["daily_avg_sales"] == 3
    assert results["target"]["arrival_inventory_qty"] == 220
    assert results["gap"]["daily_avg_sales"] is None
    assert "2026-12-09" in results["gap"]["replenish_block_reason"]
    assert results["disabled"]["replenish_block_reason"] == "禁补店铺"


@pytest.mark.parametrize("qty", [None, 0, 100, 200])
def test_daily_coverage_checks_the_join_even_when_no_purchase_is_advised(qty):
    source = MagicMock()
    cursor = source.cursor.return_value.__enter__.return_value
    row = dict(country_category="欧洲站", store="shop", msku="A", recommended_purchase_qty=qty)
    cursor.fetchall.side_effect = [[dict(row, advice_matched=1)], [dict(row, advice_matched=0)]]
    assert load_trial_advice(source, date(2026, 12, 10), require_coverage=True) == [row]
    with pytest.raises(ValueError, match="缺少 1 条新品采购建议"):
        load_trial_advice(source, date(2026, 12, 10), require_coverage=True)


def test_missing_status_snapshot_is_not_the_same_as_zero_trials():
    source = MagicMock()
    cursor = source.cursor.return_value.__enter__.return_value
    cursor.fetchall.side_effect = [[], [], [], [{"present": 1}]]
    with pytest.raises(ValueError, match="运营状态快照缺失"):
        load_trial_advice(source, date(2026, 12, 10))
    assert load_trial_advice(source, date(2026, 12, 10)) == []


def test_conflicting_advice_does_not_use_last_row():
    source = MagicMock()
    cursor = source.cursor.return_value.__enter__.return_value
    identity = dict(country_category="欧洲站", store="shop", msku="A")
    cursor.fetchall.return_value = [dict(identity, recommended_purchase_qty=100),
                                    dict(identity, recommended_purchase_qty=None)]
    with pytest.raises(ValueError, match="重复"):
        load_trial_advice(source, date(2026, 12, 10))


def test_trial_daily_sales_uses_elapsed_days_and_half_window_stockout_floor():
    end = date(2026, 12, 21)
    days = {end - timedelta(days=i): dict(qty=6 if i < 5 else 0, in_stock=i < 5, invalid=False)
            for i in range(30)}
    days[end - timedelta(days=30)] = dict(qty=999, in_stock=True, invalid=False)
    # Five days since D1 is a complete launch, not 25 days of stockouts.
    assert trial_daily_sales(end - timedelta(days=4), end, days) == (6, None)
    assert trial_daily_sales(end - timedelta(days=30), end, days) == (2, None)
    for d in days.values():
        d["in_stock"] = True
    assert trial_daily_sales(end - timedelta(days=29), end, days) == (1, None)
    assert trial_daily_sales(None, end, days)[0] is None
    assert trial_daily_sales(end + timedelta(days=1), end, days)[0] is None
    assert trial_daily_sales(end, end, {})[0] is None
    days[end]["in_stock"] = False
    assert trial_daily_sales(end, end, days)[0] is None


@pytest.mark.parametrize("stock,level,qty,post", [
    (0, 1, 100, 100), (30, 1, 100, 120), (45, 1, 100, 135),
    (75, 2, 100, 165), (100, 3, 100, 190), (101, 4, 0, None),
    (None, 5, 0, None),
])
def test_trial_inventory_thresholds_do_not_cap_fixed_advice(stock, level, qty, post):
    end = date(2026, 12, 21)
    source = dict(first_sellable_date=end, stage_id=1, prerequisite_met=1,
                  purchase_status="not_ordered", recommended_purchase_qty=100, store="s", msku="x")
    snapshot = dict(stock=stock, lead_days=10, disabled=False, followed_flag=0, asin_merge_flag=0)
    days = {end: dict(qty=1, in_stock=True, invalid=False)}
    result = trial_decision(source, snapshot, days, end)
    assert (result["level"], result["qty"], result["post_days"]) == (level, qty, post)
    assert trial_decision(source, dict(snapshot, followed_flag=1), days, end)["qty"] == 0
    days[end]["qty"] = 0
    assert trial_decision(source, snapshot, days, end)["qty"] == 0
