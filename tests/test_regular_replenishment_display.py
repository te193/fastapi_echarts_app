"""Exercise the dashboard's generated list, summary and export SQL without a server."""
from datetime import date
import json
import re
import sqlite3
from unittest.mock import MagicMock

import pytest

from app.services.replenishment_data import DECISION_COLUMNS, ReplenishmentDataService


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
            fields.extend(DECISION_COLUMNS)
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
        params["decision_columns"] = DECISION_COLUMNS
    items, total = service._items(conn, filters, params, "", "", 1, 20)
    columns = ["seller_sku_adj", "daily_avg_sales", "replenish_qty", "replenish_box_qty", "replenish_cost"]
    if regular:
        columns += ["regular_rule_version", "regular_route", "regular_reason"]
    export = service._export_items(conn, filters, params, "", "", columns)
    summary = service._summary(conn, filters, params)
    assert total == len(export) == len(items) == summary["sku_count"]
    return {r["msku"]: r for r in items}, {r["seller_sku_adj"]: r for r in export}, summary


def test_large_pages_and_all_keep_missing_data_last_across_page_boundaries(service):
    with sqlite3.connect(":memory:") as db:
        conn = Snapshot(db, regular=True)
        for n in range(503):
            conn.add(f"SKU-{n:03d}", regular_rule_version=VERSION, daily_avg_sales=None,
                     regular_reason="近90天未达标，近180天角色未达标",
                     support_replenish_level="未取得日销", support_replenish_level_sort=10)
        for n in range(2):
            conn.add(f"A-{n}", regular_rule_version=VERSION, daily_avg_sales=None,
                     support_replenish_level="数据缺失", support_replenish_level_sort=10)

        def page(size, number=1, level="all", sort=""):
            filters, params = service._build_where(DAY.isoformat(), level, "all", "all", "all", "", regular_fields=True)
            return service._items(conn, filters, params, sort, "asc", number, size)[0]

        rows = page(0, 5)
        assert len(rows) == 505 and [r["msku"] for r in rows[-2:]] == ["A-0", "A-1"]
        assert len(page(0, level="数据缺失")) == 2
        assert page(0, level="禁补店铺") == []
        assert page(0, sort="msku")[-1]["level"] == "数据缺失"
        for size in (50, 200, 500):
            assert len(page(size)) == size
            assert page(size, 2) == rows[size:size * 2]
        assert page(500, 99) == rows[500:]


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


def test_unavailable_daily_levels_and_placeholders_match_in_filters_items_and_exports(service):
    with sqlite3.connect(":memory:") as db:
        conn = Snapshot(db, regular=True)
        old = dict(regular_rule_version=VERSION, daily_avg_sales=None,
                   support_replenish_level="未取得日销", support_replenish_level_sort=10)
        for msku in ("-", " - ", " ", ""):
            conn.add(msku, **old)
        conn.add("A-1", regular_reason="逐月不稳定，近365天角色未达标", **old)
        conn.add("B", regular_reason="缺近180天标签或组员周期合计，日表不足180天", **old)
        conn.add("C", regular_route="B", regular_reason="路径B仅有1个合格月，至少需要2个", **old)
        conn.add("D", regular_rule_version=VERSION, daily_avg_sales=None,
                 support_replenish_level="销售角色未达标", support_replenish_level_sort=14)
        assert read_rows(service, conn)[2]["sku_count"] == 4
        for level, rank, expected in [("销售角色未达标", 14, {"A-1", "D"}), ("数据缺失", 10, {"B"}),
                                      ("合格月不足", 15, {"C"})]:
            items, _, summary = read_rows(service, conn, level=level)
            assert set(items) == expected and summary["replenish_qty"] == 0
            assert all((item["level"], item["level_sort"]) == (level, rank) for item in items.values())
            filters, params = service._build_where(DAY.isoformat(), level, "all", "all", "all", "", regular_fields=True)
            export = service._export_items(conn, filters, params, "", "", [
                "seller_sku_adj", "support_replenish_level", "support_replenish_level_sort", "replenish_qty",
                "regular_rule_version"])
            assert {(r["seller_sku_adj"], r["support_replenish_level"], r["support_replenish_level_sort"])
                    for r in export} == {(msku, level, rank) for msku in expected}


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
        assert items["legacy"]["decision_stock_qty"] is None
        assert items["legacy"]["trial_fixed_replenish_qty"] is None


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
    cursor.fetchall.return_value = [{"column_name": "trial_fixed_replenish_qty"}]
    assert service._regular_snapshot_columns(conn, DAY) == {"trial_fixed_replenish_qty"}
    cursor.fetchall.return_value = [{"column_name": k} for k in names]
    service.database = "example"
    columns = {c["name"]: c["label"] for c in service._export_columns(conn)}
    assert "regular_detail" not in columns
    assert columns["daily_avg_sales"] == "补货日销"
    assert columns["regular_reason"] == "常规补货判定说明"


def test_drawer_keeps_selected_months_without_leaking_raw_trace_or_non_regular_details(service):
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


def test_drawer_exposes_all_candidate_months_and_future_period_inputs_with_explicit_whitelist(service):
    candidate = dict(month="2026-07", qty=42, natural_daily=1.3548, margin=0.243, passed=True,
                     days=31, observed_days=31, live_days=30, stock_observed_days=30, rank_days=29,
                     rank_median=12.5, trim_each=1, retained_days=28, retained_qty=35, daily=1.25, reason="合格")
    rejected = dict(month="2026-08", observed_days=0, qty=0, live_days=0, reason="无销售记录")
    recent = dict(month="2026-11", days=30, observed_days=29, qty=45, natural_daily=1.5, margin=0.2, passed=True)
    period = dict(passed=False, source="组员周期合计", qty=50, natural_daily=0.5556, margin=-0.08)
    data = dict(months=[dict(candidate, secret="omit"), dict(rejected, margin={}, daily="oops"), None, {"month": "bad"}],
                selected_months=["2026-07"], recent_months=[dict(recent, daily=17.3)],
                partial_months=["2026-11", 7, "bad"], periods={"90": period, "120": period},
                smooth_observed_days=81, continuous=True, declining=False)
    with sqlite3.connect(":memory:") as db:
        conn = Snapshot(db, regular=True)
        conn.add("A", regular_rule_version=VERSION, regular_detail=json.dumps(data))
        items, _, _ = read_rows(service, conn)
        detail = items["A"]["regular_detail"]
        assert detail["months"] == [candidate, rejected]
        assert detail["selected_months"] == [{"month": "2026-07", "daily": 1.25}]
        assert detail["recent_months"] == [recent]
        assert detail["periods"] == {"90": period}
        assert detail["smooth_observed_days"] == 81 and detail["partial_months"] == ["2026-11"]
        assert detail["continuous"] is True and detail["declining"] is False


def test_decision_inputs_keep_stock_and_raw_gap_separate_from_the_executable_quantity(service):
    with sqlite3.connect(":memory:") as db:
        conn = Snapshot(db, regular=True)
        merged = dict(asin_merge_flag=1, regular_rule_version=VERSION, regular_route="B",
                      support_inventory_qty=7, group_fulfillable_quantity=63,
                      arrival_inventory_qty=225, lead_time_demand_qty=25, lead_time_lost_sales_qty=0)
        conn.add("enough", **merged, regular_detail='{"decision_stock_qty":250.0001,"merged":true}',
                 max_cg_price=12.7891, max_cg_transport_costs=3.0546, max_cg_box_pcs=20,
                 base_replenish_need_qty=5, lead_adjusted_replenish_need_qty=30, replenish_need_qty=0,
                 support_replenish_level_sort=4, support_replenish_level="库存充足")
        conn.add("non_target", **merged, support_replenish_level_sort=11, support_replenish_level="非承接链接")
        conn.add("shortage", **(merged | dict(arrival_inventory_qty=0, lead_time_lost_sales_qty=19.125)))
        conn.add("missing", **(merged | dict(lead_time_lost_sales_qty=None)))
        conn.add("zero", **merged, regular_detail='{"decision_stock_qty":0}')
        conn.add("origin", asin_merge_flag=0, regular_rule_version=VERSION, support_inventory_qty=7,
                 asin_merge_reason="跟卖不补货回退原链接", max_cg_transport_costs=None)
        conn.add("trial", 500, trial_fixed_replenish_qty=500, trial_post_support_days=128.9457)
        items, _, _ = read_rows(service, conn)
        target = items["enough"]
        assert target["max_cg_price"] == 12.7891 and target["max_cg_transport_costs"] == 3.0546
        assert target["max_cg_box_pcs"] == 20 and target["group_fulfillable_quantity"] == 63
        assert target["decision_stock_qty"] == target["group_support_inventory_qty"] == 250.0001
        assert target["support_inventory_qty"] == 7 and target["decision_stock_source"] == "snapshot"
        assert target["need_qty"] == target["replenish_qty"] == 0
        assert target["lead_adjusted_replenish_need_qty"] == 30 and target["base_replenish_need_qty"] == 5
        assert items["non_target"]["replenish_qty"] == 0
        assert items["non_target"]["decision_stock_qty"] == 250
        assert items["non_target"]["decision_stock_source"] == "arrival_balance"
        assert items["shortage"]["decision_stock_qty"] == 5.875
        assert items["missing"]["decision_stock_qty"] is items["missing"]["decision_stock_source"] is None
        assert items["zero"]["decision_stock_qty"] == 0
        assert items["origin"]["decision_stock_qty"] == 7 and items["origin"]["decision_stock_source"] == "link"
        assert items["origin"]["group_support_inventory_qty"] is items["origin"]["max_cg_transport_costs"] is None
        assert items["trial"]["trial_fixed_replenish_qty"] == 500 and items["trial"]["trial_post_support_days"] == 128.9457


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


def test_role_and_snapshot_route_filters_match_summary_and_export(service):
    with sqlite3.connect(":memory:") as db:
        conn = Snapshot(db, True)
        role = dict(role_daily_sales_30d=4, role_margin_rate_30d=.22)
        conn.add("history", 240, regular_rule_version=VERSION, regular_route="B", **role)
        conn.add("recent", 120, regular_rule_version=VERSION, regular_route="C")
        conn.add("trial", 100, trial_fixed_replenish_qty=100, **role)
        conn.add("paused", 0, replenish_block_reason="新品期无有效采购建议")
        expr = service._product_category_metric_sql(30)["category_expr"]

        def scope(level="all", category="all", path="all"):
            return service._build_where(DAY.isoformat(), level, category, "all", "all", "",
                                        category_expr=expr, regular_fields=True, has_trial=True, decision_path=path)

        filters, params = scope()
        layer, = service._level_summary(conn, filters, params, expr)
        assert layer["path_mix"] == [
            {"path": "B", "count": 1, "positive": 1},
            {"path": "C", "count": 1, "positive": 1},
            {"path": "302", "count": 2, "positive": 1},
        ]
        assert service._summary(conn, filters, params)["trial_total"]["qty"] == 100
        for where, expected in [
            (scope("建议补货", "潜力产品", "B"), {"history"}),
            (scope("建议补货", "潜力产品", "302"), {"trial"}),
            (scope(path="302"), {"trial", "paused"}),
            (scope("302 · 有建议"), {"trial"}),
        ]:
            assert service._summary(conn, *where)["sku_count"] == len(expected)
            rows = service._export_items(conn, *where, "", "", ["seller_sku_adj"])
            assert {row["seller_sku_adj"] for row in rows} == expected


def test_saved_levels_match_list_filter_totals_and_purchase_sheets(service):
    from app.services.replenishment_workbook import _replenishment_sheet_name

    with sqlite3.connect(":memory:") as db:
        conn = Snapshot(db, regular=True)
        plan = dict(regular_rule_version=VERSION, regular_route="C",
                    support_replenish_level="计划补货", support_replenish_level_sort=3)
        conn.add("merged", 275, asin_merge_flag=1, group_fulfillable_quantity=830,
                 daily_avg_sales=8.63092, arrival_inventory_support_days=89.18, **plan)
        conn.add("single", 90, afn_fulfillable_quantity=8, **plan)
        conn.add("moq", moq_status="below_minimum", calculated_replenish_qty=25, **plan)
        conn.add("trial", 100, trial_fixed_replenish_qty=100, afn_fulfillable_quantity=1)
        items, _, summary = read_rows(service, conn, level="计划补货")
        assert set(items) == {"merged", "single", "moq"}
        assert summary["planned_count"] == 3 and summary["moq_warning_count"] == 1
        assert summary["replenish_qty"] == 365 and summary["calc_msku_count"] == 2
        assert set(read_rows(service, conn, level="低于最小起订量")[0]) == {"moq"}
        assert set(read_rows(service, conn, level="建议补货")[0]) == {"trial"}
        filters, params = service._build_where(DAY.isoformat(), "计划补货", "all", "all", "all", "",
                                               regular_fields=True)
        rows = service._export_items(conn, filters, params, "", "", [
            "seller_sku_adj", "regular_route", "regular_rule_version", "replenish_qty",
            "support_replenish_level", "support_replenish_level_sort"])
        assert len(rows) == 3
        for row in rows:
            item = items[row["seller_sku_adj"]]
            assert item["level"] == row["support_replenish_level"] == "计划补货"
            assert item["level_sort"] == row["support_replenish_level_sort"] == 3
            assert _replenishment_sheet_name(row) == ("老品计划补货" if item["replenish_qty"] else None)


def test_category_counts_do_not_mix_saved_levels_that_share_a_rank(service):
    with sqlite3.connect(":memory:") as db:
        conn = Snapshot(db, regular=True)
        for label in ("日销为0", "缺少有效首次可售日"):
            conn.add(label, support_replenish_level=label, support_replenish_level_sort=5)
        filters, params = service._build_where(DAY.isoformat(), "all", "all", "all", "all", "",
                                               regular_fields=True)
        expr = service._product_category_metric_sql(30)["category_expr"]
        layers = service._level_summary(conn, filters, params, expr)
        assert len(layers) == 2
        for layer in layers:
            assert sum(r["sku_count"] for r in layer["category_mix"]) == layer["sku_count"] == 1
