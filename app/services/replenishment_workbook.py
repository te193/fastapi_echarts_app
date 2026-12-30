"""Build the purchasing sheets and appendices without depending on FastAPI."""
import io
from decimal import Decimal
from typing import Callable

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from dashboard_core.replenishment_roles import ROUTE_LABELS
from .export_values import TWO_DECIMAL_EXPORT_COLUMNS, csv_cell_value
from .replenishment_order_export import (
    ORDER_FORMATS, RED_HEADERS, cache_order_results, order_columns, order_formulas,
)


REPLENISHMENT_EXPORT_HEADER_COMMENTS = {
    "support_replenish_level": "取当日补货快照的层级。常规补货按预计到货时的可售天数分层，当前 FBA 可售天数仅供参考。未达起订量时可执行数量为零。",
    "regular_route": "近期稳定（C）按近90天和最近三个完整自然月判定。历史优秀（B）按近180天和365天判定。",
    "route_sales_roles": "取本次补货判定快照。C 展示近90天及最近三个完整自然月，B 展示近180天和365天。跟卖组按组员合计判定。",
    "fba_local_quantity": "FBA本地 = FBA总库存+本地库存",
    "total": "FBA总库存 = FBA可售+FBA预留+待调仓+标发在途+入库中",
    "available_total": "FBA可用库存 = FBA可售+待调仓+FBA预留+入库中（此字段可在业务配置中自定义）",
    "afn_fulfillable_quantity": "FBA可售库存 = afn fulfillable",
    "stock_up_num": "FBA在途 = 实际在途发货单发货数量-签收数量",
    "afn_unsellable_quantity": "FBA不可售 = Unfulfillable",
    "sc_quantity_local_valid": (
        "本地可用 = 配对SKU的可用量+可用锁定量+期望可用量，"
        "仅组合产品包含期望可用量；点击设置-业务配置-补货建议中自定义"
    ),
    "sc_quantity_purchase_shipping": "采购在途 = 目的仓为本地仓的调拨单待收货量",
    "sc_quantity_purchase_plan": (
        "采购计划 = 配对SKU相关采购计划单待采购量统计数据："
        "采购计划（待审批）+采购计划（待采购）"
    ),
    "sc_quantity_local_qc": (
        "本地质检 = 配对SKU的待检待上架量（汇总SKU无绑定FNSKU数量与SKU+FNSKU数量）"
    ),
    "local_quantity": "本地库存 = 本地可用+采购在途+采购计划+本地质检",
    "export_annotations": "逐项列出本行实际触发的提醒；颜色、边框及触发条件详见最后的“颜色与标注说明”Sheet。标注不修改补货数量。",
    "trial_replenishment_action": "上游建议与可执行量一致且大于0时，补货后可售超过120天标为人工审核，保留建议量。无建议或可执行量为0时暂缓补货。资料缺失或数量冲突时人工审核。",
    "final_sales_3d": (
        "黄色提醒包括：1. 当前3天销量集中；2. 最新完整销售日疑似单日爆单；"
        "3. 近30天内已确认爆单后恢复正常，但异常销量仍影响当前补货日销。"
        "黄色仅用于人工复核，不修改补货数量。"
    ),
}
REPLENISHMENT_SALES_CONCENTRATION_FILL = PatternFill(
    fill_type="solid",
    fgColor="FFF2CC",
)
REPLENISHMENT_DISABLED_STORE_FILL = PatternFill(
    fill_type="solid",
    fgColor="F4CCCC",
)
REPLENISHMENT_COMBINED_WARNING_FILL = PatternFill(
    fill_type="solid",
    fgColor="F4B183",
)
REPLENISHMENT_NEW_PRODUCT_FILL = PatternFill(fill_type="solid", fgColor="FFEDE4F7")
REPLENISHMENT_TRIAL_ACTION_FILLS = {
    "直接补货": PatternFill(fill_type="solid", fgColor="FFC6EFCE"),
    "人工审核": PatternFill(fill_type="solid", fgColor="FFFFEB9C"),
    "暂缓补货": PatternFill(fill_type="solid", fgColor="FFE7E6E6"),
}
REPLENISHMENT_NEW_PRODUCT_FONT = Font(name="微软雅黑", size=11, bold=True, color="7030A0")
REPLENISHMENT_FOLLOW_BORDER_SIDE = Side(
    style="thick",
    color="4472C4",
)
REPLENISHMENT_FOLLOWED_INACTIVE_BORDER_SIDE = Side(
    style="thick",
    color="008C95",
)
REPLENISHMENT_FOLLOW_FILL = PatternFill(
    fill_type="solid",
    fgColor="FF9DC3E6",
)
REPLENISHMENT_FOLLOWED_INACTIVE_FILL = PatternFill(
    fill_type="solid",
    fgColor="FFA2D5D0",
)
REPLENISHMENT_EXPORT_HIDDEN_COLUMNS = {
    "onsale_sites",
    "unsale_sites",
    "marketplace_concat",
    "fba_local_quantity",
    "stock_up_num",
    "pre_daily_avg_sales",
    "pre_normal_replenish_need_qty",
    "pre_replenish_trigger_qty",
    "hist_90d_instock_days",
    "hist_90d_instock_sales",
    "hist_90d_instock_daily_sales",
    "history_recovery_need_qty",
    "history_recovery_flag",
    "support_inventory_qty",
    "predict_abcd_category",
    "r_90d_salable_days",
    "sales_180d",
    "sales_90d",
    "amount_180d",
    "amount_90d",
    "pprofit_180d",
    "pprofit_90d",
    "pprofit_ratio_180d",
    "pprofit_ratio_90d",
    "60d_stocko_qty",
    "90d_stocko_qty",
    "180d_stocko_qty",
    "amz_instock_sales_ratio",
    "instock_intrans_pur_sales_ratio",
    "purchase_lead_days_raw",
    "effective_purchase_lead_days",
    "purchase_lead_status",
    "arrival_inventory_support_days",
    "arrival_inventory_qty",
    "lead_time_demand_qty",
    "lead_time_stockout_flag",
    "lead_time_stockout_days",
    "fllow_flag",
    "followed_flag",
    "followed_by_count",
    "followed_by_links",
    "follow_origin_link",
    "replenish_block_reason",
    "asin_merge_flag",
    "asin_merge_target",
    "asin_merge_reason",
    "supplier_moq",
    "moq_status",
    "moq_shortfall_qty",
    "created_at",
    "updated_at",
}


def xlsx_cell_value(value, column: str | None = None):
    if isinstance(value, Decimal):
        return value
    return csv_cell_value(value, column)


def is_replenishment_sales_concentrated(row: dict) -> bool:
    try:
        level_sort = int(row.get("support_replenish_level_sort") or 0)
        sales_3d = Decimal(str(row.get("final_sales_3d") or 0))
        sales_7d = Decimal(str(row.get("final_sales_7d") or 0))
        replenish_qty = Decimal(str(row.get("replenish_qty") or 0))
    except (ArithmeticError, TypeError, ValueError):
        return False

    if level_sort not in (1, 2, 3):
        return False
    if replenish_qty <= 0:
        return False
    sales_spike_flag = str(row.get("sales_spike_flag") or 0).strip().lower()
    if sales_spike_flag in {"1", "1.0", "true", "yes", "是"}:
        return True
    if sales_7d < 10:
        return False
    return sales_3d * 10 >= sales_7d * 7


def is_disabled_replenishment_store_with_qty(row: dict, disabled_stores: set[tuple[str, str]]) -> bool:
    store = str(row.get("seller_name_new") or "").strip().casefold()
    region = str(row.get("country_category") or "").strip()
    if not store or not region or (store, region) not in disabled_stores:
        return False
    try:
        return Decimal(str(row.get("replenish_qty") or 0)) > 0
    except (ArithmeticError, TypeError, ValueError):
        return False


def is_follow_link(row: dict) -> bool:
    follow_value = row.get("fllow_flag")
    if follow_value is None or isinstance(follow_value, bool):
        return False
    if isinstance(follow_value, str):
        return follow_value.strip().casefold() in {"是", "yes", "true", "0", "0.0"}
    try:
        return Decimal(str(follow_value)) == 0
    except (ArithmeticError, TypeError, ValueError):
        return False


def is_follow_replenishment_with_qty(row: dict) -> bool:
    if not is_follow_link(row):
        return False
    try:
        return Decimal(str(row.get("replenish_qty") or 0)) > 0
    except (ArithmeticError, TypeError, ValueError):
        return False


def add_replenishment_export_legend(workbook: Workbook, *, include_trial: bool = False) -> None:
    sheet = workbook.create_sheet("颜色与标注说明")
    sheet.append(["补货导出 · 颜色与标注说明"])
    sheet.merge_cells("A1:E1")
    sheet["A1"].font = Font(name="微软雅黑", size=16, bold=True, color="1F4E78")
    sheet.row_dimensions[1].height = 32
    sheet.append(["清货名单强制拦截，补货数量、箱数及货值置零；其他颜色和标注仅供复核，不调整补货数量，无提醒不代表审核通过。"])
    sheet.merge_cells("A2:E2")
    sheet.row_dimensions[2].height = 30
    sheet.append(["样式示例", "标注名称", "出现位置", "含义与触发条件", "阅读与处理建议"])
    entries = [
        ("浅紫底色／深紫文字", "新品期", "各明细表整行", "运营状态日快照中302新品期。按国家类别、店铺和MSKU匹配，商品数据列使用浅紫底色。", "在新品标记列筛选浅紫。状态日期见导出标注。预警色优先显示在导出标注列，跟卖边框仍可识别。", REPLENISHMENT_NEW_PRODUCT_FILL, "7030A0"),
        *([
            ("浅绿底色", "直接补货", "新品补货处理", "上游建议与可执行量一致且大于0，未触发人工审核。", "建议日期与原因见导出标注。", REPLENISHMENT_TRIAL_ACTION_FILLS["直接补货"], None),
            ("浅黄底色", "人工审核", "新品补货处理", "新品补货后可售超过120天、资料缺失、数量冲突或命中禁补店铺提示。", "复核后再处理。", REPLENISHMENT_TRIAL_ACTION_FILLS["人工审核"], None),
            ("灰色底色", "暂缓补货", "新品补货处理", "无采购建议或没有可执行补货量。", "建议日期与原因见导出标注。", REPLENISHMENT_TRIAL_ACTION_FILLS["暂缓补货"], None),
        ] if include_trial else []),
        ("黄色底色", "销量异常，请复核", "各明细表整行。新品期行见导出标注。", "紧急/建议/计划补货且数量＞0；近7天销量≥10且近3天占比≥70%，或命中系统单日爆单提醒。", "复核销量集中或爆单对日销的影响；黄色不代表已确认销量造假。", REPLENISHMENT_SALES_CONCENTRATION_FILL, None),
        ("红色底色", "禁补店铺仍有补货量", "各明细表整行。新品期行见导出标注。", "该店铺在当前国家类别配置为不补货，但本次导出补货数量＞0。", "核对店铺补货资格及承接链接；导出提示不自行清零。", REPLENISHMENT_DISABLED_STORE_FILL, None),
        ("橙色底色", "销量异常＋禁补店铺", "各明细表整行。新品期行见导出标注。", "同时触发黄色与红色条件，使用橙色提示。", "两项原因均需复核，不是另一个独立等级。", REPLENISHMENT_COMBINED_WARNING_FILL, None),
        ("深蓝粗边框／浅蓝底色", "跟卖补货", "跟卖链接整行", "有补货量且未触发浅青标识的跟卖链接，整行加深蓝框并填浅蓝底色。已有预警或新品底色时优先显示原色。", "在导出标注列筛选浅蓝。新品期行同时有预警时，看蓝框和标注文字。", REPLENISHMENT_FOLLOW_FILL, None),
        ("深青绿色粗边框／浅青底色", "跟卖链接的原链接近30天无销量和库存", "跟卖链接整行", "对应原链接的30天销量、FBA可售和在途逐日均为0，且每天都有记录时，跟卖链接整行加深青框并填浅青底色。已有预警或新品底色时优先显示原色。", "在导出标注列筛选浅青。新品期行同时有预警时，看青框和标注文字。", REPLENISHMENT_FOLLOWED_INACTIVE_FILL, None),
        ("绿色文字", "低毛利，有满足条件的国家", "低毛利核查两列", "总角色为问题或瘦狗，且总日均销量＞1件/天、总毛利率＜5%；当前类别存在国家日均销量＞1件/天且毛利率＞5%。", "查看国家列的具体日销和毛利率；绿色不表示产品整体健康或审核通过。", None, "375623"),
        ("红色文字", "低毛利，无满足条件的国家", "低毛利核查两列", "满足同一总维度核查前提，但当前类别没有国家同时满足日均销量＞1件/天且毛利率＞5%。", "结合具体国家利润复核；没有国家记录按未经营跳过，不提示缺失国家。", None, "9C0006"),
        ("换行文字", "导出标注", "各明细表最后一列", "逐项列出本行实际触发的销量异常、禁补店铺、跟卖及低毛利说明，可同时存在。", "先读文字原因，再看底色或边框；此列始终保留，不受业务列选择影响。", None, None),
        ("空白", "未触发该项提醒", "导出标注/低毛利核查", "仅表示本行未触发对应提醒；明星、潜力及其他未满足低毛利前提的行，低毛利两列留空。", "无底色或标注不等于审核通过，也不等于数据完整。", None, None),
        ("深蓝表头", "栏目标题", "各Sheet的表头", "分表沿用补货数据模板，红字标出重点字段。", "可筛选各明细表表头；分表冻结至 MSKU，全部明细冻结前两列。", PatternFill(fill_type="solid", fgColor="1F4E78"), "FFFFFF"),
        ("文字提示", "库容已超占用/无剩余", "库容预警状态及说明", "直接读取店铺sid对应的当月仓储类型额度：来源剩余＜0为已超占用，剩余＝0为无剩余。四种销售角色均参与，不受低毛利核查前提限制。", "只提示，不清零、不压减、不拦截；商品类型仅为历史参考时单独说明，不隐藏已读取的店铺额度。", None, None),
        ("独立明细", "清货名单，禁止补货", "清货拦截明细（仅有正数需求时出现）", "仅列当前快照、国家类别、店铺及MSKU关键词范围内有正数参考需求的清货对象，不受角色、分层及MOQ筛选影响。参考需求量为拦截前数量，不可执行；其他链接可能承接需求，不代表整组补货净减少量。", "清货商品在补货计划中的数量、箱数及货值直接置零，旧快照导出同样拦截。明细保留拦截前需求量供核对。无正数记录不生成此Sheet。", None, None),
        ("文字提示", "本行补货超库容", "本行库容核查/本行预计超出", "本行体积＝补货件数×单件m³；本行体积＞所选类型有效剩余库容时预警，超出量＝max(0，本行体积－剩余)。相等不判超额。", "实际类型优先取FBA库存明细.仓储类型；缺失时按月仓储费分类估算并注明来源。尺寸优先最新Listing，其次月费表，最后SKU包装尺寸。只预警，不修改数量。", None, None),
        ("文字提示", "本行未超，店铺合计超库容", "店铺同类型合计核查/店铺合计预计超出", "本行未超，但同账号、国家类别、仓储类型的完整补货需求合计体积＞剩余库容。合计覆盖所选日期所有有效补货对象，不受当前分页、角色周期或筛选影响。", "不同国家额度不相加；没有有效代表站点且各站点额度有差异时，按当前类别最小有效剩余值估算，完整站点值保留。", None, None),
        ("文字提示", "本次补货未超库容", "库容预警状态/体积核查说明", "本行和店铺同类型补货需求合计均≤有效剩余库容，且对应需求的类型、尺寸和额度数据完整。默认补货当月开始发货流程。", "这是本次需求全部新增发货的体积预警估算，不是发货许可；平台剩余已扣在库与开放货件，本次不再重复扣除。", None, None),
        ("文字提示", "本行未超，合计数据不足/无法核算", "库容预警状态/体积核查说明", "能计算本行但其他正数补货对象缺类型或体积时，不宣称整组放得下；已知体积已超额度则仍预警。确实缺类型、体积、额度或来源日期不符时，具体说明缺项。", "不再统一要求手动确认商品类型；缺失不写成零。数量为0时显示本行无需补货，新增体积为0。", None, None),
        ("文字提示", "来源有剩余库容", "库容预警状态", "合法确定额度、采集日期符合所选月份的读取规则，来源剩余＞0。没有共享组记录、商品尺寸或类型未确认，都不影响展示已有额度。", "仅描述来源额度有剩余，不表示本次补货放得下；是否可以比较体积，见补货体积核查说明。", None, None),
        ("文字提示", "已读取库容（站点有差异）", "店铺站点库容明细/匹配依据", "同店铺当前类别多个站点额度有差异，且没有可用的Standard共享组代表站点关联。逐站显示额度，不求和，不任意选择一个站点作为共享额度。", "单一剩余量留空；同值站点仅合并显示，不据此认定共享关系。其他店铺或加拿大、墨西哥额度不会混入。", None, None),
        ("文字提示", "商品类型未对应/店铺当月额度未提供", "店铺站点库容明细/补货体积核查说明", "商品类型未对应时仍列出已读取的各类型店铺额度；对应sid、月份或类型确实无记录时才说明额度未提供。", "标准件、大件、服装、鞋靴额度分开，不能混用或把缺失写成零。", None, None),
        ("文字提示", "预计库容不足", "库容预警状态及说明", "默认生成补货当月开始发货流程；整组新增需求体积完整且已核对平台占用时，将同期新增需求与剩余额度比较；需求＞剩余为不足。", "剩余额度已扣在库和开放货件，不能再次扣全部在途；确认发货月份不代表已核对整组需求和占用。", None, None),
        ("文字提示", "同期需求未超额", "库容预警状态及说明", "满足同一比较前提，整组同期新增需求≤剩余额度；恰好相等不判不足。", "仅指本次估算未超额，不表示平台许可或补货审核通过。", None, None),
        ("分表规则", "可执行补货量", "各补货明细表", "前面分表只列可执行量大于零的商品。全部明细（含零补货）收录当前筛选范围内所有商品并保留原始导出值。", "分表与全部明细有重复，请勿跨表累加。分表调整补货数量后，箱数和货值自动更新，全部明细保持导出时的值。", None, None),
        ("判定依据", "路径销售角色", "补货路径右侧", "近期稳定展示近90天及最近三个完整自然月。历史优秀展示近180天和365天。产品分类展示本链接销售角色。", "按补货快照取数。跟卖组按合并口径展示，本链接销售角色只反映当前链接。缺少依据标为待核。", None, None),
        ("文字提示", "库容待核", "库容预警状态及说明", "当前月读取该月最新DWD版本，接受当天或前一天采集；历史月读取该月月末归档。采集日期和平台更新时间分别展示。采集异常、额度“－”或单位未知时说明具体来源问题。", "当前月只保存最新版本，历史月按月底归档，都不能宣称复原所选历史日的实时库容。默认生成补货当月发货；商品类型、尺寸、整组需求与货件去重问题单独列在体积核查说明。", None, None),
    ]
    for index, (sample, label, location, meaning, action, fill, color) in enumerate(entries, start=4):
        sheet.append([sample, label, location, meaning, action])
        sheet.row_dimensions[index].height = 64
        if fill:
            sample_cells = sheet[index] if fill is REPLENISHMENT_NEW_PRODUCT_FILL else (sheet.cell(index, 1),)
            for cell in sample_cells:
                cell.fill = fill
        if color:
            sheet.cell(index, 1).font = Font(name="微软雅黑", size=11, bold=True, color=color)
        if sample.startswith("深蓝粗边框") or sample.startswith("深青绿色粗边框"):
            border_side = (
                REPLENISHMENT_FOLLOWED_INACTIVE_BORDER_SIDE
                if sample.startswith("深青绿色粗边框")
                else REPLENISHMENT_FOLLOW_BORDER_SIDE
            )
            sheet.cell(index, 1).border = Border(left=border_side, right=border_side,
                                               top=border_side, bottom=border_side)
    sheet.append(["国家核查范围：欧洲查德国、法国、意大利、西班牙、荷兰；英国查英国；北美查美国。同快照、同周期、同店铺＋MSKU，不跨国家类别。日销＝周期销量÷固定周期天数，毛利率＝毛利润合计÷销售额合计；日销恰好1或毛利率恰好5%不满足国家条件。"])
    sheet.merge_cells(start_row=sheet.max_row, start_column=1, end_row=sheet.max_row, end_column=5)
    sheet.row_dimensions[sheet.max_row].height = 58
    for row in sheet:
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="center")
    for cell in sheet[3]:
        cell.fill = PatternFill(fill_type="solid", fgColor="1F4E78")
        cell.font = Font(name="微软雅黑", size=11, bold=True, color="FFFFFF")
    for letter, width in zip("ABCDE", (18, 26, 25, 70, 48)):
        sheet.column_dimensions[letter].width = width
    sheet.freeze_panes = "A4"
    sheet.sheet_view.showGridLines = False


FULL_DETAIL_SHEET = "全部明细（含零补货）"
REPLENISHMENT_SHEETS = {
    "新品补货": "8056AF", "老品紧急补货": "DA4949", "老品建议补货": "E6A229",
    "老品计划补货": "3577CD", FULL_DETAIL_SHEET: "8593A5",
}


def _replenishment_sheet_name(row: dict) -> str | None:
    if Decimal(str(row.get("replenish_qty") or 0)) <= 0:
        return None
    # A saved regular path takes precedence over later status and brand-year labels.
    if row.get("regular_route") not in ROUTE_LABELS and (
        row.get("new_product_mark") in ("新品期", "新品·测款扶持")
        or row.get("trial_fixed_replenish_qty") or row.get("trial_stage")
        or row.get("new_old_product") == "新品"
    ):
        return "新品补货"
    levels = {1: "紧急补货", 2: "建议补货", 3: "计划补货"}
    level = row.get("support_replenish_level") or levels.get(row.get("support_replenish_level_sort"))
    return "老品" + level if level in levels.values() else "其他补货"


def _replenishment_sheet_columns(columns: list[dict], title: str) -> list[dict]:
    names = {column["name"] for column in columns}
    # Reduced column selections cannot support the fixed X:AF formula references.
    if title != FULL_DETAIL_SHEET and {"replenish_qty", "max_cg_box_pcs", "max_cg_price",
                                       "max_cg_transport_costs"}.issubset(names):
        result = order_columns(title == "新品补货")
        role_label = next((c["label"] for c in columns if c["name"] == "abcd_category"), "本链接销售角色")
        for column in result:
            if column["name"] == "abcd_category":
                column["comment"] = role_label + "。跟卖组的判定角色见老品分表右侧的路径销售角色。"
        return result
    if "support_replenish_level" in names:
        order = ["seller_sku_adj", "max_sku", "seller_name_new", "country_category",
                 "support_replenish_level", "replenish_qty", "replenish_block_reason",
                 "moq_status", "regular_reason", "replenish_box_qty", "replenish_cost",
                 "regular_route", "route_sales_roles", "abcd_category"]
        priority = {name: i for i, name in enumerate(order)}
        columns = sorted(columns, key=lambda c: priority.get(c["name"], len(order)))
    return [*columns, {"name": "export_annotations", "label": "导出标注"}]


def build_replenishment_xlsx(
    payload: dict, disabled_stores: set[tuple[str, str]] | None = None,
    *, progress: Callable[[str, int, int], None] | None = None,
) -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)
    groups = {name: [] for name in REPLENISHMENT_SHEETS if name != FULL_DETAIL_SHEET}
    for row in payload["rows"]:
        target = _replenishment_sheet_name(row)
        if target:
            groups.setdefault(target, []).append(row)
    groups[FULL_DETAIL_SHEET] = payload["rows"]
    total = len(payload["rows"])
    if progress:
        progress("preparing", 0, total)
    caches = {}
    for index, (name, rows) in enumerate(groups.items(), 1):
        worksheet = workbook.create_sheet(name)
        worksheet.sheet_properties.tabColor = REPLENISHMENT_SHEETS.get(name, "487F88")
        columns = _replenishment_sheet_columns(payload["columns"], name)
        # Count each filtered record once, never its copies in order sheets or appendices.
        on_rows = progress if name == FULL_DETAIL_SHEET else None
        cached = _write_replenishment_sheet(worksheet, columns, rows, disabled_stores, on_rows)
        if cached:
            caches[f"xl/worksheets/sheet{index}.xml"] = cached
    if progress:
        progress("packing", total, total)
    workbook.active = next((i for i, rows in enumerate(groups.values()) if rows), 0)
    add_replenishment_clearance_sheet(workbook, payload.get("clearance_rows", []))
    add_replenishment_export_legend(
        workbook, include_trial=any(c["name"] == "trial_replenishment_action" for c in payload["columns"])
    )
    output = io.BytesIO()
    workbook.save(output)
    return cache_order_results(output.getvalue(), caches)


def _write_replenishment_sheet(worksheet, columns, rows, disabled_stores, progress=None):
    is_order = worksheet.title != FULL_DETAIL_SHEET and "width" in columns[0]
    cached = {}
    order_font = Font(name="等线", size=11)
    order_heading = Alignment(horizontal="center", vertical="center", wrap_text=True)
    review_colors = {"qualified": "375623", "none": "9C0006", "insufficient": "666666"}
    normal_alignment = Alignment(vertical="center", wrap_text=False)
    annotation_alignment = Alignment(vertical="center", wrap_text=True)
    detail_alignment = Alignment(wrap_text=True, vertical="top")
    review_fonts = {status: Font(name="微软雅黑", size=11, bold=True, color=color)
                    for status, color in review_colors.items()}
    follow_borders = {
        column_index: Border(
            left=REPLENISHMENT_FOLLOW_BORDER_SIDE if column_index == 1 else Side(),
            right=REPLENISHMENT_FOLLOW_BORDER_SIDE if column_index == len(columns) else Side(),
            top=REPLENISHMENT_FOLLOW_BORDER_SIDE, bottom=REPLENISHMENT_FOLLOW_BORDER_SIDE,
        ) for column_index in range(1, len(columns) + 1)
    }
    followed_inactive_borders = {
        column_index: Border(
            left=REPLENISHMENT_FOLLOWED_INACTIVE_BORDER_SIDE if column_index == 1 else Side(),
            right=REPLENISHMENT_FOLLOWED_INACTIVE_BORDER_SIDE if column_index == len(columns) else Side(),
            top=REPLENISHMENT_FOLLOWED_INACTIVE_BORDER_SIDE,
            bottom=REPLENISHMENT_FOLLOWED_INACTIVE_BORDER_SIDE,
        ) for column_index in range(1, len(columns) + 1)
    }
    normalized_disabled_stores = {
        (store.strip().casefold(), region.strip())
        for store, region in (disabled_stores or set())
        if store.strip() and region.strip()
    }

    for column_index, column in enumerate(columns, start=1):
        cell = worksheet.cell(row=1, column=column_index, value=column["label"])
        cell.fill = PatternFill(fill_type="solid", fgColor="1F4E78")
        cell.font = Font(name="微软雅黑", size=11, bold=True, color="FFFFFF")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        width = 16
        if column["name"] in {"seller_sku_adj", "max_sku", "max_asin", "seller_name_new"}:
            width = {"seller_name_new": 17, "max_sku": 20, "seller_sku_adj": 20}.get(column["name"], 24)
        elif column["name"] in {"replenish_qty", "replenish_box_qty", "country_category", "support_replenish_level"}:
            width = 13
        elif column["name"] in {"low_margin_review_note", "qualifying_country_metrics", "export_annotations"}:
            width = 55 if column["name"] != "export_annotations" else 42
        elif column["name"] == "route_sales_roles":
            width = 64
        elif column["name"] == "regular_route":
            width = 25
        elif column["name"] in {"regular_reason", "replenish_block_reason"}:
            width = 42
        elif column["name"] in {"new_product_mark", "trial_replenishment_action", "trial_post_support_days"}:
            width = 24
        elif column["name"] in {"capacity_note", "capacity_quota_summary", "capacity_product_note", "capacity_match_basis"}:
            width = 70
        elif column["name"] in {"capacity_group", "capacity_storage_type", "capacity_source_time", "capacity_measurement_source", "capacity_status_label"}:
            width = 32
        elif column["name"].startswith("capacity_"):
            width = 24
        if is_order:
            width = column["width"]
            cell.fill = PatternFill(fill_type="solid", fgColor="5B9BD5")
            cell.font = Font(name="等线", size=11, bold=True,
                             color="FF0000" if column["name"] in RED_HEADERS else "000000")
            cell.alignment = order_heading
        worksheet.column_dimensions[get_column_letter(column_index)].width = width
        show_reason = worksheet.title == FULL_DETAIL_SHEET and column["name"] in {"replenish_block_reason", "moq_status"}
        if column["name"] in REPLENISHMENT_EXPORT_HIDDEN_COLUMNS and not show_reason:
            worksheet.column_dimensions[get_column_letter(column_index)].hidden = True
        comment_text = column.get("comment") or REPLENISHMENT_EXPORT_HEADER_COMMENTS.get(column["name"])
        if comment_text:
            cell.comment = Comment(comment_text, "看板系统")

    for row_index, row in enumerate(rows, start=2):
        formulas = order_formulas(row, row_index, cached) if is_order else {}
        highlight_row = is_replenishment_sales_concentrated(row)
        disabled_store_row = is_disabled_replenishment_store_with_qty(
            row,
            normalized_disabled_stores,
        )
        follow_origin_inactive_row = is_follow_link(row) and row.get("follow_origin_inactive_30d") is True
        follow_replenishment_row = is_follow_replenishment_with_qty(row) and not follow_origin_inactive_row
        new_product_row = row.get("new_product_mark") in ("新品期", "新品·测款扶持")
        annotations = []
        if new_product_row:
            annotations.append(f"{row['new_product_mark']}（状态日期：{row.get('operation_status_date') or '待核'}）")
        trial_mark = {100: "测款首补 100 件", 200: "测款二补 200 件"}.get(row.get("trial_fixed_replenish_qty"))
        if trial_mark and row.get("trial_replenishment_action") in (None, "直接补货"):
            annotations.append(trial_mark)
        elif row.get("new_product_mark") == "新品状态待核":
            annotations.append(row.get("new_product_note") or "新品状态待核")
        trial_action = row.get("trial_replenishment_action")
        if trial_action == "直接补货" and disabled_store_row:
            trial_action = "人工审核"
        if row.get("trial_review_note"):
            annotations.append(row["trial_review_note"])
        if row.get("trial_advice_note"):
            annotations.append(f"采购建议：{row['trial_advice_note']}")
        if row.get("replenish_block_reason") == "清货名单，禁止补货":
            annotations.append("清货名单，补货数量已置零")
        elif row.get("moq_status") == "低于最小起订量" and row.get("calculated_replenish_qty"):
            annotations.append(f"起订前需求 {row['calculated_replenish_qty']} 件，低于最小起订量")
        if highlight_row:
            annotations.append("销量异常，请复核")
        if disabled_store_row:
            annotations.append("禁补店铺仍有补货量")
        follow_marker_fill = None
        if follow_origin_inactive_row:
            annotations.append("跟卖链接（原链接近30天销量、FBA可售及在途均为0）")
            follow_marker_fill = REPLENISHMENT_FOLLOWED_INACTIVE_FILL
        elif follow_replenishment_row:
            annotations.append("跟卖补货（深蓝框）")
            follow_marker_fill = REPLENISHMENT_FOLLOW_FILL
        if row.get("low_margin_review_status") in {"qualified", "none"}:
            country_state = "有国家" if row["low_margin_review_status"] == "qualified" else "无国家"
            annotations.append(f"总维度低毛利；{country_state}日均销量＞1件/天且毛利率＞5%")
        if row.get("capacity_status_label"):
            annotations.append(str(row["capacity_status_label"]) + "（见库容说明）")
        annotation_text = "\n".join(annotations)
        worksheet.row_dimensions[row_index].height = max(24, sum(max(1, (len(item) + 20) // 21) for item in annotations) * 16)
        if row.get("low_margin_review_status"):
            review_texts = [str(row.get(name) or "") for name in ("low_margin_review_note", "qualifying_country_metrics")]
            wrapped_lines = max((sum(max(1, (len(part) + 27) // 28) for part in value.splitlines()) for value in review_texts if value), default=1)
            worksheet.row_dimensions[row_index].height = max(worksheet.row_dimensions[row_index].height, wrapped_lines * 16)
        warning_fill = None
        if highlight_row and disabled_store_row:
            warning_fill = REPLENISHMENT_COMBINED_WARNING_FILL
        elif disabled_store_row:
            warning_fill = REPLENISHMENT_DISABLED_STORE_FILL
        elif highlight_row:
            warning_fill = REPLENISHMENT_SALES_CONCENTRATION_FILL
        row_fill = REPLENISHMENT_NEW_PRODUCT_FILL if new_product_row else warning_fill or follow_marker_fill
        annotation_fill = (warning_fill if new_product_row else None) or follow_marker_fill or row_fill
        for column_index, column in enumerate(columns, start=1):
            value = annotation_text if column["name"] == "export_annotations" else xlsx_cell_value(row.get(column["name"]), column["name"])
            if column["name"] == "trial_replenishment_action":
                value = trial_action
            elif column["name"] == "regular_route":
                if worksheet.title == "新品补货" or (not value and row.get("trial_fixed_replenish_qty")):
                    value = "新品试销" if row.get("trial_fixed_replenish_qty") or row.get("trial_stage") else "新品补货"
                else:
                    value = ROUTE_LABELS.get(value, value) or ("待核" if is_order else "")
            elif column["name"] in formulas:
                value = formulas[column["name"]]
            if column["name"] == "low_margin_review_note" and isinstance(value, str):
                value = value.replace("；", "；\n").replace("站点日均销量", "站点\n日均销量").replace("同时满足：", "同时满足：\n")
            elif column["name"] == "capacity_note" and isinstance(value, str):
                value = value.replace("；", "；\n")
            if value == "" and not row_fill and column["name"] != "export_annotations":
                continue
            cell = worksheet.cell(
                row=row_index,
                column=column_index,
                value=value,
            )
            cell.alignment = annotation_alignment if column["name"] == "export_annotations" else normal_alignment
            if column["name"] in {"route_sales_roles", "regular_reason", "replenish_block_reason"} and value:
                cell.alignment = annotation_alignment
                width = worksheet.column_dimensions[get_column_letter(column_index)].width
                lines = sum(max(1, (len(line) * 2 + int(width) - 1) // int(width)) for line in str(value).splitlines())
                worksheet.row_dimensions[row_index].height = max(worksheet.row_dimensions[row_index].height, lines * 17 + 6)
            if column["name"] in TWO_DECIMAL_EXPORT_COLUMNS and cell.value != "":
                cell.number_format = "0.00"
            if is_order:
                cell.font = order_font
                if column["name"] in ORDER_FORMATS:
                    cell.number_format = ORDER_FORMATS[column["name"]]
                if column["name"] in {"max_local_name", "marketplace_status", "seller_name_concat", "product_tags"} and value:
                    cell.alignment = annotation_alignment
                    lines = 1 + sum(2 if ord(c) > 127 else 1 for c in str(value)) // (column["width"] - 2)
                    worksheet.row_dimensions[row_index].height = max(worksheet.row_dimensions[row_index].height, lines * 17 + 6)
            fill = annotation_fill if column["name"] == "export_annotations" else row_fill
            if column["name"] == "trial_replenishment_action":
                fill = REPLENISHMENT_TRIAL_ACTION_FILLS.get(trial_action, fill)
            if fill:
                cell.fill = fill
            if column["name"] == "new_product_mark" and new_product_row:
                cell.font = REPLENISHMENT_NEW_PRODUCT_FONT
            if column["name"].startswith("capacity_"):
                if column["name"].endswith("_m3"):
                    cell.number_format = "0.00000000" if column["name"] == "capacity_unit_volume_m3" else "0.000000"
                else:
                    cell.alignment = detail_alignment
                    if value:
                        chars = max(1, int(worksheet.column_dimensions[get_column_letter(column_index)].width / 2))
                        lines = sum(max(1, (len(part) + chars - 1) // chars) for part in str(value).splitlines())
                        worksheet.row_dimensions[row_index].height = max(worksheet.row_dimensions[row_index].height, lines * 16 + 8)
            if column["name"] in {"low_margin_review_note", "qualifying_country_metrics"}:
                review_color = review_colors.get(row.get("low_margin_review_status"))
                if review_color:
                    cell.font = review_fonts[row["low_margin_review_status"]]
                cell.alignment = detail_alignment
                worksheet.column_dimensions[get_column_letter(column_index)].width = 55
                if value:
                    lines = sum(max(1, (len(part) + 27) // 28) for part in str(value).splitlines())
                    worksheet.row_dimensions[row_index].height = max(worksheet.row_dimensions[row_index].height, lines * 18 + 8)
            if follow_origin_inactive_row:
                cell.border = followed_inactive_borders[column_index]
            elif follow_replenishment_row:
                cell.border = follow_borders[column_index]
        if progress:
            progress("writing", row_index - 1, len(rows))

    worksheet.row_dimensions[1].height = 42.75 if is_order else 44
    worksheet.freeze_panes = "D2" if is_order else ("C2" if len(columns) > 2 else "A2")
    worksheet.auto_filter.ref = worksheet.dimensions
    return cached


def add_replenishment_clearance_sheet(workbook: Workbook, rows: list[dict]) -> None:
    """Show blocked positive demand separately from executable quantities."""
    positive = [row for row in rows if Decimal(str(row.get("reference_qty") or 0)) > 0]
    if not positive:
        return
    sheet = workbook.create_sheet("清货拦截明细")
    fields = ("country_category", "seller_name_new", "seller_sku_adj", "reference_qty", "block_reason")
    sheet.append(["国家类别", "店铺", "MSKU", "参考需求量（件）", "拦截原因"])
    header_fill = PatternFill(fill_type="solid", fgColor="1F4E78")
    header_font = Font(name="微软雅黑", size=11, bold=True, color="FFFFFF")
    for cell in sheet[1]:
        cell.fill, cell.font = header_fill, header_font
    sheet["D1"].comment = Comment("参考需求量为清货拦截前数量，仅供核对，不可执行。补货计划中的清货商品数量、箱数及货值已置零。参考量沿用原ASIN承接、跟卖及MOQ口径，不代表整组补货净减少量。", "补货规则")
    for row in positive:
        sheet.append([xlsx_cell_value(row.get(field), field) for field in fields])
    for column, width in zip("ABCDE", (14, 20, 24, 22, 55)):
        sheet.column_dimensions[column].width = width
    sheet.freeze_panes = "D2"
    sheet.auto_filter.ref = sheet.dimensions
