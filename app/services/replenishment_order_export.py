"""Column contract for the team's 补货数据 order sheets, independent of the uploaded file."""
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
from shutil import copyfileobj
from xml.etree import ElementTree as ET
from zipfile import ZipFile


# Keep A:AF stable for copying into the team's downstream workbook.
ORDER_FIELDS = (
    ("cur_date", "数据日期", 14),
    ("new_old_product", "新老品区分", 12),
    ("seller_sku_adj", "MSKU", 18),
    ("max_fnsku", "FNSKU", 16),
    ("max_asin", "ASIN", 16),
    ("max_sku", "SKU", 20),
    ("marketplace_status", "状态", 81),
    ("seller_name_concat", "店铺", 37),
    ("sales_status", "销售状态", 12),
    ("global_tags", "global_tags", 19),
    ("product_tags", "产品标签名", 19),
    ("new_product_mark", "新品标记", 19),
    ("operation_status", "运营状态", 19),
    ("seller_name_copy", "店铺_复制项", 19),
    ("seller_name_ue", "店铺(含ue)", 16),
    ("seller_name_new", "新店铺", 17),
    ("country_category", "国家类别", 12),
    ("max_local_name", "品名", 37),
    ("max_brand_name", "品牌", 16),
    ("principal", "负责人", 12),
    ("sales_team_1", "运营团队", 16),
    ("max_receiving_time", "RECEIVING状态变更时间", 22),
    ("receiving_cnt", "RECEIVING状态变更次数", 15),
    ("max_cg_box_pcs", "单箱数量", 11),
    ("max_cg_price", "采购成本_cny", 13),
    ("max_cg_transport_costs", "默认头程费用_含税", 14),
    ("support_replenish_level", "补货层级", 14),
    ("abcd_category", "产品分类", 14),
    ("salable_days", "可售天数", 12),
    ("replenish_qty", "补货数量", 12),
    ("replenish_box_qty", "补货箱数", 12),
    ("replenish_cost", "补货货值", 16),
)
RED_HEADERS = {"seller_sku_adj", "product_tags", "seller_name_copy", "country_category",
               "max_cg_box_pcs", "replenish_qty", "replenish_box_qty", "replenish_cost"}
ORDER_FORMATS = {
    "max_cg_price": "0.00##", "max_cg_transport_costs": "0.00##", "salable_days": "0.00",
    "replenish_qty": "#,##0", "replenish_box_qty": "#,##0", "replenish_cost": "#,##0.00",
}


def order_columns(new_product: bool) -> list[dict]:
    fields = [*ORDER_FIELDS, ("regular_route", "补货路径", 16)]
    if new_product:
        fields.extend([
            ("trial_stage", "新品阶段", 16),
            ("trial_replenishment_action", "新品补货处理", 18),
            ("trial_purchase_advice", "上游建议采购量", 16),
            ("trial_post_support_days", "新品补货后可售天数", 18),
        ])
    else:
        fields.append(("route_sales_roles", "路径销售角色", 66))
    fields.append(("export_annotations", "导出标注", 42))
    return [{"name": name, "label": label, "width": width} for name, label, width in fields]


def order_formulas(row: dict, index: int, cache: dict) -> dict:
    """AE and AF follow edits to AD. Missing cost components must not imply a zero cost."""
    qty = Decimal(str(row["replenish_qty"]))
    size = Decimal(str(row.get("max_cg_box_pcs") or 0))
    cache[f"AE{index}"] = (qty / size).quantize(Decimal(1), rounding=ROUND_HALF_UP) if size else 0
    formulas = {"replenish_box_qty": f"=IF(OR(AD{index}=0,X{index}=0),0,ROUND(AD{index}/X{index},0))"}
    price, freight = row.get("max_cg_price"), row.get("max_cg_transport_costs")
    if price is not None and freight is not None:
        formulas["replenish_cost"] = f"=(Z{index}+Y{index})*AD{index}"
        cache[f"AF{index}"] = (Decimal(str(price)) + Decimal(str(freight))) * qty
    else:
        formulas["replenish_cost"] = f'=IF(COUNT(Y{index}:Z{index})=2,(Z{index}+Y{index})*AD{index},"")'
    return formulas


def cache_order_results(data: bytes, sheets: dict) -> bytes:
    """openpyxl writes empty formula caches. Supply initial values for read-only importers."""
    if not sheets:
        return data
    output = BytesIO()
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with ZipFile(BytesIO(data)) as source, ZipFile(output, "w") as target:
        for member in source.infolist():
            values = sheets.get(member.filename)
            if not values:
                # In particular, stream the much larger, unmodified full-detail sheet.
                with source.open(member) as src, target.open(member, "w") as dst:
                    copyfileobj(src, dst)
                continue
            root = ET.fromstring(source.read(member))
            for cell in root.iter(ns + "c"):
                address = cell.get("r")
                if address in values and cell.find(ns + "f") is not None:
                    value = cell.find(ns + "v")
                    if value is None:
                        value = ET.SubElement(cell, ns + "v")
                    value.text = str(values[address])
            target.writestr(member, ET.tostring(root, encoding="utf-8"))
    return output.getvalue()
