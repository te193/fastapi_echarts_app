"""Exercise the dashboard's generated list, summary and export SQL without a server."""
from datetime import date
import json
import re
import sqlite3
from unittest.mock import MagicMock

import pytest

from app.services.replenishment_data import ReplenishmentDataService


DAY = date(2026, 12, 22)
VERSION = "regular_nonpeak_v1"


class Snapshot:
    """An in-memory snapshot with the role columns normally joined by the dashboard."""

    def __init__(self, db, regular):
        self.db = db
        db.row_factory = sqlite3.Row
        db.create_function("concat", -1, lambda *values: "".join(map(str, values)))
        fields = """
            cur_date country_category seller_name_new seller_sku_adj max_sku sales_status
            support_replenish_level support_replenish_level_sort daily_avg_sales
            role_daily_sales_30d role_margin_rate_30d inventory_support_days
            effective_purchase_lead_days purchase_lead_status arrival_inventory_support_days
            arrival_inventory_qty lead_time_demand_qty lead_time_stockout_flag lead_time_stockout_days
            support_inventory_qty available_total afn_fulfillable_quantity oversea_valid_quantity
            oversea_shipping_quantity stock_up_num local_quantity sc_quantity_purchase_plan
            final_sales_30d replenish_need_qty supplier_moq moq_shortfall_qty moq_status
            calculated_replenish_qty calculated_replenish_box_qty calculated_replenish_cost
            executable_replenish_qty executable_replenish_box_qty executable_replenish_cost
            replenish_qty replenish_box_qty replenish_cost max_cg_box_pcs max_cg_price
            max_cg_transport_costs history_recovery_flag fllow_flag followed_flag
            followed_by_count followed_by_links follow_origin_link global_tags replenish_block_reason
            asin_merge_flag asin_merge_target asin_merge_reason
        """.split()
        if regular:
            fields += ["regular_route", "regular_rule_version", "regular_reason", "regular_detail"]
        db.execute(f"create table snapshot ({','.join(fields)})")

    def add(self, sku, qty=0, **overrides):
        row = dict(cur_date=DAY.isoformat(), country_category="欧洲站", seller_name_new="shop",
                   seller_sku_adj=sku, sales_status="在售中", moq_status="met",
                   support_replenish_level="建议补货", support_replenish_level_sort=2,
                   daily_avg_sales=2.125, role_daily_sales_30d=0.25, role_margin_rate_30d=0.1,
                   max_cg_price=3.0, max_cg_transport_costs=0.25,
                   executable_replenish_qty=qty, executable_replenish_box_qty=qty // 10,
                   executable_replenish_cost=qty * 3.25, replenish_qty=qty,
                   calculated_replenish_qty=qty, asin_merge_flag=0, history_recovery_flag=0)
        row.update(overrides)
        self.db.execute(f"insert into snapshot ({','.join(row)}) values ({','.join('?' for _ in row)})",
                        tuple(row.values()))

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params):
        sql = re.sub(r"%\((\w+)\)s", r":\1", query)
        self.result = self.db.execute(sql, params)

    def fetchall(self):
        rows = [dict(row) for row in self.result]
        for row in rows:
            if row.get("cur_date"):
                row["cur_date"] = date.fromisoformat(row["cur_date"])
        return rows

    def fetchone(self):
        return dict(self.result.fetchone())


@pytest.fixture
def service():
    source = ReplenishmentDataService.__new__(ReplenishmentDataService)
    source._role_source = lambda *args: "snapshot"
    source._attach_country_summaries = lambda *args: None
    return source


def read_rows(service, conn, *, regular=True, level="all"):
    filters, params = service._build_where(DAY.isoformat(), level, "all", "all", "all", "",
                                           regular_fields=regular)
    if regular:
        params["regular_detail_available"] = True
    items, total = service._items(conn, filters, params, "", "", 1, 20)
    columns = ["seller_sku_adj", "daily_avg_sales", "replenish_qty", "replenish_box_qty", "replenish_cost"]
    if regular:
        columns += ["regular_rule_version", "regular_route", "regular_reason"]
    export = service._export_items(conn, filters, params, "", "", columns)
    summary = service._summary(conn, filters, params)
    assert total == len(export) == len(items) == summary["sku_count"]
    return {r["msku"]: r for r in items}, {r["seller_sku_adj"]: r for r in export}, summary


def test_regular_rows_preserve_missing_daily_and_keep_below_moq_demand_separate(service):
    with sqlite3.connect(":memory:") as db:
        conn = Snapshot(db, regular=True)
        conn.add("pause", regular_rule_version=VERSION, regular_route="B", daily_avg_sales=None,
                 support_replenish_level="未取得日销", support_replenish_level_sort=10,
                 regular_reason="路径B仅有1个合格月，至少需要2个", asin_merge_flag=1)
        conn.add("zero", regular_rule_version=VERSION, daily_avg_sales=0,
                 support_replenish_level="日销为0", support_replenish_level_sort=5)
        conn.add("moq", regular_rule_version=VERSION, regular_route="C", moq_status="below_minimum",
                 calculated_replenish_qty=38, calculated_replenish_box_qty=1, calculated_replenish_cost=100)
        items, export, summary = read_rows(service, conn)
        assert items["pause"]["daily_sales"] is export["pause"]["daily_avg_sales"] is None
        assert items["pause"]["regular_reason"] == export["pause"]["regular_reason"]
        assert items["pause"]["asin_merge_reason"] != "同ASIN库存充足不补货"
        assert items["zero"]["daily_sales"] == 0
        assert items["moq"]["calculated_replenish_qty"] == summary["moq_warning_calculated_qty"] == 38
        assert items["moq"]["replenish_qty"] == export["moq"]["replenish_qty"] == 0
        assert export["moq"]["replenish_box_qty"] == export["moq"]["replenish_cost"] == 0
        assert summary["replenish_qty"] == summary["replenish_cost"] == 0
        assert list(read_rows(service, conn, level="未取得日销")[0]) == ["pause"]


def test_filters_keep_one_recipient_and_split_theoretical_and_live_suggestions(service):
    with sqlite3.connect(":memory:") as db:
        conn = Snapshot(db, regular=True)
        group = dict(regular_rule_version=VERSION, regular_route="C", asin_merge_flag=1,
                     asin_merge_target="shop/target")
        conn.add("target", 80, sales_status="停售中", **group)
        conn.add("source", support_replenish_level="非承接链接", support_replenish_level_sort=11,
                 asin_merge_reason="同ASIN已合并至主链接", **group)
        conn.add("live", 50, regular_rule_version=VERSION, regular_route="B")
        conn.add("trial", 100)
        conn.add("trial-no-advice", 0, moq_status="not_applicable", replenish_block_reason="新品期无有效采购建议")
        items, export, summary = read_rows(service, conn)
        assert items["source"]["replenish_qty"] == export["source"]["replenish_qty"] == 0
        assert items["target"]["daily_sales"] == 2.125
        assert items["target"]["category_daily_sales_30d"] == 0.25
        assert summary["calc_msku_count"] == 3 and summary["replenish_qty"] == 230
        assert summary["regular_total"] == {"count": 2, "qty": 130, "cost": 422.5, "missing_cost_count": 0}
        assert summary["other_total"] == {"count": 1, "qty": 100, "cost": 325, "missing_cost_count": 0}
        expected = {"在售建议": 50, "承接停售": 80, "路径 B · 有建议": 50, "路径 C · 有建议": 80, "缺销售状态": 0}
        assert {r["filter"]: r["qty"] for r in summary["regular_suggestions"]} == expected
        for label, qty in expected.items():
            items, export, selected = read_rows(service, conn, level=label)
            assert selected["replenish_qty"] == sum(row["replenish_qty"] for row in export.values()) == qty
            assert selected["replenish_cost"] == qty * 3.25
            assert selected["other_total"]["qty"] == 0
            assert set(items) == set(export)
        assert set(read_rows(service, conn, level="路径 C · 近期稳定")[0]) == {"source", "target"}


def test_missing_costs_are_flagged_without_losing_quantity_or_overwriting_real_zero_costs(service):
    with sqlite3.connect(":memory:") as db:
        conn = Snapshot(db, regular=True)
        regular = dict(regular_rule_version=VERSION, regular_route="B")
        conn.add("no_price", 20, max_cg_price=None, executable_replenish_cost=0, **regular)
        conn.add("no_freight", 10, max_cg_transport_costs=None, executable_replenish_cost=None, **regular)
        conn.add("known", 30, regular_rule_version=VERSION, regular_route="C")
        conn.add("free", 5, max_cg_price=0, max_cg_transport_costs=0, executable_replenish_cost=0,
                 regular_rule_version=VERSION, regular_route="C")
        items, export, summary = read_rows(service, conn)
        for sku in ("no_price", "no_freight"):
            assert items[sku]["cost"] is export[sku]["replenish_cost"] is None
        assert items["free"]["cost"] == export["free"]["replenish_cost"] == 0
        assert summary["regular_total"] == {"count": 4, "qty": 65, "cost": 97.5, "missing_cost_count": 2}
        assert summary["replenish_cost"] == 97.5
        groups = {g["label"]: g for g in summary["regular_suggestions"]}
        assert groups["常规在售"]["missing_cost_count"] == 2
        assert groups["路径 B · 有建议"]["cost"] is None


@pytest.mark.parametrize("upgraded", [False, True])
def test_legacy_export_retains_its_below_moq_values_on_either_schema(service, upgraded):
    with sqlite3.connect(":memory:") as db:
        conn = Snapshot(db, regular=upgraded)
        conn.add("legacy", moq_status="below_minimum", calculated_replenish_qty=25)
        items, export, summary = read_rows(service, conn, regular=upgraded)
        assert items["legacy"]["replenish_qty"] == export["legacy"]["replenish_qty"] == 25
        assert summary["replenish_qty"] == 0


def test_schema_check_never_requests_missing_columns_or_exports_raw_trace(service):
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [{"column_name": "regular_rule_version"}]
    assert not service._regular_snapshot_columns(conn, DAY)
    assert cursor.execute.call_count == 1
    # MySQL reports COLUMN_NAME in upper case unless the query specifies the alias.
    assert "column_name as column_name" in cursor.execute.call_args.args[0]
    names = ["regular_route", "regular_reason", "regular_rule_version", "regular_detail", "daily_avg_sales"]
    cursor.fetchall.return_value = [{"column_name": k} for k in names]
    cursor.fetchone.return_value = {"1": 1}
    assert "regular_detail" in service._regular_snapshot_columns(conn, DAY)
    cursor.fetchall.return_value = [{"column_name": k} for k in names[:3]]
    assert service._regular_snapshot_columns(conn, DAY) == set(names[:3])
    cursor.fetchall.return_value = [{"column_name": k} for k in names]
    cursor.fetchone.return_value = None
    assert not service._regular_snapshot_columns(conn, DAY)
    service.database = "example"
    columns = {c["name"]: c["label"] for c in service._export_columns(conn)}
    assert "regular_detail" not in columns
    assert columns["daily_avg_sales"] == "补货日销"
    assert columns["regular_reason"] == "常规补货判定说明"


def test_drawer_exposes_only_selected_months_without_leaking_raw_trace_or_non_regular_details(service):
    trace = json.dumps({
        "merged": True, "member_count": 2, "biz_date": "2026-12-21",
        "periods": {"90": {"tag": 101, "passed": True, "source": "整体标签", "other": "skip"}},
        "recent_months": [{"month": "2026-10", "passed": False}],
        "months": [{"month": "2026-01", "daily": 3.2, "rank_median": 23},
                   {"month": "2026-02", "daily": 4.5}],
        "selected_months": ["2026-01"], "take_min": True, "down": False,
        "smooth_live_days": 18, "smooth_missing_days": 0, "smooth_daily": 3.5,
        "smooth_window": [["2026-08-03", "2026-10-31"]], "internal": "skip"
    })
    with sqlite3.connect(":memory:") as db:
        conn = Snapshot(db, regular=True)
        conn.add("group", regular_rule_version=VERSION, regular_detail=trace)
        conn.add("trial", regular_detail=trace)
        conn.add("broken", regular_rule_version=VERSION, regular_detail="{invalid", regular_reason="缺销售记录")
        conn.add("bad_fields", regular_rule_version=VERSION,
                 regular_detail='{"periods":[],"months":[null],"smooth_daily":NaN,"smooth_window":[0]}')
        items, export, _ = read_rows(service, conn)
        detail = items["group"]["regular_detail"]
        assert detail["selected_months"] == [{"month": "2026-01", "daily": 3.2}]
        assert detail["periods"]["90"] == {"tag": 101, "passed": True, "source": "整体标签"}
        assert detail["recent_months"][0]["passed"] is False
        assert detail["down"] is False and detail["smooth_missing_days"] == 0
        assert detail["smooth_window"] == [["2026-08-03", "2026-10-31"]]
        assert "internal" not in detail and "regular_detail" not in export["group"]
        assert items["trial"]["regular_detail"] is items["broken"]["regular_detail"] is None
        assert items["broken"]["regular_reason"] == "缺销售记录"
        assert "smooth_daily" not in items["bad_fields"]["regular_detail"]


def test_stale_history_restore_does_not_add_a_box_to_regular_results(service):
    with sqlite3.connect(":memory:") as db:
        conn = Snapshot(db, regular=True)
        old = dict(history_recovery_flag=1, support_replenish_level_sort=4,
                   moq_status=None, max_cg_box_pcs=15, max_cg_price=2, max_cg_transport_costs=1)
        conn.add("legacy", **old)
        conn.add("inactive", regular_rule_version=VERSION, **old)
        items, export, summary = read_rows(service, conn)
        assert items["inactive"]["replenish_qty"] == export["inactive"]["replenish_qty"] == 0
        assert items["legacy"]["replenish_qty"] == export["legacy"]["replenish_qty"] == 15
        assert summary["replenish_qty"] == 15 and summary["replenish_cost"] == 45
