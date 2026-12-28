"""The order workbook partitions the filtered rows and explains the saved decision."""
from io import BytesIO
import sqlite3

from openpyxl import load_workbook
import pytest

from app import main
from app.services.replenishment_data import _regular_detail, _route_sales_roles, _snapshot_sales_role
from etl.replenishment_roles import role_case


def test_export_partitions_positive_rows_and_retains_all_rows_in_source_order():
    rows = []
    for idx, level in enumerate(("紧急补货", "建议补货", "计划补货"), 1):
        rows.append(dict(seller_sku_adj=f"N{idx}", replenish_qty=100, support_replenish_level=level,
                         trial_fixed_replenish_qty=100))
        rows.append(dict(seller_sku_adj=f"O{idx}", replenish_qty=20, support_replenish_level=level,
                         new_old_product="新品", regular_route="B", route_sales_roles="近180天 潜力产品"))
    rows.extend([dict(seller_sku_adj="blocked", new_product_mark="新品期", replenish_qty=0),
                 dict(seller_sku_adj="none", replenish_qty=None),
                 dict(seller_sku_adj="plan", replenish_qty=42, regular_route="C",
                      support_replenish_level_sort=3, route_sales_roles="近90天 明星产品")])
    cols = [{"name": k, "label": k} for k in ("route_sales_roles", "support_replenish_level",
                                             "replenish_qty", "seller_sku_adj", "regular_route")]
    wb = load_workbook(BytesIO(main.build_replenishment_xlsx({"columns": cols, "rows": rows})))
    assert wb.sheetnames == ["新品补货", "老品紧急补货", "老品建议补货", "老品计划补货", "全部明细（含零补货）", "颜色与标注说明"]
    assert [[c.value for c in ws["A"][1:]] for ws in wb.worksheets[:4]] == [
        ["N1", "N2", "N3"], ["O1"], ["O2"], ["O3", "plan"]]
    assert [cell.value for cell in wb[main.FULL_DETAIL_SHEET]["A"][1:]] == [r["seller_sku_adj"] for r in rows]
    assert wb["老品计划补货"]["D2"].value == "历史优秀"
    assert wb["老品计划补货"]["D3"].value == "近期稳定"
    assert wb["老品计划补货"]["E3"].value == "近90天 明星产品"
    assert all(ws.freeze_panes == "C2" and ws.auto_filter.ref for ws in wb.worksheets[:4])
    assert main._replenishment_sheet_name(dict(replenish_qty=10, support_replenish_level="提前补货")) == "其他补货"


def test_roles_follow_saved_periods_not_the_display_filter_or_historical_rank_months():
    detail = _regular_detail({
        "merged": True, "periods": {"90": {"natural_daily": 6, "margin": 0.20},
                                    "180": {"tag": 102, "natural_daily": 6, "margin": 0.3},
                                    "365": {"tag": 101}},
        "months": [{"month": "2025-08"}],
        "recent_months": [{"month": f"2026-{i:02}", "natural_daily": 2, "margin": margin}
                          for i, margin in zip([9, 10, 11], [0.15, 0.25, 0.24])],
    })
    assert _route_sales_roles("C", detail) == (
        "跟卖组 · 近90天 明星产品\n2026-09 潜力产品  /  2026-10 明星产品  /  2026-11 潜力产品")
    assert _route_sales_roles("B", dict(detail, merged=False)) == "本链接 · 近180天 潜力产品\n近365天 明星产品"
    assert "待核" in _route_sales_roles("C", _regular_detail("invalid"))
    assert _route_sales_roles(None, detail) == ""


@pytest.mark.parametrize("daily,margin", [(0, None), (None, 0.5), (0.9, 0.14), (0.9, 0.15),
                                          (1, 0.15), (5, 0.20), (5.01, 0.20), (5, 0.25), (6, 0.14999)])
def test_trace_role_matches_existing_sql_boundaries(daily, margin):
    with sqlite3.connect(":memory:") as db:
        expected = db.execute(f"select {role_case('d', 'm')} from (select ? d, ? m)", (daily, margin)).fetchone()[0]
    assert _snapshot_sales_role({"natural_daily": daily, "margin": margin}) == (expected or "待核")


def test_order_template_matches_business_column_contract_and_full_detail_is_static():
    common = dict(max_cg_box_pcs=40, max_cg_price=9.4, max_cg_transport_costs=8, replenish_qty=100,
                  seller_name_concat="Shop-DE,Shop-ES", seller_name_copy="Shop-DE",
                  seller_name_ue="Shop", seller_name_new="Shop", abcd_category="明星产品",
                  salable_days=63.22, inventory_support_days=69.11, support_replenish_level="计划补货",
                  regular_route="C", route_sales_roles="跟卖组 · 近90天 明星产品", replenish_cost=1740)
    rows = [
        dict(common, seller_sku_adj="OLD"),
        dict(common, seller_sku_adj="HISTORY", regular_route="B", max_cg_transport_costs=None,
             route_sales_roles="本链接 · 近180天 潜力产品", replenish_cost=None),
        dict(common, seller_sku_adj="TRIAL", regular_route=None, trial_fixed_replenish_qty=100,
             trial_stage="首批试销", trial_replenishment_action="人工审核", max_cg_box_pcs=0),
        dict(common, seller_sku_adj="ZERO", replenish_qty=0, replenish_cost=0),
    ]
    columns = [{"name": k, "label": k} for k in rows[0]]
    binary = main.build_replenishment_xlsx({"columns": columns, "rows": rows})
    book = load_workbook(BytesIO(binary))
    expected = ("数据日期 新老品区分 MSKU FNSKU ASIN SKU 状态 店铺 销售状态 global_tags 产品标签名 新品标记 "
                "运营状态 店铺_复制项 店铺(含ue) 新店铺 国家类别 品名 品牌 负责人 运营团队 RECEIVING状态变更时间 "
                "RECEIVING状态变更次数 单箱数量 采购成本_cny 默认头程费用_含税 补货层级 产品分类 可售天数 "
                "补货数量 补货箱数 补货货值 补货路径").split()
    for sheet in book.worksheets[:4]:
        assert [cell.value for cell in sheet[1][:33]] == expected
        assert sheet["C1"].font.color.rgb.endswith("FF0000")
        assert sheet["H1"].fill.fgColor.rgb.endswith("5B9BD5")
        assert sheet.freeze_panes == "D2"
    old = book["老品计划补货"]
    assert old["AC2"].value == 63.22
    assert old["AE2"].value == "=IF(OR(AD2=0,X2=0),0,ROUND(AD2/X2,0))"
    assert old["AF2"].value == "=(Z2+Y2)*AD2"
    assert "COUNT(Y3:Z3)" in old["AF3"].value
    assert old["AG2"].value == "近期稳定" and old["AG3"].value == "历史优秀"
    assert old["AH2"].value == common["route_sales_roles"]
    assert book["新品补货"]["AG2"].value == "新品试销"
    assert book["新品补货"]["AI2"].value == "人工审核"
    full = book[main.FULL_DETAIL_SHEET]
    assert full.max_row == 5 and full.max_column == len(columns) + 1
    assert all(cell.data_type != "f" for row in full for cell in row)
    values = load_workbook(BytesIO(binary), data_only=True)
    assert values["老品计划补货"]["AE2"].value == 3
    assert values["老品计划补货"]["AF2"].value == 1740
    assert values["老品计划补货"]["AF3"].value is None
    assert values["新品补货"]["AE2"].value == 0
