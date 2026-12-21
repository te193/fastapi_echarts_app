from datetime import date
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


def test_only_current_advice_and_existing_demand_can_replenish(local_store, monkeypatch):
    conn, schema = local_store
    conn.select_db(schema)
    monkeypatch.setattr("etl.replenishment_trial_quantity.TRIAL_ADVICE_SQL",
                        TRIAL_ADVICE_SQL.replace("dws_datasync.", f"`{schema}`."))
    with conn.cursor() as cursor:
        cursor.execute("""create temporary table dws_product_operation_status_daily (
            data_date date, entity_type varchar(30), status_id int, country_category varchar(40),
            store varchar(40), msku varchar(40))""")
        cursor.execute("""create temporary table dws_product_new_product_purchase_advice (
            data_date date, country_category varchar(40), store varchar(40), msku varchar(40),
            stage_id int, stage_name varchar(40), prerequisite_met int, recommended_purchase_qty int,
            purchase_status varchar(40), reason varchar(64))""")
        cursor.execute("""create temporary table dashboard_pur_plan_replenish_data (
            cur_date date, country_category varchar(40), seller_name_new varchar(40), seller_sku_adj varchar(40),
            support_replenish_level_sort int, replenish_qty decimal(18,4), max_cg_box_pcs int,
            replenish_box_qty int, replenish_cost decimal(18,4), max_cg_price decimal(18,4),
            max_cg_transport_costs decimal(18,4), trial_fixed_replenish_qty int,
            history_recovery_flag int, replenish_block_reason varchar(64))""")
        cursor.execute("create temporary table dashboard_replenishment_disabled_store_sync (seller_name_new varchar(40))")
        cursor.execute("insert into dashboard_replenishment_disabled_store_sync values ('disabled')")
        for sku, stage, qty, demand, rank in [
            ("first", 1, 100, 300, 1), ("second", 2, 200, 60, 2), ("third", 3, None, 150, 1),
            ("no-need", 1, 100, 0, 1), ("disabled", 1, 100, 60, 1), ("normal", 0, None, 80, 1),
            ("no-advice", 1, None, 60, 1), ("missing", 1, None, 60, 1), ("history", 1, 100, 50, 4),
        ]:
            cursor.execute("""insert into dws_product_operation_status_daily
                values ('2026-12-10','sales_key',%s,'欧洲站',%s,%s)""", (302 if stage else 301, sku, sku))
            if sku != "missing":
                cursor.execute("""insert into dws_product_new_product_purchase_advice
                    values ('2026-12-10','欧洲站',%s,%s,%s,'test',%s,%s,'not_ordered','test')""",
                    (sku, sku, stage, int(bool(qty)), qty))
            cursor.execute("""insert into dashboard_pur_plan_replenish_data
                values ('2026-12-11','欧洲站',%s,%s,%s,%s,50,1,1,2,1,null,1,null)""", (sku, sku, rank, demand))
    advice = load_trial_advice(conn, date(2026, 12, 10))
    assert len(advice) == 8
    apply_fixed_trial_quantities(conn, SchemaConfig(schema, schema, schema, schema), date(2026, 12, 11), advice)
    with conn.cursor() as cursor:
        cursor.execute("""select seller_sku_adj, replenish_qty, replenish_box_qty, replenish_cost,
            trial_fixed_replenish_qty, history_recovery_flag from dashboard_pur_plan_replenish_data""")
        results = {r.pop("seller_sku_adj"): tuple(r.values()) for r in cursor.fetchall()}
    assert results.pop("first") == (100, 2, 300, 100, 0)
    assert results.pop("second") == (200, 4, 600, 200, 0)
    assert results.pop("normal") == (80, 1, 1, None, 1)
    assert set(results.values()) == {(0, 0, 0, None, 0)}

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
