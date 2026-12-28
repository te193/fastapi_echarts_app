from datetime import date
from io import BytesIO
from unittest.mock import MagicMock

from openpyxl import load_workbook
import pytest

from app import main
from app.services.replenishment_data import ReplenishmentDataService
from app.services.query_cache import QueryCache


def source_service(source_date, records=()):
    service = ReplenishmentDataService.__new__(ReplenishmentDataService)
    cursor = MagicMock()
    cursor.fetchone.return_value = {"data_date": source_date}
    cursor.fetchall.return_value = list(records)
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.cursor.return_value.__enter__.return_value = cursor
    service.connect_source = MagicMock(return_value=connection)
    return service, cursor


def test_new_product_matches_exact_sales_identity_without_changing_quantity():
    service, cursor = source_service(date(2026, 11, 16), [
        {"country_category": "欧洲站", "store": "Demo", "msku": "NEW",
         "status_id": 302, "status_name": "测款扶持"},
        {"country_category": "欧洲站", "store": "Demo", "msku": "NORMAL",
         "status_id": 301, "status_name": "正常在售"},
    ])
    rows = [dict(country_category=site, seller_name_new=store, seller_sku_adj=sku,
                 replenish_qty=qty) for site, store, sku, qty in [
        ("欧洲站", " demo ", "NEW", 20), ("欧洲站", "other", "NEW", 20),
        ("北美站", "Demo", "NEW", 20), ("欧洲站", "Demo", "OTHER", 20),
        ("欧洲站", "Demo", "NEW", 0), ("欧洲站", "Demo", "NORMAL", 20),
    ]]
    service._attach_new_product_export_marks(rows, date(2026, 11, 17))
    assert [r["new_product_mark"] for r in rows] == ["新品·测款扶持", "", "", "", "新品·测款扶持", ""]
    assert [r["operation_status"] for r in rows] == ["测款扶持", "运营状态待核", "运营状态待核", "运营状态待核", "测款扶持", "正常在售"]
    assert [r["replenish_qty"] for r in rows] == [20, 20, 20, 20, 0, 20]
    assert rows[0]["operation_status_date"] == "2026-11-16"
    queries = " ".join(str(c.args[0]) for c in cursor.execute.call_args_list)
    assert "status_id = 302" not in queries
    assert "status_name" in queries
    assert "entity_type = 'sales_key'" in queries
    assert "label_period" not in queries
    assert "evidence_json" not in queries
    assert "max(data_date) as data_date" in queries
    assert "data_date <= %s" not in queries
    assert cursor.execute.call_count == 2


def test_absent_snapshot_is_unknown_not_non_new():
    service, cursor = source_service(None)
    rows = [{"replenish_qty": 10}]
    service._attach_new_product_export_marks(rows, date(2026, 11, 17))
    assert rows[0]["new_product_mark"] == "新品状态待核"
    assert rows[0]["operation_status"] == "运营状态待核"
    assert cursor.execute.call_count == 1


def test_latest_remote_snapshot_is_used_when_today_has_no_rows():
    service, cursor = source_service(date(2026, 11, 23), [
        {"country_category": "欧洲站", "store": "Demo", "msku": "OLD",
         "status_id": 301, "status_name": "正常在售"},
    ])
    rows = [{"country_category": "欧洲站", "seller_name_new": "Demo",
             "seller_sku_adj": "OLD", "replenish_qty": 10}]
    service._attach_new_product_export_marks(rows, date(2026, 11, 24))
    assert rows[0]["operation_status"] == "正常在售"
    assert rows[0]["operation_status_date"] == "2026-11-23"
    assert rows[0]["new_product_mark"] == ""
    assert cursor.execute.call_count == 2


def test_latest_remote_snapshot_can_be_newer_than_replenishment_snapshot():
    service, cursor = source_service(date(2026, 11, 24), [
        {"country_category": "欧洲站", "store": "Demo", "msku": "NEWEST",
         "status_id": 302, "status_name": "测款扶持"},
    ])
    rows = [{"country_category": "欧洲站", "seller_name_new": "Demo",
             "seller_sku_adj": "NEWEST", "replenish_qty": 10}]
    service._attach_new_product_export_marks(rows, date(2026, 11, 23))
    assert rows[0]["operation_status"] == "测款扶持"
    assert rows[0]["operation_status_date"] == "2026-11-24"
    assert rows[0]["new_product_mark"] == "新品·测款扶持"
    assert cursor.execute.call_count == 2


def test_source_failure_does_not_silently_export_as_non_new():
    service, _ = source_service(None)
    service.connect_source.side_effect = OSError("source unavailable")
    rows = [{"replenish_qty": 10, "country_category": "欧洲站", "seller_name_new": "Demo", "seller_sku_adj": "NEW"}]
    service._attach_new_product_export_marks(rows, date(2026, 11, 17))
    assert rows[0]["new_product_mark"] == "新品状态待核"
    assert rows[0]["operation_status"] == "运营状态待核"
    assert "读取失败" in rows[0]["new_product_note"]
    assert rows[0]["replenish_qty"] == 10


def test_empty_exports_skip_source_and_repeated_exports_reuse_bounded_cache():
    service, cursor = source_service(date(2026, 11, 17))
    service._query_cache = QueryCache(ttl=60, max_entries=128)
    service._attach_new_product_export_marks([], date(2026, 11, 17))
    service.connect_source.assert_not_called()
    for _ in range(2):
        service._attach_new_product_export_marks([
            {"country_category": "欧洲站", "seller_name_new": "Demo", "seller_sku_adj": "OLD"}
        ], date(2026, 11, 17))
    assert cursor.execute.call_count == 2


def test_export_new_product_fills_entire_data_row_and_preserves_overlap_markers():
    rows = []
    for flags in ({}, {"sales_spike_flag": 1}, {"seller_name_new": "blocked", "country_category": "北美站"},
                  {"fllow_flag": "是"}, {"new_product_mark": ""}):
        rows.append(dict({"seller_sku_adj": "NEW", "new_product_mark": "新品·测款扶持",
                          "operation_status_date": "2026-11-16", "replenish_qty": 20,
                          "support_replenish_level_sort": 1}, **flags))
    columns = [{"name": name, "label": name} for name in
               ("seller_sku_adj", "new_product_mark", "replenish_qty")]
    wb = load_workbook(BytesIO(main.build_replenishment_xlsx({"columns": columns, "rows": rows}, {("blocked", "北美站")})))
    sheet = wb.active
    for row in sheet.iter_rows(min_row=2, max_row=5, max_col=3):
        assert all(cell.fill.patternType == "solid" and cell.fill.fgColor.rgb == "FFEDE4F7" for cell in row)
    assert sheet["B2"].font.color.rgb.endswith("7030A0")
    assert sheet["D2"].fill.fgColor.rgb == "FFEDE4F7"
    assert sheet["D3"].fill.fgColor.rgb.endswith("FFF2CC")
    assert sheet["D4"].fill.fgColor.rgb.endswith("F4CCCC")
    assert sheet["D5"].fill.fgColor.rgb.endswith("9DC3E6")
    assert sheet["A5"].border.top.color.rgb.endswith("4472C4")
    assert sheet.max_row == 5
    assert wb["老品紧急补货"]["A2"].fill.fill_type is None
    assert wb["老品紧急补货"]["C2"].value == 20
    assert "新品·测款扶持" in sheet["D2"].value
    assert "2026-11-16" in sheet["D2"].value
    assert all(sheet.cell(i, 3).value == 20 for i in range(2, 6))
    legend = wb["颜色与标注说明"]
    assert legend["B4"].value == "新品期"
    assert legend["C4"].value == "各明细表整行"
    assert all(cell.fill.fgColor.rgb == "FFEDE4F7" for cell in legend[4])


@pytest.mark.parametrize(("stage", "advice", "qty", "expected"), [
    (1, 100, 100, "直接补货"), (2, 200, 200, "直接补货"), (2, 200, 0, "暂缓补货"),
    (1, None, 0, "暂缓补货"), (3, None, 0, "暂缓补货"), (1, None, 100, "人工审核"),
    (2, 200, 100, "人工审核"), (None, None, 0, "人工审核"),
])
def test_trial_export_checks_dated_advice_and_executable_quantity(stage, advice, qty, expected):
    from app.services.replenishment_trial_export import attach_trial_export_actions
    service, cursor = source_service(date(2026, 12, 10), [
        dict(country_category="欧洲站", store="SHOP", msku="NEW", stage_id=stage,
             stage_name="首批试销" if stage == 1 else None, prerequisite_met=int(bool(advice)),
             recommended_purchase_qty=advice, purchase_status="not_ordered", reason="上游说明")
    ])
    row = dict(country_category="欧洲站", seller_name_new="shop", seller_sku_adj="NEW",
               executable_replenish_qty=qty, replenish_qty=100)
    attach_trial_export_actions([row], date(2026, 12, 11), service.connect_source)
    assert cursor.execute.call_args.args[1] == (date(2026, 12, 10),)
    assert row["trial_replenishment_action"] == expected
    assert row["trial_purchase_advice"] == advice
    assert row["replenish_qty"] == 100


def test_trial_action_colors_only_its_cell_and_keeps_advice_reason():
    columns = [{"name": name, "label": name} for name in
               ("new_product_mark", "trial_replenishment_action", "replenish_qty")]
    rows = [
        {"new_product_mark": "新品·测款扶持", "trial_replenishment_action": action,
         "trial_advice_note": label, "replenish_qty": 100}
        for action, label in [("直接补货", "已达标"), ("人工审核", "观察中"), ("暂缓补货", "未出单")]
    ]
    sheet = load_workbook(BytesIO(main.build_replenishment_xlsx({"columns": columns, "rows": rows}))).active
    assert [sheet[f"B{i}"].fill.fgColor.rgb[-6:] for i in (2, 3, 4)] == ["C6EFCE", "FFEB9C", "E7E6E6"]
    assert all(sheet[f"A{i}"].fill.fgColor.rgb == "FFEDE4F7" for i in (2, 3, 4))
    assert "已达标" in sheet["D2"].value and "观察中" in sheet["D3"].value


@pytest.mark.parametrize("coverage,executable,action,color", [
    (None, 100, "直接补货", "C6EFCE"),
    (120, 100, "直接补货", "C6EFCE"),
    (120.001, 100, "人工审核", "FFEB9C"),
    (181.076923, 100, "人工审核", "FFEB9C"),
    (181.076923, 0, "暂缓补货", "E7E6E6"),
])
def test_trial_coverage_review_on_export_keeps_fixed_quantity(coverage, executable, action, color):
    from app.services.replenishment_trial_export import attach_trial_export_actions

    service, _ = source_service(date(2026, 12, 21), [
        dict(country_category="欧洲站", store="Shop", msku="A", stage_id=1, stage_name="首批试销",
             prerequisite_met=1, recommended_purchase_qty=100, purchase_status="not_ordered", reason="达到试销条件")
    ])
    row = dict(country_category="欧洲站", seller_name_new="Shop", seller_sku_adj="A",
               trial_fixed_replenish_qty=100, trial_post_support_days=coverage,
               executable_replenish_qty=executable, replenish_qty=executable)
    attach_trial_export_actions([row], date(2026, 12, 22), service.connect_source)
    columns = [{"name": name, "label": name} for name in
               ("trial_replenishment_action", "trial_post_support_days", "replenish_qty")]
    sheet = load_workbook(BytesIO(main.build_replenishment_xlsx({"columns": columns, "rows": [row]}))).active
    assert sheet["A2"].value == action
    assert sheet["A2"].fill.fgColor.rgb[-6:] == color
    assert sheet["B2"].value == (coverage if executable else None)
    assert sheet["C2"].value == executable
    assert ("超过 120 天" in sheet["D2"].value) == (action == "人工审核")
    if action == "人工审核":
        assert "达到试销条件" in sheet["D2"].value


def test_trial_review_survives_unavailable_advice():
    from app.services.replenishment_trial_export import attach_trial_export_actions

    row = dict(trial_fixed_replenish_qty=100, trial_post_support_days=181, executable_replenish_qty=100)
    attach_trial_export_actions([row], date(2026, 12, 22), MagicMock(side_effect=OSError()))
    assert row["trial_replenishment_action"] == "人工审核"
    assert "181" in row["trial_review_note"]
