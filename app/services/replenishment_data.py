from __future__ import annotations

import json
import math
import os
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pymysql
from .replenishment_capacity import CAPACITY_COLUMNS, ReplenishmentCapacityService
from .query_cache import QueryCache
from .replenishment_trial_export import attach_trial_decisions, attach_trial_export_actions

from etl.replenishment_update import SELECT_CLEARANCE_SYNC_SQL, SELECT_DISABLED_STORE_SYNC_SQL, apply_database_ini_env
from etl.replenishment_roles import (
    ROLE_PERIODS, REVIEW_COLUMNS, country_key, expression_period, low_margin_review,
    normalize_role_period, replenishment_source_sql, role_case,
)


LEVEL_ALL = "\u5168\u90e8"
LEVEL_URGENT = "\u7d27\u6025\u8865\u8d27"
LEVEL_SUGGESTED = "\u5efa\u8bae\u8865\u8d27"
LEVEL_PLANNED = "\u8ba1\u5212\u8865\u8d27"
LEVEL_ADVANCE = "提前补货"
LEVEL_SUFFICIENT = "\u5e93\u5b58\u5145\u8db3"
LEVEL_ZERO_SALES = "\u65e5\u9500\u4e3a0"
LEVEL_HISTORY_RECOVERY = "\u5386\u53f2\u515c\u5e95"
LEVEL_BELOW_MOQ = "\u4f4e\u4e8e\u6700\u5c0f\u8d77\u8ba2\u91cf"
LEVEL_FOLLOWED_BLOCK = "\u88ab\u8ddf\u5356\u70b9\u4e0d\u8865\u8d27"
LEVEL_UNKNOWN = "\u672a\u5206\u5c42"
ASIN_MERGE_CONSOLIDATED_BLOCK = "\u540cASIN\u5df2\u5408\u5e76\u81f3\u4e3b\u94fe\u63a5"
ASIN_MERGE_SUFFICIENT_BLOCK = "\u540cASIN\u5e93\u5b58\u5145\u8db3\u4e0d\u8865\u8d27"
COUNTRY_METRIC_PERIODS = {7, 14, 30, 90}
PRODUCT_CATEGORY_PERIODS = ROLE_PERIODS
MARGIN_PRICE_TARGETS = (35, 30, 25, 20, 15, 10, 5, 0)
PRODUCT_CATEGORY_SALES_COLUMNS = {
    7: "final_sales_7d",
    14: "final_sales_14d",
    30: "final_sales_30d",
    90: "sales_90d",
    180: "sales_180d",
}
FLOW_NEW = "\u65b0\u589e"
FLOW_IN = "\u6d41\u5165"
FLOW_OUT = "\u6d41\u51fa"
FLOW_EXIT = "\u9000\u51fa"
FLOW_STAY = "\u4fdd\u6301"
FLOW_ALL = "all"
FLOW_ENTRY_LABEL = "\u65e0\u8bb0\u5f55"
REPLENISHMENT_ACTIVE_LEVELS = {LEVEL_URGENT, LEVEL_SUGGESTED, LEVEL_PLANNED, LEVEL_ADVANCE}
REPLENISHMENT_PASSIVE_LEVELS = {LEVEL_SUFFICIENT, LEVEL_ZERO_SALES, '可售紧张，暂不新增补货'}
REGULAR_LEVELS = ("数据缺失", "非承接链接", "禁补店铺", "无可承接补货店铺", "销售角色未达标", "合格月不足")
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 500


def _page_size(value: int) -> int:
    """Zero requests all matching SKUs, including when the filter has no matches."""
    return 0 if value == 0 else max(10, min(MAX_PAGE_SIZE, int(value or DEFAULT_PAGE_SIZE)))


def _sku_order(column: str, direction: str, *, regular_level_sort: str | None) -> str:
    # Partition before LIMIT. Complete the snapshot identity for stable page boundaries.
    tail = f"case when ({regular_level_sort}) = 10 then 1 else 0 end, " if regular_level_sort else ""
    return f"{tail}{column} {direction}, replenish_qty desc, seller_sku_adj, country_category, seller_name_new"


REPLENISHMENT_PASSIVE_LEVELS.update(REGULAR_LEVELS)
REGULAR_COLUMNS = {"regular_route", "regular_reason", "regular_rule_version"}
DECISION_COLUMNS = (
    "base_replenish_need_qty", "lead_adjusted_replenish_need_qty", "lead_time_lost_sales_qty",
    "group_fulfillable_quantity", "trial_fixed_replenish_qty", "trial_post_support_days",
)
REGULAR_PATHS = {
    "路径 C · 近期稳定": "regular_route = 'C'",
    "路径 B · 历史优秀": "regular_route = 'B'",
}
REGULAR_SUGGESTION_PATHS = {"路径 C · 有建议": "C", "路径 B · 有建议": "B"}
REGULAR_FILTERS = {
    **{label: f"regular_route = '{path}'" for label, path in REGULAR_SUGGESTION_PATHS.items()},
    "在售建议": "sales_status = '在售中'",
    "承接停售": "sales_status = '停售中'",
    "缺销售状态": "coalesce(sales_status, '') not in ('在售中','停售中')",
}
REGULAR_FILTER_LABELS = {
    "在售建议": "常规在售",
    "承接停售": "常规停售 · 理论量",
    "缺销售状态": "常规缺销售状态",
}
TRIAL_SUGGESTION = "302 · 有建议"
TRIAL_PATH = ("regular_rule_version is null and (trial_fixed_replenish_qty > 0 "
              "or instr(replenish_block_reason, '新品') = 1)")
PATH_FILTERS = {"B": "regular_route = 'B'", "C": "regular_route = 'C'", "302": TRIAL_PATH}
REGULAR_POSITIVE = "regular_rule_version is not null and executable_replenish_qty > 0"
REGULAR_COST_MISSING = "(max_cg_price is null or max_cg_transport_costs is null or executable_replenish_cost is null)"
REGULAR_COST = f"case when executable_replenish_qty > 0 and {REGULAR_COST_MISSING} then null else executable_replenish_cost end"
CLEARANCE_BLOCK_REASON = "清货名单，禁止补货"
CLEARANCE_ZERO_COLUMNS = (
    "replenish_qty", "replenish_box_qty", "replenish_cost",
    "calculated_replenish_qty", "calculated_replenish_box_qty", "calculated_replenish_cost",
    "executable_replenish_qty", "executable_replenish_box_qty", "executable_replenish_cost",
    "replenish_need_qty", "base_replenish_need_qty", "lead_adjusted_replenish_need_qty",
    "history_recovery_need_qty", "moq_shortfall_qty",
)
FLOW_LEVEL_ORDER = {
    LEVEL_URGENT: 1,
    LEVEL_SUGGESTED: 2,
    LEVEL_PLANNED: 3,
    LEVEL_SUFFICIENT: 4,
    LEVEL_ZERO_SALES: 5,
    LEVEL_HISTORY_RECOVERY: 6,
    LEVEL_BELOW_MOQ: 7,
    LEVEL_UNKNOWN: 8,
    LEVEL_ADVANCE: 9,
    **{name: rank for rank, name in enumerate(REGULAR_LEVELS, 10)},
    FLOW_ENTRY_LABEL: 99,
}
PRODUCT_CATEGORY_SQL_COLUMNS = {
    f"role_{metric}_{period}d"
    for metric in ("daily_sales", "margin_rate") for period in ROLE_PERIODS
}

REPLENISHMENT_COLUMN_LABELS = {
    "cur_date": "补货日期",
    "new_old_product": "新老品",
    "seller_sku_adj": "MSKU",
    "max_fnsku": "FNSKU",
    "max_asin": "ASIN",
    "max_sku": "SKU",
    "marketplace_status": "平台状态",
    "seller_name_concat": "店铺汇总",
    "onsale_sites": "在售站点",
    "unsale_sites": "停售站点",
    "sales_status": "销售状态",
    "marketplace_concat": "市场汇总",
    "seller_name_copy": "店铺名称原值",
    "seller_name_ue": "店铺名称UE",
    "seller_name_new": "店铺",
    "country_category": "站点",
    "max_local_name": "本地品名",
    "max_brand_name": "品牌",
    "principal": "负责人",
    "sales_team_1": "销售团队",
    "max_receiving_time": "最近接收时间",
    "receiving_cnt": "接收次数",
    "max_cg_box_pcs": "采购箱规",
    "max_cg_price": "采购价",
    "max_cg_transport_costs": "采购运输成本",
    "stockout_status": "缺货状态",
    "pre_daily_avg_sales": "预处理日销",
    "pre_normal_replenish_need_qty": "预处理正常补货需求量",
    "pre_replenish_trigger_qty": "预处理补货触发量",
    "hist_90d_instock_days": "历史90天有货天数",
    "hist_90d_instock_sales": "历史90天有货销量",
    "hist_90d_instock_daily_sales": "历史90天有货日销",
    "history_recovery_need_qty": "历史恢复需求量",
    "history_recovery_flag": "历史恢复标记",
    "support_inventory_qty": "支撑库存数量",
    "inventory_support_days": "库存支撑天数",
    "support_replenish_level": "补货层级",
    "support_replenish_level_sort": "补货层级排序",
    "abcd_category": "产品分类",
    "gp_margin_range": "毛利率区间",
    "predict_abcd_category": "预测ABCD分类",
    "pre_1m_predict_abcd_category": "前1月预测ABCD分类",
    "pre_1q_predict_abcd_category": "前1季预测ABCD分类",
    "fba_local_quantity": "FBA本地库存",
    "total": "总库存",
    "available_total": "可用库存",
    "afn_fulfillable_quantity": "FBA可售库存",
    "oversea_valid_quantity": "海外仓可用库存",
    "oversea_shipping_quantity": "海外仓在途库存",
    "stock_up_num": "在途数量",
    "afn_unsellable_quantity": "FBA不可售库存",
    "sc_quantity_local_valid": "本地可用库存",
    "sc_quantity_purchase_shipping": "采购在途数量",
    "sc_quantity_purchase_plan": "采购计划数量",
    "sc_quantity_local_qc": "本地质检数量",
    "local_quantity": "本地库存",
    "r_180d_salable_days": "180天可售天数",
    "r_90d_salable_days": "90天可售天数",
    "r_30d_salable_days": "30天可售天数",
    "r_14d_salable_days": "14天可售天数",
    "r_7d_salable_days": "7天可售天数",
    "r_3d_salable_days": "3天可售天数",
    "sales_180d": "180天销量",
    "sales_90d": "90天销量",
    "final_sales_30d": "30天销量",
    "final_sales_14d": "14天销量",
    "final_sales_7d": "7天销量",
    "final_sales_3d": "3天销量",
    "amount_180d": "180天销售额",
    "amount_90d": "90天销售额",
    "amount_30d": "30天销售额",
    "amount_14d": "14天销售额",
    "amount_7d": "7天销售额",
    "amount_3d": "3天销售额",
    "pprofit_180d": "180天利润",
    "pprofit_90d": "90天利润",
    "pprofit_30d": "30天利润",
    "pprofit_14d": "14天利润",
    "pprofit_7d": "7天利润",
    "pprofit_3d": "3天利润",
    "pprofit_ratio_180d": "180天利润率",
    "pprofit_ratio_90d": "90天利润率",
    "pprofit_ratio_30d": "30天利润率",
    "pprofit_ratio_14d": "14天利润率",
    "pprofit_ratio_7d": "7天利润率",
    "pprofit_ratio_3d": "3天利润率",
    "gamount_30d": "30天GMV",
    "gamount_14d": "14天GMV",
    "gamount_7d": "7天GMV",
    "gamount_3d": "3天GMV",
    "gprofit_30d": "30天毛利",
    "gprofit_14d": "14天毛利",
    "gprofit_7d": "7天毛利",
    "gprofit_3d": "3天毛利",
    "gprofit_ratio_30d": "30天毛利率",
    "gprofit_ratio_14d": "14天毛利率",
    "gprofit_ratio_7d": "7天毛利率",
    "gprofit_ratio_3d": "3天毛利率",
    "new_old_prod_jg": "新老品判断",
    "daily_avg_sales": "日销",
    "replenish_comp_months": "补货覆盖月数",
    "salable_days": "可售天数",
    "60d_stocko_qty": "60天断货数量",
    "90d_stocko_qty": "90天断货数量",
    "180d_stocko_qty": "180天断货数量",
    "replenish_dur_calc_stocko_qty": "补货周期断货计算量",
    "replenish_need_qty": "补货需求量",
    "replenish_trigger_qty": "补货触发量",
    "sales_change_rate_adj": "销量变化率调整",
    "sales_adj_factor": "销量调整系数",
    "final_profit_rate": "订单原始毛利率",
    "replenish_qty": "补货数量",
    "replenish_box_qty": "补货箱数",
    "replenish_cost": "补货货值",
    "amz_instock_sales_ratio": "亚马逊有货销售占比",
    "instock_intrans_pur_sales_ratio": "有货在途采购销售占比",
    "fllow_flag": "是否跟卖",
    "followed_flag": "是否被跟卖",
    "followed_by_count": "被跟卖方数量",
    "followed_by_links": "被跟卖方",
    "replenish_block_reason": "不补货原因",
    "asin_merge_flag": "是否ASIN合并",
    "asin_merge_target": "ASIN合并目标",
    "asin_merge_reason": "ASIN合并原因",
    "created_at": "创建时间",
    "updated_at": "更新时间",
}

REPLENISHMENT_COLUMN_LABELS.update({
    "supplier_moq": "\u6700\u5c0f\u8d77\u8ba2\u91cf",
    "moq_status": "MOQ\u72b6\u6001",
    "calculated_replenish_qty": "\u8ba1\u7b97\u8865\u8d27\u91cf",
    "calculated_replenish_box_qty": "\u8ba1\u7b97\u8865\u8d27\u7bb1\u6570",
    "calculated_replenish_cost": "\u8ba1\u7b97\u8865\u8d27\u8d27\u503c",
    "executable_replenish_qty": "\u53ef\u6267\u884c\u8865\u8d27\u91cf",
    "executable_replenish_box_qty": "\u53ef\u6267\u884c\u8865\u8d27\u7bb1\u6570",
    "executable_replenish_cost": "\u53ef\u6267\u884c\u8865\u8d27\u8d27\u503c",
    "moq_shortfall_qty": "\u8d77\u8ba2\u5dee\u989d",
    "purchase_lead_days_raw": "\u91c7\u8d2d\u4ea4\u671f\u539f\u59cb\u5929\u6570",
    "effective_purchase_lead_days": "\u6709\u6548\u91c7\u8d2d\u4ea4\u671f\u5929\u6570",
    "purchase_lead_status": "\u91c7\u8d2d\u4ea4\u671f\u72b6\u6001",
    "arrival_inventory_support_days": "\u5230\u8d27\u65f6\u5e93\u5b58\u53ef\u652f\u6491\u5929\u6570",
    "arrival_inventory_qty": "\u5230\u8d27\u65f6\u9884\u8ba1\u5e93\u5b58",
    "lead_time_demand_qty": "\u91c7\u8d2d\u4ea4\u671f\u9700\u6c42\u91cf",
    "base_replenish_need_qty": "\u539f\u8865\u8d27\u9700\u6c42\u91cf",
    "lead_adjusted_replenish_need_qty": "\u4ea4\u671f\u8c03\u6574\u540e\u8865\u8d27\u9700\u6c42\u91cf",
    "lead_time_stockout_flag": "\u4ea4\u671f\u5185\u65ad\u8d27\u6807\u8bb0",
    "lead_time_stockout_days": "\u4ea4\u671f\u5185\u9884\u8ba1\u65ad\u8d27\u5929\u6570",
    "lead_time_lost_sales_qty": "\u4ea4\u671f\u5185\u9884\u8ba1\u635f\u5931\u9500\u91cf",
})

REPLENISHMENT_EXPORT_LABEL_OVERRIDES = {
    "final_profit_rate": "订单原始毛利率",
    "daily_avg_sales": "补货日销",
    "abcd_category": "本链接销售角色",
    "regular_route": "常规补货路径",
    "regular_reason": "常规补货判定说明",
    "regular_rule_version": "常规补货规则版本",
}

REPLENISHMENT_EXPORT_HIDDEN_HIGHLIGHT_COLUMNS = (
    "sales_spike_status",
    "sales_spike_flag",
    "sales_spike_date",
    "sales_spike_qty",
    "sales_spike_baseline",
    "sales_spike_score",
    "sales_spike_reason",
)

REPLENISHMENT_EXPORT_EXCLUDED_COLUMNS = {
    "regular_detail",
    "stockout_status",
    "gamount_30d",
    "gamount_14d",
    "gamount_7d",
    "gamount_3d",
    "gprofit_30d",
    "gprofit_14d",
    "gprofit_7d",
    "gprofit_3d",
    "gprofit_ratio_30d",
    "gprofit_ratio_14d",
    "gprofit_ratio_7d",
    "gprofit_ratio_3d",
    "pre_1m_predict_abcd_category",
    "pre_1q_predict_abcd_category",
    "calculated_replenish_qty",
    "calculated_replenish_box_qty",
    "calculated_replenish_cost",
    "executable_replenish_qty",
    "executable_replenish_box_qty",
    "executable_replenish_cost",
    "replenish_dur_calc_stocko_qty",
    "replenish_need_qty",
    "replenish_trigger_qty",
    "base_replenish_need_qty",
    "lead_adjusted_replenish_need_qty",
    "lead_time_lost_sales_qty",
    *REPLENISHMENT_EXPORT_HIDDEN_HIGHLIGHT_COLUMNS,
}


def to_float(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, Decimal):
        return float(value)
    return float(value)


def _daily_value(value: Any) -> float | None:
    return round(to_float(value), 4) if value is not None else None


def _regular_detail(raw: Any) -> dict[str, Any] | None:
    """Expose only the decision inputs used by the drawer, never the raw trace."""
    try:
        data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None

    def fields(record, names):
        values = {}
        for key in names:
            value = record.get(key)
            if key in {"biz_date", "month", "source", "reason", "rule", "entry_reason", "main_site"}:
                if isinstance(value, str):
                    values[key] = value
            elif key in {"merged", "passed", "continuous", "declining", "take_min", "down"}:
                if isinstance(value, bool):
                    values[key] = value
            elif type(value) is int or (isinstance(value, float) and math.isfinite(value)):
                values[key] = value
        return values

    def entries(key):
        value = data.get(key)
        return value if isinstance(value, list) else []

    def month_key(value):
        return isinstance(value, str) and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value)

    detail = fields(data, (
        "biz_date", "member_count", "merged", "entry_reason", "main_site", "qualified_months",
        "history_daily", "rule", "take_min", "down", "smooth_live_days", "smooth_missing_days",
        "smooth_qty", "smooth_daily", "smooth_observed_days", "continuous", "declining", "decision_stock_qty",
    ))
    role_fields = ("passed", "observed_days", "qty", "natural_daily", "margin")
    periods = data.get("periods")
    if isinstance(periods, dict):
        detail["periods"] = {
            span: fields(periods[span], (*role_fields, "source", "tag"))
            for span in ("90", "180", "365") if isinstance(periods.get(span), dict)
        }
    detail["partial_months"] = [m for m in entries("partial_months") if month_key(m)]
    month_fields = (*role_fields, "month", "days")
    candidate_fields = (*month_fields, "live_days", "stock_observed_days", "rank_days", "rank_median",
                        "trim_each", "retained_days", "retained_qty", "daily", "reason")
    for key, names in (("recent_months", month_fields), ("months", candidate_fields)):
        detail[key] = [fields(m, names) for m in entries(key) if isinstance(m, dict) and month_key(m.get("month"))]
    selected = {month for month in entries("selected_months") if month_key(month)}
    detail["selected_months"] = [
        fields(m, ("month", "daily")) for m in detail["months"] if m["month"] in selected
    ]
    detail["smooth_window"] = [
        span for span in entries("smooth_window")
        if isinstance(span, list) and len(span) == 2 and all(isinstance(d, str) for d in span)
    ]
    return detail


def _snapshot_sales_role(metrics: dict) -> str:
    """Use the stored label first, otherwise apply the same unrounded gates as role_case."""
    tag = metrics.get("tag")
    labels = {101: "明星产品", 102: "潜力产品", 103: "瘦狗产品", 104: "问题产品"}
    if tag in labels:
        return labels[tag]
    daily, margin = metrics.get("natural_daily"), metrics.get("margin")
    if daily == 0:
        return "问题产品"
    if daily is None or daily < 0 or margin is None:
        return "待核"
    if daily >= 1:
        if margin >= (0.20 if daily > 5 else 0.25):
            return "明星产品"
        return "潜力产品" if margin >= 0.15 else "瘦狗产品"
    return "瘦狗产品" if margin >= 0.15 else "问题产品"


def _route_sales_roles(route: str, detail: dict | None) -> str:
    if route not in ("B", "C"):
        return ""
    if not detail:
        return "缺少路径快照，待核"
    scope = {True: "跟卖组", False: "本链接"}.get(detail.get("merged"), "补货判定")
    periods = detail.get("periods", {})

    def period(days):
        return f"近{days}天 {_snapshot_sales_role(periods.get(str(days), {}))}"

    if route == "B":
        return f"{scope} · {period(180)}\n{period(365)}"
    months = [f"{m['month']} {_snapshot_sales_role(m)}" for m in detail.get("recent_months", [])]
    if len(months) != 3:
        months.append("月度记录不全，待核")
    return f"{scope} · {period(90)}\n" + "  /  ".join(months)


def _decision_stock(row, detail):
    """Use the ETL inventory, not the sum of visible (possibly filtered) links."""
    if detail and detail.get("decision_stock_qty") is not None:
        return detail["decision_stock_qty"], "snapshot"
    if row.get("asin_merge_flag") != 1:
        stock = row.get("support_inventory_qty")
        return (float(stock), "link") if stock is not None else (None, None)
    # Earlier group snapshots save only the balance after the lead time,
    # the demand during that time and unmet demand, all to four decimals.
    arrival, demand, lost = (row.get(key) for key in
                             ("arrival_inventory_qty", "lead_time_demand_qty", "lead_time_lost_sales_qty"))
    if None in (arrival, demand, lost) or min(arrival, demand, lost) < 0 or (arrival and lost) or lost > demand:
        return None, None
    return round(float(arrival + demand - lost), 4), "arrival_balance"


def to_int(value: Any) -> int:
    return int(round(to_float(value)))


def format_follow_status(value: Any) -> str:
    return "是" if value is not None and to_int(value) == 0 else "否"


def format_yes_no_status(value: Any) -> str:
    return "是" if to_int(value) == 1 else "否"


def format_moq_status(value: Any) -> str:
    status = str(value or "").strip()
    return {
        "met": "已达起订量",
        "below_minimum": "低于最小起订量",
        "unconfigured": "MOQ未配置",
        "not_applicable": "补货数量为0",
    }.get(status, status)


def format_day(value: date | None) -> str | None:
    return value.isoformat() if value else None


def parse_day(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


class ReplenishmentDataService:
    def __init__(self) -> None:
        apply_database_ini_env()
        self.host = os.getenv("DASHBOARD_DB_HOST", os.getenv("MYSQL_HOST", "127.0.0.1"))
        self.port = int(os.getenv("DASHBOARD_DB_PORT", os.getenv("MYSQL_PORT", "3306")))
        self.user = os.getenv("DASHBOARD_DB_USER", os.getenv("MYSQL_USER", ""))
        self.password = os.getenv("DASHBOARD_DB_PASSWORD", os.getenv("MYSQL_PASSWORD", ""))
        self.database = os.getenv("DASHBOARD_DB_NAME", os.getenv("MYSQL_DATABASE", "etl_datasync_test"))
        self.charset = os.getenv("DASHBOARD_DB_CHARSET", "utf8mb4")
        self.source_host = os.getenv("DASHBOARD_SOURCE_DB_HOST", self.host)
        self.source_port = int(os.getenv("DASHBOARD_SOURCE_DB_PORT", str(self.port)))
        self.source_user = os.getenv("DASHBOARD_SOURCE_DB_USER", self.user)
        self.source_password = os.getenv("DASHBOARD_SOURCE_DB_PASSWORD", self.password)
        self.source_charset = os.getenv("DASHBOARD_SOURCE_DB_CHARSET", self.charset)
        self._query_cache = QueryCache(ttl=60, max_entries=128)
        self._capacity_service = ReplenishmentCapacityService(self._connect_capacity_source)

    def _cached(self, key, loader):
        cache = getattr(self, "_query_cache", None)
        return cache.get(key, loader) if cache is not None else loader()

    @staticmethod
    def _regular_snapshot_columns(conn, selected_date):
        # Older databases may not have the columns yet. Check before selecting them.
        names = sorted(REGULAR_COLUMNS | {"regular_detail"} | set(DECISION_COLUMNS))
        allowed = ", ".join(f"'{name}'" for name in names)
        with conn.cursor() as cursor:
            cursor.execute(f"""
                select column_name as column_name from information_schema.columns
                where table_schema = database() and table_name = 'dashboard_pur_plan_replenish_data'
                  and column_name in ({allowed})
            """)
            columns = frozenset(row["column_name"] for row in cursor.fetchall())
            if not REGULAR_COLUMNS.issubset(columns):
                return columns.intersection(DECISION_COLUMNS)
            cursor.execute("""select 1 from dashboard_pur_plan_replenish_data
                where cur_date = %s and regular_rule_version is not null limit 1""", (selected_date,))
            return columns if cursor.fetchone() else columns.intersection(DECISION_COLUMNS)

    def _data_revision(self, conn, selected_date):
        """Check both dates and country metrics before reusing local query results."""
        previous = self._previous_date(conn, selected_date)
        with conn.cursor() as cursor:
            cursor.execute("""select count(*) as n, max(updated_at) as updated
                from dashboard_pur_plan_replenish_data where cur_date in (%s, %s)""",
                (selected_date, previous))
            base = cursor.fetchone()
            cursor.execute("""select count(*) as n, max(updated_at) as updated
                from dashboard_replenishment_country_metrics where snapshot_date in (%s, %s)""",
                (selected_date, previous))
            metrics = cursor.fetchone()
        return (selected_date, previous, base["n"], base["updated"], metrics["n"], metrics["updated"])

    def connect(self):
        return pymysql.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            database=self.database,
            charset=self.charset,
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=True,
        )

    def _connect_capacity_source(self):
        # Optional capacity reads have finite socket deadlines as well as a
        # request-level budget, so timed-out workers eventually release resources.
        return self.connect_source(
            connect_timeout=3, read_timeout=6, write_timeout=5,
            init_command="SET SESSION MAX_EXECUTION_TIME=5000",
        )

    def connect_source(self, **timeouts):
        return pymysql.connect(
            host=self.source_host,
            port=self.source_port,
            user=self.source_user,
            password=self.source_password,
            charset=self.source_charset,
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=True,
            **timeouts,
        )

    def get_non_replenishment_stores(self) -> set[tuple[str, str]]:
        with self.connect_source() as conn, conn.cursor() as cursor:
            cursor.execute(SELECT_DISABLED_STORE_SYNC_SQL)
            return {
                (row["seller_name_new"].strip().casefold(), row["country_category"].strip())
                for row in cursor.fetchall()
                if (row.get("seller_name_new") or "").strip() and (row.get("country_category") or "").strip()
            }

    def get_payload(
        self,
        snapshot_date: str = "",
        level: str = "all",
        category: str = "all",
        site: str = "all",
        store: str = "all",
        keyword: str = "",
        moq_status: str = "all",
        category_period_days: int | str | None = 30,
        sort_field: str = "",
        sort_dir: str = "",
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
        decision_path: str = "all",
    ) -> dict[str, Any]:
        page_size = _page_size(page_size)
        page = max(1, int(page or 1)) if page_size else 1
        safe_category_period_days = self._normalize_product_category_period_days(category_period_days)
        period_metrics = self._product_category_metric_sql(safe_category_period_days)
        with self.connect() as conn:
            selected_date = parse_day(snapshot_date) or self._latest_date(conn)
            if not selected_date:
                return self._empty_payload(page, page_size)
            revision = self._data_revision(conn, selected_date) if hasattr(self, "_query_cache") else ()
            regular_columns = self._cached(("regular", revision, selected_date),
                                           lambda: self._regular_snapshot_columns(conn, selected_date))
            regular = REGULAR_COLUMNS.issubset(regular_columns)
            filters, params = self._build_where(
                selected_date,
                level,
                category,
                site,
                store,
                keyword,
                category_expr=period_metrics["category_expr"],
                moq_status=moq_status,
                regular_fields=regular,
                decision_path=decision_path,
                has_trial="trial_fixed_replenish_qty" in regular_columns,
            )
            if "regular_detail" in regular_columns:
                params["regular_detail_available"] = True
            params["decision_columns"] = tuple(name for name in DECISION_COLUMNS if name in regular_columns)
            scope = (revision, selected_date, filters, tuple(sorted(params.items())), safe_category_period_days)
            summary = self._cached(("summary", scope), lambda: self._summary(conn, filters, params))
            level_summary = self._cached(("levels", scope), lambda: self._level_summary(conn, filters, params, period_metrics["category_expr"]))
            flow_key = ("flow", revision, selected_date, category, site, store, keyword, safe_category_period_days)
            flow_summary = self._cached(flow_key, lambda: self._level_flow_summary(
                conn,
                selected_date,
                category,
                site,
                store,
                keyword,
                period_metrics["category_expr"],
                regular_fields=regular,
            ))
            self._attach_level_flow_summary(level_summary, flow_summary)

            def load_items():
                return self._items(conn, filters, params, sort_field, sort_dir, page, page_size, period_metrics)

            # Do not retain a full snapshot in the page cache for every combination of filters.
            items, total = self._cached(("items", scope, sort_field, sort_dir, page, page_size),
                                        load_items) if page_size else load_items()
            capacity_demand = self._cached(("demand", revision, selected_date),
                lambda: self._capacity_demand_items(conn, selected_date)) if items else []
            meta = self._cached(("meta", revision), lambda: self._meta(conn))
            if regular:
                extra = [{"key": key, "label": REGULAR_FILTER_LABELS.get(key, key), "regular_only": True}
                         for key in (*REGULAR_LEVELS, *REGULAR_PATHS, *REGULAR_FILTERS)]
                if params.get("has_trial"):
                    extra.append({"key": TRIAL_SUGGESTION, "label": "302 新品试销 · 有建议", "regular_only": True})
                meta = {**meta, "levels": [*meta["levels"], *extra]}

        if regular:
            self._attach_trial_decisions(items, selected_date)
        self._attach_product_tags(items, "sku")
        capacity_service = getattr(self, "_capacity_service", None) or ReplenishmentCapacityService(self._connect_capacity_source)
        capacity_service.enrich(items, selected_date, demand_rows=capacity_demand)
        total_pages = max(1, math.ceil(total / page_size)) if page_size else 1
        safe_page = min(max(1, int(page or 1)), total_pages)
        return {
            "snapshot_date": format_day(selected_date),
            "meta": meta,
            "summary": summary,
            "level_summary": level_summary,
            "items": items,
            "total": total,
            "page": safe_page,
            "page_size": page_size,
            "total_pages": total_pages,
            "selected_level": level,
            "category_period_days": safe_category_period_days,
            "flow_dates": flow_summary.get("dates", {}),
        }

    def _attach_trial_decisions(self, items, selected_date):
        attach_trial_decisions(items, selected_date, self.connect_source, self._cached)

    def get_level_flow(
        self,
        snapshot_date: str = "",
        level: str = "all",
        flow_type: str = "all",
        category: str = "all",
        site: str = "all",
        store: str = "all",
        keyword: str = "",
        category_period_days: int | str | None = 30,
    ) -> dict[str, Any]:
        safe_category_period_days = self._normalize_product_category_period_days(category_period_days)
        period_metrics = self._product_category_metric_sql(safe_category_period_days)
        with self.connect() as conn:
            selected_date = parse_day(snapshot_date) or self._latest_date(conn)
            if not selected_date:
                return self._empty_level_flow(None, None)
            prev_date = self._previous_date(conn, selected_date)
            if not prev_date:
                return self._empty_level_flow(None, selected_date)
            rows = self._level_flow_rows(
                conn,
                selected_date,
                prev_date,
                category,
                site,
                store,
                keyword,
                period_metrics["category_expr"],
                level,
                flow_type,
                regular_fields=REGULAR_COLUMNS.issubset(self._regular_snapshot_columns(conn, selected_date)),
            )
        return self._build_level_flow_payload(
            rows,
            format_day(prev_date),
            format_day(selected_date),
            level,
            flow_type,
            category,
        )

    def get_export_items(
        self,
        snapshot_date: str = "",
        level: str = "all",
        category: str = "all",
        category_period_days: int | str | None = 30,
        site: str = "all",
        store: str = "all",
        keyword: str = "",
        moq_status: str = "all",
        sort_field: str = "",
        sort_dir: str = "",
    ) -> list[dict[str, Any]]:
        return self.get_export_payload(
            snapshot_date=snapshot_date,
            level=level,
            category=category,
            category_period_days=category_period_days,
            site=site,
            store=store,
            keyword=keyword,
            moq_status=moq_status,
            sort_field=sort_field,
            sort_dir=sort_dir,
        )["rows"]

    def get_export_payload(
        self,
        snapshot_date: str = "",
        level: str = "all",
        category: str = "all",
        category_period_days: int | str | None = 30,
        site: str = "all",
        store: str = "all",
        keyword: str = "",
        moq_status: str = "all",
        sort_field: str = "",
        sort_dir: str = "",
        decision_path: str = "all",
    ) -> dict[str, Any]:
        with self.connect() as conn:
            selected_date = parse_day(snapshot_date) or self._latest_date(conn)
            if not selected_date:
                return {"columns": [], "rows": [], "snapshot_date": None}
            safe_category_period_days = self._normalize_product_category_period_days(category_period_days)
            period_metrics = self._product_category_metric_sql(safe_category_period_days)
            columns = [
                {**col, "label": f"本链接销售角色（近{safe_category_period_days}天）"}
                if col["name"] == "abcd_category" else col
                for col in self._export_columns(conn)
            ]
            column_names = {col["name"] for col in columns}
            filters, params = self._build_where(
                selected_date,
                level,
                category,
                site,
                store,
                keyword,
                category_expr=period_metrics["category_expr"],
                moq_status=moq_status,
                regular_fields=REGULAR_COLUMNS.issubset(column_names),
                decision_path=decision_path,
                has_trial="trial_fixed_replenish_qty" in column_names,
            )
            selected_columns = list(
                dict.fromkeys(
                    [col["name"] for col in columns]
                    + list(REPLENISHMENT_EXPORT_HIDDEN_HIGHLIGHT_COLUMNS)
                    + ["role_daily_sales", "role_margin_rate", "cur_date", "country_category", "seller_name_new", "seller_sku_adj", "abcd_category"]
                    + ["executable_replenish_qty", "calculated_replenish_qty"]
                )
            )
            if REGULAR_COLUMNS.issubset(column_names) and "regular_detail" in self._regular_snapshot_columns(conn, selected_date):
                selected_columns.append("regular_detail")
            rows = self._export_items(
                conn,
                filters,
                params,
                sort_field,
                sort_dir,
                selected_columns,
                period_metrics=period_metrics,
            )
            for row in rows:
                # The detail query can show pre-MOQ demand. Keep it as evidence, never as an order.
                if row.get("moq_status") == format_moq_status("below_minimum"):
                    row.update(replenish_qty=0, replenish_box_qty=0, replenish_cost=0)
                trace = row.pop("regular_detail", None)
                if row.get("regular_route") in ("B", "C"):
                    row["route_sales_roles"] = _route_sales_roles(row["regular_route"], _regular_detail(trace))
            self._attach_follow_origin_inactivity(conn, rows, selected_date)
            self._attach_low_margin_reviews(conn, rows, safe_category_period_days)
            columns.extend(dict(column) for column in REVIEW_COLUMNS)
            self._attach_product_tags(rows, "max_sku")
            clearance_rows = self._clearance_export_items(conn, selected_date, site, store, keyword)
            all_clearance = clearance_rows
            if rows and (site not in ("", "all") or store not in ("", "all") or keyword.strip()):
                all_clearance = self._clearance_export_items(conn, selected_date, "all", "all", "")
            self._zero_clearance_quantities(rows, all_clearance)
            capacity_demand = self._capacity_demand_items(conn, selected_date) if rows else []
            self._zero_clearance_quantities(capacity_demand, all_clearance)
            ReplenishmentCapacityService(self._connect_capacity_source).enrich(rows, selected_date,
                demand_rows=capacity_demand)
            tag_index = next(
                (index + 1 for index, column in enumerate(columns) if column["name"] == "global_tags"),
                len(columns),
            )
            columns.insert(tag_index, {"name": "product_tags", "label": "产品标签"})
            self._attach_new_product_export_marks(rows, selected_date)
            attach_trial_export_actions(rows, selected_date, self.connect_source)
            columns.insert(tag_index + 1, {"name": "new_product_mark", "label": "新品标记"})
            columns.insert(tag_index + 2, {"name": "operation_status", "label": "运营状态"})
            columns.insert(tag_index + 3, {"name": "trial_stage", "label": "新品阶段"})
            columns.insert(tag_index + 4, {"name": "trial_purchase_advice", "label": "上游建议采购量"})
            columns.insert(tag_index + 5, {"name": "trial_replenishment_action", "label": "新品补货处理"})
            # Old snapshots can be exported before the next ETL adds the coverage column.
            has_coverage = any(col["name"] == "trial_post_support_days" for col in columns)
            columns = [col for col in columns if col["name"] not in
                       {"trial_fixed_replenish_qty", "trial_post_support_days"}]
            if has_coverage:
                pos = next(i for i, col in enumerate(columns) if col["name"] == "trial_replenishment_action")
                columns.insert(pos + 1, {"name": "trial_post_support_days", "label": "新品补货后可售天数"})
            columns.extend(dict(column) for column in CAPACITY_COLUMNS)
            if not any(row.get("regular_rule_version") for row in rows):
                columns = [col for col in columns if col["name"] not in REGULAR_COLUMNS]
            else:
                columns.append({"name": "route_sales_roles", "label": "路径销售角色"})
            return {"columns": columns, "rows": rows, "snapshot_date": format_day(selected_date),
                    "clearance_rows": clearance_rows}

    def _attach_follow_origin_inactivity(
        self,
        conn,
        rows: list[dict[str, Any]],
        selected_date: date,
    ) -> None:
        """Read the mapped original's own activity and attach it to its follower."""
        rows_by_origin: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for row in rows:
            row["follow_origin_inactive_30d"] = False
            if row.get("fllow_flag") != "是":
                continue
            country = row.get("country_category")
            store, _, msku = (row.get("follow_origin_link") or "").partition("/")
            if not country or not store or not msku:
                continue
            if (store, msku) != (row.get("seller_name_new"), row.get("seller_sku_adj")):
                rows_by_origin.setdefault((country, store, msku), []).append(row)

        origin_keys = list(rows_by_origin)
        for offset in range(0, len(origin_keys), 200):
            params: dict[str, Any] = {"snapshot_date": selected_date}
            predicates = []
            for index, (country, store, msku) in enumerate(origin_keys[offset:offset + 200]):
                predicates.append(
                    f"(country_category = %(country_{index})s and seller_name_new = %(store_{index})s "
                    f"and seller_sku_adj = %(msku_{index})s)"
                )
                params.update({f"country_{index}": country, f"store_{index}": store, f"msku_{index}": msku})

            with conn.cursor() as cursor:
                cursor.execute(
                    f"""
                    with zero_inventory as (
                        select country_category, seller_name_new, seller_sku_adj
                        from dashboard_inventory_daily_snapshot
                        where snapshot_date between date_sub(%(snapshot_date)s, interval 29 day)
                            and %(snapshot_date)s
                          and ({' or '.join(predicates)})
                        group by country_category, seller_name_new, seller_sku_adj
                        having count(distinct snapshot_date) = 30
                           and min(case when afn_fulfillable_quantity = 0 and stock_up_num = 0
                                        then 1 else 0 end) = 1
                    ), sales_period as (
                        select coalesce(max(period_end), date_sub(%(snapshot_date)s, interval 1 day)) as end_date
                        from dashboard_replenishment_country_metrics
                        where snapshot_date = %(snapshot_date)s and period_days = 30
                    )
                    select i.country_category, i.seller_name_new, i.seller_sku_adj
                    from zero_inventory i
                    join dashboard_product_performance_daily p
                      on p.country_category = i.country_category
                     and p.seller_name_new = i.seller_name_new
                     and p.seller_sku_adj = i.seller_sku_adj
                    cross join sales_period s
                    where p.dt_date between date_sub(s.end_date, interval 29 day) and s.end_date
                    group by i.country_category, i.seller_name_new, i.seller_sku_adj
                    having count(distinct p.dt_date) = 30
                       and min(case when p.sales_qty = 0 then 1 else 0 end) = 1
                    """,
                    params,
                )
                for item in cursor.fetchall():
                    key = (item["country_category"], item["seller_name_new"], item["seller_sku_adj"])
                    for row in rows_by_origin.get(key, []):
                        row["follow_origin_inactive_30d"] = True

    def _attach_new_product_export_marks(self, rows: list[dict[str, Any]], selected_date: date) -> None:
        """Export-only, bounded status lookup; never change replenishment decisions."""
        if not rows:
            return

        def load():
            with self.connect_source(connect_timeout=5, read_timeout=10) as source, source.cursor() as cursor:
                cursor.execute("""select max(data_date) as data_date
                    from dws_datasync.dws_product_operation_status_daily""")
                source_date = (cursor.fetchone() or {}).get("data_date")
                if source_date is None:
                    return source_date, None, None
                cursor.execute("""select country_category, store, msku, status_id, status_name
                    from dws_datasync.dws_product_operation_status_daily
                    where data_date = %s and entity_type = 'sales_key'""",
                    (source_date,))
                records = cursor.fetchall()
                status_by_key = {}
                new_product_keys = set()
                for record in records:
                    key = tuple(str(record.get(field) or "").strip().casefold()
                                for field in ("country_category", "store", "msku"))
                    if not all(key):
                        continue
                    status_name = str(record.get("status_name") or "").strip()
                    if status_name:
                        status_by_key[key] = status_name
                    if to_int(record.get("status_id")) == 302:
                        new_product_keys.add(key)
                return source_date, status_by_key, new_product_keys

        source_date, status_by_key, new_product_keys = None, None, None
        note = ""
        try:
            source_date, status_by_key, new_product_keys = self._cached(("export_new_product_status", selected_date), load)
            if status_by_key is None:
                note = "运营状态快照缺失，需核对新品状态"
        except (pymysql.MySQLError, OSError):
            note = "运营状态读取失败，需核对新品状态"
        for row in rows:
            key = tuple(str(row.get(field) or "").strip().casefold()
                        for field in ("country_category", "seller_name_new", "seller_sku_adj"))
            row["operation_status_date"] = format_day(source_date)
            row["new_product_note"] = note
            if not all(key):
                row["new_product_mark"] = "新品状态待核"
                row["new_product_note"] = "链接信息不完整，无法核对新品状态"
                row["operation_status"] = "运营状态待核"
            elif status_by_key is None:
                row["new_product_mark"] = "新品状态待核"
                row["operation_status"] = "运营状态待核"
            else:
                mark = "新品·测款扶持" if status_by_key.get(key) == "测款扶持" else "新品期"
                row["new_product_mark"] = mark if key in new_product_keys else ""
                row["operation_status"] = status_by_key.get(key) or "运营状态待核"

    @staticmethod
    def _zero_clearance_quantities(rows: list[dict[str, Any]], clearance_rows: list[dict[str, Any]]) -> None:
        def identity(row):
            return tuple(str(row.get(field) or "").strip().casefold()
                         for field in ("country_category", "seller_name_new", "seller_sku_adj"))

        blocked = {identity(row) for row in clearance_rows}
        for row in rows:
            if identity(row) not in blocked:
                continue
            for field in CLEARANCE_ZERO_COLUMNS:
                if field in row:
                    row[field] = 0
            row.update(replenish_block_reason=CLEARANCE_BLOCK_REASON, history_recovery_flag=0)
            if "moq_status" in row:
                row["moq_status"] = format_moq_status("not_applicable")

    def _clearance_export_items(self, conn, selected_date: date, site: str, store: str,
                                keyword: str) -> list[dict[str, Any]]:
        """Small appendix, scoped by identity only; never recompute replenishment during export."""
        params: dict[str, Any] = {"snapshot_date": selected_date}
        identity_filters = []
        if site and site != "all":
            identity_filters.append("country_category = %(site)s")
            params["site"] = site
        if store and store != "all":
            identity_filters.append("seller_name_new = %(store)s")
            params["store"] = store
        if keyword.strip():
            identity_filters.append("seller_sku_adj like %(keyword)s")
            params["keyword"] = f"%{keyword.strip()}%"
        identity_where = "".join(f" and {part}" for part in identity_filters)
        saved = []
        with conn.cursor() as cursor:
            try:
                cursor.execute(f"""select country_category, seller_name_new, seller_sku_adj,
                    reference_qty, '清货名单，禁止补货' as block_reason
                    from dashboard_replenishment_clearance_audit
                    where snapshot_date = %(snapshot_date)s and reference_qty > 0 {identity_where}
                    order by country_category, seller_name_new, seller_sku_adj""", params)
                saved = cursor.fetchall()
            except pymysql.err.ProgrammingError as exc:
                if exc.args[0] != 1146:
                    raise

        # Old snapshots need an export-time block; retain their original demand
        # here for the audit appendix, before clearing the executable rows.
        with self.connect_source() as source, source.cursor() as cursor:
            cursor.execute(SELECT_CLEARANCE_SYNC_SQL)
            entries = cursor.fetchall()
        if not entries:
            return saved
        matches = []
        global_mskus = []
        for index, entry in enumerate(entries):
            msku_param = f"clearance_msku_{index}"
            params[msku_param] = entry["msku"]
            if entry["store"] == "全部":
                global_mskus.append(f"%({msku_param})s")
            else:
                store_param = f"clearance_store_{index}"
                params[store_param] = entry["store"]
                matches.append(f"(trim(r.seller_sku_adj) = %({msku_param})s and "
                               f"lower(trim(r.seller_name_new)) = %({store_param})s)")
        if global_mskus:
            matches.append(f"trim(r.seller_sku_adj) in ({', '.join(global_mskus)})")
        quantity = self._detail_replenish_qty_expr("r")
        with conn.cursor() as cursor:
            cursor.execute(f"""select * from (
                select r.country_category, r.seller_name_new, r.seller_sku_adj,
                    {quantity} as reference_qty
                from dashboard_pur_plan_replenish_data r
                where r.cur_date=%(snapshot_date)s and ({' or '.join(matches)})
                ) matched where reference_qty > 0 {identity_where}
                order by country_category, seller_name_new, seller_sku_adj""",
                self._with_display_level_params(params))
            rows = cursor.fetchall()
        for row in rows:
            row["block_reason"] = CLEARANCE_BLOCK_REASON
        saved_keys = {(row.get("country_category"), row.get("seller_name_new"), row.get("seller_sku_adj"))
                      for row in saved}
        return [*saved, *(row for row in rows if
                (row.get("country_category"), row.get("seller_name_new"), row.get("seller_sku_adj")) not in saved_keys)]

    def _attach_product_tags(self, rows: list[dict[str, Any]], sku_field: str) -> None:
        """Enrich existing results with current product tags, without multiplying rows."""
        skus = sorted({row[sku_field] for row in rows if row.get(sku_field)})
        tags_by_sku: dict[str, set[str]] = {}
        if skus:
            with self.connect_source() as conn:
                with conn.cursor() as cursor:
                    for offset in range(0, len(skus), 500):
                        batch = skus[offset:offset + 500]
                        placeholders = ", ".join(["%s"] * len(batch))
                        cursor.execute(
                            f"""
                            select sku, tag_name
                            from dwd_datasync.lx_product_local_product_info
                            where sku in ({placeholders})
                              and tag_name is not null and tag_name <> ''
                            """,
                            batch,
                        )
                        for product in cursor.fetchall():
                            tag = (product.get("tag_name") or "").strip()
                            if tag:
                                tags_by_sku.setdefault(product["sku"], set()).add(tag)
        for row in rows:
            row["product_tags"] = " | ".join(sorted(tags_by_sku.get(row.get(sku_field), set())))

    def get_country_metrics(
        self,
        snapshot_date: str = "",
        site: str = "",
        store: str = "",
        msku: str = "",
        period_days: int | str | None = 30,
        sort_field: str = "",
        sort_dir: str = "",
    ) -> dict[str, Any]:
        safe_period_days = self._normalize_country_period_days(period_days)
        sort_map = {
            "country": "m.country",
            "listing_price": "m.listing_price",
            "margin_price_35": "margin_price_35",
            "margin_price_10": "margin_price_10",
            "sales_qty": "sales_qty",
            "natural_daily_sales": "natural_daily_sales",
            "salable_daily_sales": "salable_daily_sales",
            "sales_amount": "sales_amount",
            "order_gross_profit": "order_gross_profit",
            "order_gross_margin": "order_gross_margin",
            "avg_ranking": "avg_ranking",
            "sessions_total": "sessions_total",
            "conversion_rate": "conversion_rate",
            "ad_spend": "ad_spend",
            "ad_sales": "ad_sales",
            "acos": "acos",
        }
        sort_column = sort_map.get(sort_field or "", "sales_qty")
        direction = "asc" if str(sort_dir or "").lower() == "asc" else "desc"
        with self.connect() as conn:
            selected_date = parse_day(snapshot_date) or self._latest_date(conn)
            if not selected_date or not site or not store or not msku:
                return self._empty_country_metrics(selected_date, safe_period_days, site, store, msku)
            params = {
                "snapshot_date": selected_date,
                "period_days": safe_period_days,
                "site": site,
                "store": store,
                "msku": msku,
            }
            with conn.cursor() as cursor:
                cursor.execute(
                    f"""
                    select
                        m.period_start,
                        m.period_end,
                        m.country,
                        m.local_sku_list,
                        m.listing_price,
                        p.margin_price_35,
                        p.margin_price_30,
                        p.margin_price_25,
                        p.margin_price_20,
                        p.margin_price_15,
                        p.margin_price_10,
                        p.margin_price_5,
                        p.margin_price_0,
                        m.sales_qty,
                        m.natural_daily_sales,
                        m.salable_days,
                        m.salable_daily_sales,
                        m.sales_amount,
                        m.order_gross_profit,
                        m.order_gross_margin,
                        m.avg_ranking,
                        m.best_ranking,
                        m.worst_ranking,
                        m.sessions_total,
                        m.conversion_rate,
                        m.ad_spend,
                        m.ad_orders,
                        m.ad_sales,
                        m.ad_clicks,
                        m.ad_impressions,
                        m.acos,
                        m.ctr
                    from dashboard_replenishment_country_metrics m
                    left join (
                        select
                            snapshot_date,
                            country_category,
                            country,
                            seller_name_new,
                            seller_sku,
                            max(margin_price_35) as margin_price_35,
                            max(margin_price_30) as margin_price_30,
                            max(margin_price_25) as margin_price_25,
                            max(margin_price_20) as margin_price_20,
                            max(margin_price_15) as margin_price_15,
                            max(margin_price_10) as margin_price_10,
                            max(margin_price_5) as margin_price_5,
                            max(margin_price_0) as margin_price_0
                        from dashboard_limit_price_daily_snapshot
                        where snapshot_date = (
                            select max(snapshot_date)
                            from dashboard_limit_price_daily_snapshot
                            where snapshot_date <= %(snapshot_date)s
                        )
                          and country_category = %(site)s
                          and seller_name_new = %(store)s
                          and seller_sku = %(msku)s
                        group by snapshot_date, country_category, country, seller_name_new, seller_sku
                    ) p
                      on p.country_category = m.country_category
                     and p.country = m.country
                     and p.seller_name_new = m.seller_name_new
                     and p.seller_sku = m.seller_sku_adj
                    where m.snapshot_date = %(snapshot_date)s
                      and m.period_days = %(period_days)s
                      and m.country_category = %(site)s
                      and m.seller_name_new = %(store)s
                      and m.seller_sku_adj = %(msku)s
                    order by {sort_column} {direction}, m.country
                    """,
                    params,
                )
                rows = cursor.fetchall()
        items = [self._serialize_country_metric(row) for row in rows]
        sales_amount = sum(item["sales_amount"] for item in items)
        order_gross_profit = sum(item["order_gross_profit"] for item in items)
        return {
            "snapshot_date": format_day(selected_date),
            "period_days": safe_period_days,
            "period_start": format_day(rows[0].get("period_start")) if rows else None,
            "period_end": format_day(rows[0].get("period_end")) if rows else None,
            "parent": {"site": site, "store": store, "msku": msku},
            "summary": {
                "country_count": len(items),
                "sales_qty": round(sum(item["sales_qty"] for item in items), 2),
                "sales_amount": round(sales_amount, 2),
                "order_gross_profit": round(order_gross_profit, 2),
                "order_gross_margin": round(order_gross_profit / sales_amount, 6) if sales_amount else 0,
            },
            "items": items,
        }

    def _latest_date(self, conn) -> date | None:
        with conn.cursor() as cursor:
            cursor.execute("select max(cur_date) as cur_date from dashboard_pur_plan_replenish_data")
            row = cursor.fetchone() or {}
        return row.get("cur_date")

    def _previous_date(self, conn, selected_date: date) -> date | None:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                select max(cur_date) as cur_date
                from dashboard_pur_plan_replenish_data
                where cur_date < %(snapshot_date)s
                """,
                {"snapshot_date": selected_date},
            )
            row = cursor.fetchone() or {}
        return row.get("cur_date")

    def _meta(self, conn) -> dict[str, Any]:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                select cur_date
                from dashboard_pur_plan_replenish_data
                group by cur_date
                order by cur_date desc
                limit 30
                """
            )
            dates = [format_day(row.get("cur_date")) for row in cursor.fetchall()]
            cursor.execute(
                """
                select distinct country_category
                from dashboard_pur_plan_replenish_data
                where country_category is not null and country_category <> ''
                order by country_category
                """
            )
            sites = [row["country_category"] for row in cursor.fetchall()]
            cursor.execute(
                """
                select distinct seller_name_new
                from dashboard_pur_plan_replenish_data
                where seller_name_new is not null and seller_name_new <> ''
                order by seller_name_new
                limit 500
                """
            )
            stores = [row["seller_name_new"] for row in cursor.fetchall()]
        return {
            "dates": [item for item in dates if item],
            "sites": sites,
            "stores": stores,
            "levels": [
                {"key": "all", "label": LEVEL_ALL},
                {"key": LEVEL_URGENT, "label": LEVEL_URGENT},
                {"key": LEVEL_SUGGESTED, "label": LEVEL_SUGGESTED},
                {"key": LEVEL_PLANNED, "label": LEVEL_PLANNED},
                {"key": LEVEL_ADVANCE, "label": LEVEL_ADVANCE},
                {"key": LEVEL_SUFFICIENT, "label": LEVEL_SUFFICIENT},
                {"key": LEVEL_ZERO_SALES, "label": LEVEL_ZERO_SALES},
                {"key": LEVEL_HISTORY_RECOVERY, "label": LEVEL_HISTORY_RECOVERY},
                {"key": LEVEL_BELOW_MOQ, "label": LEVEL_BELOW_MOQ},
            ],
        }

    def _build_where(
        self,
        snapshot_date: date,
        level: str,
        category: str,
        site: str,
        store: str,
        keyword: str,
        category_expr: str | None = None,
        moq_status: str = "all",
        regular_fields: bool = False,
        decision_path: str = "all",
        has_trial: bool = False,
    ) -> tuple[str, dict[str, Any]]:
        clauses = ["cur_date = %(snapshot_date)s", "trim(seller_sku_adj) not in ('', '-')"]
        params: dict[str, Any] = self._with_display_level_params({"snapshot_date": snapshot_date})
        if regular_fields:
            params["regular_fields"] = True
            if has_trial:
                params["has_trial"] = True
        if decision_path in PATH_FILTERS:
            supported = regular_fields and (decision_path != "302" or has_trial)
            clauses.append(f"({PATH_FILTERS[decision_path]})" if supported else "1=0")
        if level == TRIAL_SUGGESTION:
            clauses.append(f"({TRIAL_PATH}) and executable_replenish_qty > 0" if regular_fields and has_trial else "1=0")
        elif regular_fields and level in REGULAR_FILTERS:
            clauses.append(f"{REGULAR_POSITIVE} and {REGULAR_FILTERS[level]}")
        elif regular_fields and level in REGULAR_PATHS:
            clauses.append(f"regular_rule_version is not null and {REGULAR_PATHS[level]}")
        elif regular_fields and level == "未取得日销":
            # Keep previously bookmarked links usable without offering a mixed tab.
            clauses.append("support_replenish_level_sort in (10, 14, 15)")
        elif level and level != "all":
            clauses.append(f"{self._snapshot_levels(regular_fields)[0]} = %(level)s")
            params["level"] = level
        if category and category != "all" and category_expr:
            clauses.append(f"coalesce({category_expr}, '未分类') = %(category)s")
            params["category"] = category
            category = "all"
        if category and category != "all":
            clauses.append("coalesce(abcd_category, '未分类') = %(category)s")
            params["category"] = category
        if site and site != "all":
            clauses.append("country_category = %(site)s")
            params["site"] = site
        if store and store != "all":
            clauses.append("seller_name_new = %(store)s")
            params["store"] = store
        if keyword:
            clauses.append(
                "(seller_sku_adj like %(keyword)s or seller_name_new like %(keyword)s "
                "or country_category like %(keyword)s or coalesce(max_sku, '') like %(keyword)s)"
            )
            params["keyword"] = f"%{keyword.strip()}%"
        params["role_period_days"] = expression_period(category_expr or "")
        if moq_status in {"below_minimum", "unconfigured", "met", "not_applicable"}:
            clauses.append("moq_status = %(moq_status)s")
            params["moq_status"] = moq_status
        return " and ".join(clauses), params

    def _summary(self, conn, filters: str, params: dict[str, Any]) -> dict[str, Any]:
        query_params = {
            **params,
            "level_urgent": LEVEL_URGENT,
            "level_suggested": LEVEL_SUGGESTED,
            "level_planned": LEVEL_PLANNED,
            "level_sufficient": LEVEL_SUFFICIENT,
            "level_zero_sales": LEVEL_ZERO_SALES,
            "level_history_recovery": LEVEL_HISTORY_RECOVERY,
            "level_below_moq": LEVEL_BELOW_MOQ,
        }
        display_level_expr = self._display_level_expr()
        regular = params.get("regular_fields", False)
        amounts = self._snapshot_amounts(regular)
        calc_pool_condition = self._calc_pool_condition(regular_fields=regular)
        # These filters and subtotals share a predicate. Count positive target
        # rows only; unassigned members still appear in the full link detail.
        splits = []
        if regular:
            groups = {"total": REGULAR_POSITIVE}
            if params.get("has_trial"):
                groups["trial"] = f"({TRIAL_PATH}) and executable_replenish_qty > 0"
            groups.update({str(i): f"{REGULAR_POSITIVE} and {condition}"
                           for i, condition in enumerate(REGULAR_FILTERS.values())})
            for i, eligible in groups.items():
                for key, column in (("count", "1"), ("qty", "executable_replenish_qty"),
                                    ("cost", REGULAR_COST), ("missing", REGULAR_COST_MISSING)):
                    splits.append(f"sum(case when {eligible} then {column} else 0 end) as reg_{i}_{key},")
            # Use the saved precision and original rules for e.g. the 302 rows.
            other_qty = self._display_replenish_qty_expr()
            other_cost = self._display_replenish_cost_expr()
            splits.extend([
                f"sum(case when regular_rule_version is null and ({other_qty}) > 0 then 1 else 0 end) as other_count,",
                f"sum(case when regular_rule_version is null then {other_qty} else 0 end) as other_qty,",
                f"sum(case when regular_rule_version is null then {other_cost} else 0 end) as other_cost,",
            ])
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                select
                    count(*) as sku_count,
                    count(*) as all_msku_count,
                    count(*) as detail_row_count,
                    sum(case when {calc_pool_condition} then 1 else 0 end) as calc_msku_count,
                    sum({amounts['replenish_qty']}) as replenish_qty,
                    sum({amounts['replenish_box_qty']}) as replenish_box_qty,
                    sum({amounts['replenish_cost']}) as replenish_cost,
                    {' '.join(splits)}
                    avg(inventory_support_days) as avg_support_days,
                    sum(case when {display_level_expr} = %(level_urgent)s then 1 else 0 end) as urgent_count,
                    sum(case when {display_level_expr} = %(level_suggested)s then 1 else 0 end) as suggested_count,
                    sum(case when {display_level_expr} = %(level_planned)s then 1 else 0 end) as planned_count,
                    sum(case when {display_level_expr} = %(level_sufficient)s then 1 else 0 end) as sufficient_count,
                    sum(case when {display_level_expr} = %(level_zero_sales)s then 1 else 0 end) as zero_sales_count,
                    sum(case when {display_level_expr} = %(level_history_recovery)s then 1 else 0 end) as history_recovery_count,
                    sum(case when moq_status = 'below_minimum' then 1 else 0 end) as moq_warning_count,
                    sum(case when moq_status = 'below_minimum' then calculated_replenish_qty else 0 end) as moq_warning_calculated_qty
                from {self._role_source(params)} role_rows
                where {filters}
                """,
                query_params,
            )
            row = cursor.fetchone() or {}

        def subtotal(prefix):
            count = to_int(row.get(f"{prefix}_count"))
            missing = to_int(row.get(f"{prefix}_missing"))
            return {
                "count": count, "qty": to_int(row.get(f"{prefix}_qty")),
                "cost": None if missing and missing == count else round(to_float(row.get(f"{prefix}_cost")), 2),
                "missing_cost_count": missing,
            }

        return {
            "sku_count": to_int(row.get("sku_count")),
            "all_msku_count": to_int(row.get("all_msku_count")),
            "detail_row_count": to_int(row.get("detail_row_count")),
            "calc_msku_count": to_int(row.get("calc_msku_count")),
            "regular_total": subtotal("reg_total") if regular else None,
            "trial_total": subtotal("reg_trial") if params.get("has_trial") else None,
            "other_total": subtotal("other") if regular else None,
            "regular_suggestions": [
                {"filter": label, "label": REGULAR_FILTER_LABELS.get(label, label),
                 "path": REGULAR_SUGGESTION_PATHS.get(label), **subtotal(f"reg_{i}")}
                for i, label in enumerate(REGULAR_FILTERS)
            ] if regular else [],
            "replenish_qty": round(to_float(row.get("replenish_qty")), 2),
            "replenish_box_qty": round(to_float(row.get("replenish_box_qty")), 2),
            "replenish_cost": round(to_float(row.get("replenish_cost")), 2),
            "avg_support_days": round(to_float(row.get("avg_support_days")), 2),
            "urgent_count": to_int(row.get("urgent_count")),
            "suggested_count": to_int(row.get("suggested_count")),
            "planned_count": to_int(row.get("planned_count")),
            "sufficient_count": to_int(row.get("sufficient_count")),
            "zero_sales_count": to_int(row.get("zero_sales_count")),
            "history_recovery_count": to_int(row.get("history_recovery_count")),
            "moq_warning_count": to_int(row.get("moq_warning_count")),
            "moq_warning_calculated_qty": round(to_float(row.get("moq_warning_calculated_qty")), 2),
        }

    def _level_summary(self, conn, filters: str, params: dict[str, Any], category_expr: str) -> list[dict[str, Any]]:
        regular = params.get("regular_fields", False)
        display_level_expr, display_level_sort_expr = self._snapshot_levels(regular)
        amounts = self._snapshot_amounts(regular)
        calc_pool_condition = self._calc_pool_condition(regular_fields=regular)
        missing = f"sum(case when {REGULAR_POSITIVE} and {REGULAR_COST_MISSING} then 1 else 0 end)" if regular else "0"
        query_params = self._with_display_level_params(params)
        paths = {key: predicate for key, predicate in PATH_FILTERS.items()
                 if regular and (key != "302" or params.get("has_trial"))}
        path_counts = "".join(
            f"sum(case when {predicate} then 1 else 0 end) as path_{key}_count, "
            f"sum(case when ({predicate}) and executable_replenish_qty > 0 then 1 else 0 end) as path_{key}_positive, "
            for key, predicate in paths.items()
        )
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                select
                    {display_level_sort_expr} as display_level_sort,
                    {display_level_expr} as display_level,
                    {path_counts}
                    count(*) as sku_count,
                    count(*) as all_msku_count,
                    count(*) as detail_row_count,
                    sum(case when {calc_pool_condition} then 1 else 0 end) as calc_msku_count,
                    sum({amounts['replenish_qty']}) as replenish_qty,
                    sum({amounts['replenish_cost']}) as replenish_cost,
                    {missing} as missing_cost_count,
                    avg(inventory_support_days) as avg_support_days
                from {self._role_source(params)} role_rows
                where {filters}
                group by display_level_sort, display_level
                order by case when display_level_sort = 10 then 1 else 0 end, display_level_sort
                """,
                query_params,
            )
            rows = cursor.fetchall()
            cursor.execute(
                f"""
                select
                    {display_level_sort_expr} as display_level_sort,
                    coalesce({category_expr}, '未分类') as abcd_category,
                    count(*) as sku_count
                from {self._role_source(params)} role_rows
                where {filters}
                group by display_level_sort, coalesce({category_expr}, '未分类')
                order by display_level_sort, sku_count desc, abcd_category
                """,
                query_params,
            )
            mix_rows = cursor.fetchall()
        category_mix: dict[int, list[dict[str, Any]]] = {}
        for row in mix_rows:
            sort = to_int(row.get("display_level_sort"))
            category_mix.setdefault(sort, []).append(
                {
                    "category": row.get("abcd_category") or "未分类",
                    "sku_count": to_int(row.get("sku_count")),
                }
            )
        return [
            {
                "sort": to_int(row.get("display_level_sort")),
                "level": row.get("display_level") or LEVEL_UNKNOWN,
                "sku_count": to_int(row.get("sku_count")),
                "all_msku_count": to_int(row.get("all_msku_count")),
                "detail_row_count": to_int(row.get("detail_row_count")),
                "calc_msku_count": to_int(row.get("calc_msku_count")),
                "replenish_qty": round(to_float(row.get("replenish_qty")), 2),
                "replenish_cost": round(to_float(row.get("replenish_cost")), 2),
                "missing_cost_count": to_int(row.get("missing_cost_count")),
                "avg_support_days": round(to_float(row.get("avg_support_days")), 2),
                "category_mix": category_mix.get(to_int(row.get("display_level_sort")), []),
                "path_mix": [{"path": key, "count": to_int(row.get(f"path_{key}_count")),
                              "positive": to_int(row.get(f"path_{key}_positive"))} for key in paths],
            }
            for row in rows
        ]

    def _calc_pool_condition(self, prefix: str = "", *, regular_fields: bool = False) -> str:
        legacy = (
            f"{prefix}support_replenish_level_sort in (1, 2, 3, 9) "
            f"and coalesce({prefix}moq_status, '') <> 'below_minimum' "
            f"and not (coalesce({prefix}asin_merge_flag, 0) = 1 "
            f"and coalesce({prefix}replenish_qty, 0) = 0)"
        )
        if regular_fields:
            # A 302 link can be short on stock but have no purchase advice.
            # Count its final units just like regular and campaign orders.
            return f"{prefix}executable_replenish_qty > 0"
        return legacy

    def _level_flow_summary(
        self,
        conn,
        selected_date: date,
        category: str,
        site: str,
        store: str,
        keyword: str,
        category_expr: str,
        regular_fields: bool = False,
    ) -> dict[str, Any]:
        prev_date = self._previous_date(conn, selected_date)
        if not prev_date:
            return {"dates": {"prev_date": None, "cur_date": format_day(selected_date)}, "levels": {}}
        rows = self._level_flow_rows(
            conn,
            selected_date,
            prev_date,
            category,
            site,
            store,
            keyword,
            category_expr,
            FLOW_ALL,
            FLOW_ALL,
            regular_fields=regular_fields,
        )
        payload = self._build_level_flow_payload(
            rows,
            format_day(prev_date),
            format_day(selected_date),
            target_category=category,
        )
        return {
            "dates": payload["dates"],
            "levels": {row["level"]: row for row in payload["level_changes"]},
        }

    def _attach_level_flow_summary(self, level_summary: list[dict[str, Any]], flow_summary: dict[str, Any]) -> None:
        changes = flow_summary.get("levels", {})
        for row in level_summary:
            row["flow"] = changes.get(
                row.get("level"),
                {
                    "delta_count": 0,
                    "new_count": 0,
                    "in_count": 0,
                    "out_count": 0,
                    "exit_count": 0,
                    "stay_count": 0,
                },
            )

    def _qualify_product_category_expr(self, expr: str, alias: str) -> str:
        qualified = expr
        for column in sorted(PRODUCT_CATEGORY_SQL_COLUMNS, key=len, reverse=True):
            qualified = re.sub(rf"(?<![\w.]){re.escape(column)}\b", f"{alias}.{column}", qualified)
        return qualified

    def _role_source(self, params: dict[str, Any], period: int | None = None) -> str:
        dates = [name for name in ("snapshot_date", "prev_date") if name in params]
        return replenishment_source_sql(period or params.get("role_period_days", 30), dates)

    def _capacity_demand_items(self, conn, selected_date: date) -> list[dict[str, Any]]:
        """All positive displayed demands; UI filters cannot change shared capacity totals."""
        quantity = self._display_replenish_qty_expr("r")
        params = self._with_display_level_params({"snapshot_date": selected_date})
        with conn.cursor() as cursor:
            cursor.execute(f"""select r.country_category, r.seller_name_new, r.seller_sku_adj,
                r.max_sku, {quantity} as replenish_qty
                from dashboard_pur_plan_replenish_data r
                where r.cur_date=%(snapshot_date)s and trim(r.seller_sku_adj) not in ('', '-')
                and ({quantity})>0""", params)
            return cursor.fetchall()

    def _history_recovery_display_condition(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        return (
            f"coalesce({prefix}history_recovery_flag, 0) = 1 "
            f"and coalesce({prefix}support_replenish_level_sort, 99) not in (1, 2, 3) "
            f"and not ({self._followed_block_display_condition(alias)}) "
            f"and not (coalesce({prefix}asin_merge_flag, 0) = 1 "
            f"and coalesce({prefix}replenish_qty, 0) = 0)"
        )

    def _followed_block_display_condition(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        return f"coalesce({prefix}replenish_block_reason, '') = %(level_followed_block)s"

    def _snapshot_levels(self, regular_fields: bool, alias: str = "") -> tuple[str, str]:
        """Split pre-migration level 10 using the dated ETL reasons, never today's role filter."""
        name, rank = self._display_level_expr(alias), self._display_level_sort_expr(alias)
        if not regular_fields:
            return name, rank
        p = f"{alias}." if alias else ""
        legacy = (f"{p}support_replenish_level_sort = 10 and {p}support_replenish_level = '未取得日销' "
                  f"and {p}regular_rule_version is not null")
        failed = f"{p}regular_route is null and instr({p}regular_reason, '角色未达标') > 0"
        months = f"{p}regular_route in ('B','C') and instr({p}regular_reason, '个合格月') > 0"
        return (
            f"case when {legacy} then case when {failed} then '销售角色未达标' "
            f"when {months} then '合格月不足' else '数据缺失' end else {name} end",
            f"case when {legacy} then case when {failed} then 14 "
            f"when {months} then 15 else 10 end else {rank} end",
        )

    def _display_level_expr(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        return (
            f"case when {prefix}moq_status = 'below_minimum' then %(level_below_moq)s "
            f"when {prefix}replenish_block_reason='搬厂提前补货' and {prefix}replenish_qty>0 then '提前补货' "
            f"when {self._history_recovery_display_condition(alias)} "
            f"then %(level_history_recovery)s else {prefix}support_replenish_level end"
        )

    def _display_level_sort_expr(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        return (
            f"case when {prefix}moq_status = 'below_minimum' then 7 "
            f"when {prefix}replenish_block_reason='搬厂提前补货' and {prefix}replenish_qty>0 then 9 "
            f"when {self._history_recovery_display_condition(alias)} "
            f"then 6 else {prefix}support_replenish_level_sort end"
        )

    def _history_recovery_restore_qty_expr(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        return f"case when coalesce({prefix}max_cg_box_pcs, 0) > 0 then {prefix}max_cg_box_pcs else 50 end"

    def _display_replenish_qty_expr(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        legacy_expr = (
            f"case when {self._history_recovery_display_condition(alias)} "
            f"then {self._history_recovery_restore_qty_expr(alias)} else coalesce({prefix}replenish_qty, 0) end"
        )
        return (
            f"case when {prefix}moq_status is not null "
            f"then coalesce({prefix}executable_replenish_qty, 0) else {legacy_expr} end"
        )

    def _calculated_replenish_qty_expr(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        legacy_expr = (
            f"case when {self._history_recovery_display_condition(alias)} "
            f"then {self._history_recovery_restore_qty_expr(alias)} else coalesce({prefix}replenish_qty, 0) end"
        )
        return (
            f"case when {prefix}moq_status is not null "
            f"then coalesce({prefix}calculated_replenish_qty, 0) else {legacy_expr} end"
        )

    def _display_replenish_box_qty_expr(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        legacy_expr = (
            f"case when {self._history_recovery_display_condition(alias)} "
            f"then case when coalesce({prefix}max_cg_box_pcs, 0) > 0 then 1 else 0 end "
            f"else coalesce({prefix}replenish_box_qty, 0) end"
        )
        return (
            f"case when {prefix}moq_status is not null "
            f"then coalesce({prefix}executable_replenish_box_qty, 0) else {legacy_expr} end"
        )

    def _calculated_replenish_box_qty_expr(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        legacy_expr = (
            f"case when {self._history_recovery_display_condition(alias)} "
            f"then case when coalesce({prefix}max_cg_box_pcs, 0) > 0 then 1 else 0 end "
            f"else coalesce({prefix}replenish_box_qty, 0) end"
        )
        return f"coalesce({prefix}calculated_replenish_box_qty, {legacy_expr})"

    def _display_replenish_cost_expr(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        unit_cost_expr = f"{prefix}max_cg_price + {prefix}max_cg_transport_costs"
        legacy_expr = (
            f"case when {self._history_recovery_display_condition(alias)} "
            f"then case when {prefix}max_cg_price is not null "
            f"and {prefix}max_cg_transport_costs is not null "
            f"then {self._history_recovery_restore_qty_expr(alias)} * ({unit_cost_expr}) "
            f"else 0 end "
            f"else coalesce({prefix}replenish_cost, 0) end"
        )
        return (
            f"case when {prefix}moq_status is not null "
            f"then coalesce({prefix}executable_replenish_cost, 0) else {legacy_expr} end"
        )

    def _calculated_replenish_cost_expr(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        unit_cost_expr = f"coalesce({prefix}max_cg_price, 0) + coalesce({prefix}max_cg_transport_costs, 0)"
        legacy_expr = (
            f"case when {self._history_recovery_display_condition(alias)} "
            f"then {self._history_recovery_restore_qty_expr(alias)} * ({unit_cost_expr}) "
            f"else coalesce({prefix}replenish_cost, 0) end"
        )
        return f"coalesce({prefix}calculated_replenish_cost, {legacy_expr})"

    def _detail_replenish_qty_expr(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        return (
            f"case when {prefix}moq_status = 'below_minimum' "
            f"then coalesce({prefix}calculated_replenish_qty, 0) "
            f"else {self._display_replenish_qty_expr(alias)} end"
        )

    def _detail_replenish_box_qty_expr(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        return (
            f"case when {prefix}moq_status = 'below_minimum' "
            f"then {self._calculated_replenish_box_qty_expr(alias)} "
            f"else {self._display_replenish_box_qty_expr(alias)} end"
        )

    def _detail_replenish_cost_expr(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        return (
            f"case when {prefix}moq_status = 'below_minimum' "
            f"then {self._calculated_replenish_cost_expr(alias)} "
            f"else {self._display_replenish_cost_expr(alias)} end"
        )

    def _snapshot_amounts(self, regular_fields: bool, *, detail: bool = False) -> dict[str, str]:
        """Regular suggestions use the saved executable amounts, even below MOQ.

        Legacy and 302 rows retain pre-MOQ demand in the detail query.
        """
        amounts = {
            "replenish_qty": self._detail_replenish_qty_expr(),
            "replenish_box_qty": self._detail_replenish_box_qty_expr(),
            "replenish_cost": self._detail_replenish_cost_expr(),
        } if detail else {
            "replenish_qty": self._display_replenish_qty_expr(),
            "replenish_box_qty": self._display_replenish_box_qty_expr(),
            "replenish_cost": self._display_replenish_cost_expr(),
        }
        if not regular_fields:
            return amounts
        for name, legacy in amounts.items():
            current = REGULAR_COST if name == "replenish_cost" else f"executable_{name}"
            amounts[name] = f"case when regular_rule_version is not null then {current} else {legacy} end"
        return amounts

    def _display_block_reason_expr(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        current_link_expr = f"concat({prefix}seller_name_new, '/', {prefix}seller_sku_adj)"
        return (
            f"case when {self._followed_block_display_condition(alias)} then %(level_followed_block)s "
            f"when coalesce({prefix}asin_merge_flag, 0) = 1 "
            f"and {prefix}asin_merge_reason = '无可承接补货店铺' then {prefix}asin_merge_reason "
            f"when coalesce({prefix}asin_merge_flag, 0) = 1 "
            f"and coalesce({prefix}replenish_qty, 0) = 0 "
            f"and coalesce({prefix}asin_merge_target, '') <> '' "
            f"and {current_link_expr} <> {prefix}asin_merge_target then %(asin_merge_consolidated_block)s "
            f"when coalesce({prefix}asin_merge_flag, 0) = 1 "
            f"and coalesce({prefix}replenish_qty, 0) = 0 then %(asin_merge_sufficient_block)s "
            f"when coalesce({prefix}asin_merge_flag, 0) = 1 then {prefix}asin_merge_reason "
            f"else {prefix}replenish_block_reason end"
        )

    def _display_asin_merge_reason_expr(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        current_link_expr = f"concat({prefix}seller_name_new, '/', {prefix}seller_sku_adj)"
        return (
            f"case when coalesce({prefix}asin_merge_flag, 0) = 1 "
            f"and {prefix}asin_merge_reason = '无可承接补货店铺' then {prefix}asin_merge_reason "
            f"when coalesce({prefix}asin_merge_flag, 0) = 1 "
            f"and coalesce({prefix}replenish_qty, 0) = 0 "
            f"and coalesce({prefix}asin_merge_target, '') <> '' "
            f"and {current_link_expr} <> {prefix}asin_merge_target then %(asin_merge_consolidated_block)s "
            f"when coalesce({prefix}asin_merge_flag, 0) = 1 "
            f"and coalesce({prefix}replenish_qty, 0) = 0 then %(asin_merge_sufficient_block)s "
            f"else {prefix}asin_merge_reason end"
        )

    def _display_support_days_expr(self, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        return (
            f"case when {prefix}arrival_inventory_support_days is not null "
            f"and {prefix}effective_purchase_lead_days is not null "
            f"then {prefix}arrival_inventory_support_days + {prefix}effective_purchase_lead_days "
            f"else {prefix}inventory_support_days end"
        )

    def _display_product_daily_sales_expr(self, period_metrics: dict[str, str], alias: str = "") -> str:
        daily_sales_expr = self._qualify_product_category_expr(period_metrics["daily_sales_expr"], alias) if alias else period_metrics["daily_sales_expr"]
        return daily_sales_expr

    def _with_display_level_params(self, params: dict[str, Any]) -> dict[str, Any]:
        return {
            **params,
            "level_below_moq": LEVEL_BELOW_MOQ,
            "level_history_recovery": LEVEL_HISTORY_RECOVERY,
            "level_sufficient": LEVEL_SUFFICIENT,
            "level_followed_block": LEVEL_FOLLOWED_BLOCK,
            "asin_merge_consolidated_block": ASIN_MERGE_CONSOLIDATED_BLOCK,
            "asin_merge_sufficient_block": ASIN_MERGE_SUFFICIENT_BLOCK,
        }

    def _level_flow_rows(
        self,
        conn,
        selected_date: date,
        prev_date: date,
        category: str,
        site: str,
        store: str,
        keyword: str,
        category_expr: str,
        level: str,
        flow_type: str,
        regular_fields: bool = False,
    ) -> list[dict[str, Any]]:
        filters, params = self._level_flow_filters(selected_date, prev_date, category, site, store, keyword)
        params["role_period_days"] = expression_period(category_expr)
        prev_category_expr = self._qualify_product_category_expr(category_expr, "p")
        cur_category_expr = self._qualify_product_category_expr(category_expr, "c")
        prev_level_expr, prev_level_sort_expr = self._snapshot_levels(regular_fields, "p")
        cur_level_expr, cur_level_sort_expr = self._snapshot_levels(regular_fields, "c")
        query_params = self._with_display_level_params(params)
        # Narrow, separately materialized dates prevent MySQL from nesting a
        # full role-aggregate scan inside every current/previous row lookup.
        # Role formulas, grouping, collations and cross-day joins stay unchanged.
        period = params["role_period_days"]
        flow_columns = f"""cur_date, country_category, seller_name_new, seller_sku_adj,
            max_sku, support_replenish_level, support_replenish_level_sort,
            moq_status, history_recovery_flag, replenish_block_reason, asin_merge_flag,
            replenish_qty, replenish_cost, inventory_support_days, support_inventory_qty,
            available_total, stock_up_num, local_quantity, sc_quantity_purchase_plan,
            daily_avg_sales, final_sales_30d, abcd_category,
            role_daily_sales_{period}d, role_margin_rate_{period}d"""
        if regular_fields:
            flow_columns += ", regular_rule_version, regular_route, regular_reason"
        current_source = replenishment_source_sql(period, ("snapshot_date",))
        previous_source = replenishment_source_sql(period, ("prev_date",))
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                with flow_current as (
                    select {flow_columns} from {current_source} scoped
                    where cur_date = %(snapshot_date)s and trim(seller_sku_adj) not in ('', '-')
                ), flow_previous as (
                    select {flow_columns} from {previous_source} scoped
                    where cur_date = %(prev_date)s and trim(seller_sku_adj) not in ('', '-')
                )
                select *
                from (
                    select /*+ NO_MERGE(c) NO_MERGE(p) */
                        coalesce(c.country_category, p.country_category) as country_category,
                        coalesce(c.seller_name_new, p.seller_name_new) as seller_name_new,
                        coalesce(c.seller_sku_adj, p.seller_sku_adj) as seller_sku_adj,
                        coalesce(c.max_sku, p.max_sku) as max_sku,
                        case when p.seller_sku_adj is null then null else {prev_level_expr} end as prev_level,
                        case when p.seller_sku_adj is null then null else {prev_level_sort_expr} end as prev_level_sort,
                        {cur_level_expr} as cur_level,
                        {cur_level_sort_expr} as cur_level_sort,
                        p.replenish_qty as prev_replenish_qty,
                        c.replenish_qty as cur_replenish_qty,
                        p.replenish_cost as prev_replenish_cost,
                        c.replenish_cost as cur_replenish_cost,
                        p.inventory_support_days as prev_inventory_support_days,
                        c.inventory_support_days as cur_inventory_support_days,
                        p.support_inventory_qty as prev_support_inventory_qty,
                        c.support_inventory_qty as cur_support_inventory_qty,
                        p.available_total as prev_available_total,
                        c.available_total as cur_available_total,
                        p.stock_up_num as prev_stock_up_num,
                        c.stock_up_num as cur_stock_up_num,
                        p.local_quantity as prev_local_quantity,
                        c.local_quantity as cur_local_quantity,
                        p.sc_quantity_purchase_plan as prev_purchase_plan_quantity,
                        c.sc_quantity_purchase_plan as cur_purchase_plan_quantity,
                        p.daily_avg_sales as prev_daily_avg_sales,
                        c.daily_avg_sales as cur_daily_avg_sales,
                        p.final_sales_30d as prev_sales_30d,
                        c.final_sales_30d as cur_sales_30d,
                        case when p.seller_sku_adj is null then null else {prev_category_expr} end as prev_category,
                        {cur_category_expr} as cur_category
                    from flow_current c
                    left join flow_previous p
                           on p.cur_date = %(prev_date)s
                          and c.country_category = p.country_category
                          and c.seller_name_new = p.seller_name_new
                          and c.seller_sku_adj = p.seller_sku_adj
                    where c.cur_date = %(snapshot_date)s
                    union all
                    select /*+ NO_MERGE(c) NO_MERGE(p) */
                        p.country_category,
                        p.seller_name_new,
                        p.seller_sku_adj,
                        p.max_sku,
                        {prev_level_expr} as prev_level,
                        {prev_level_sort_expr} as prev_level_sort,
                        null as cur_level,
                        null as cur_level_sort,
                        p.replenish_qty as prev_replenish_qty,
                        null as cur_replenish_qty,
                        p.replenish_cost as prev_replenish_cost,
                        null as cur_replenish_cost,
                        p.inventory_support_days as prev_inventory_support_days,
                        null as cur_inventory_support_days,
                        p.support_inventory_qty as prev_support_inventory_qty,
                        null as cur_support_inventory_qty,
                        p.available_total as prev_available_total,
                        null as cur_available_total,
                        p.stock_up_num as prev_stock_up_num,
                        null as cur_stock_up_num,
                        p.local_quantity as prev_local_quantity,
                        null as cur_local_quantity,
                        p.sc_quantity_purchase_plan as prev_purchase_plan_quantity,
                        null as cur_purchase_plan_quantity,
                        p.daily_avg_sales as prev_daily_avg_sales,
                        null as cur_daily_avg_sales,
                        p.final_sales_30d as prev_sales_30d,
                        null as cur_sales_30d,
                        {prev_category_expr} as prev_category,
                        null as cur_category
                    from flow_previous p
                    left join flow_current c
                           on c.cur_date = %(snapshot_date)s
                          and c.country_category = p.country_category
                          and c.seller_name_new = p.seller_name_new
                          and c.seller_sku_adj = p.seller_sku_adj
                    where p.cur_date = %(prev_date)s
                      and c.seller_sku_adj is null
                ) flow
                where {filters}
                order by coalesce(cur_level_sort, prev_level_sort, 99), seller_sku_adj
                """,
                query_params,
            )
            rows = cursor.fetchall()
        return rows

    def _level_flow_filters(
        self,
        selected_date: date,
        prev_date: date,
        category: str,
        site: str,
        store: str,
        keyword: str,
    ) -> tuple[str, dict[str, Any]]:
        clauses = ["1 = 1"]
        params: dict[str, Any] = {"snapshot_date": selected_date, "prev_date": prev_date}
        if category and category != "all":
            clauses.append(
                "(coalesce(cur_category, %(uncategorized)s) = %(category)s "
                "or coalesce(prev_category, %(uncategorized)s) = %(category)s)"
            )
            params["category"] = category
            params["uncategorized"] = "\u672a\u5206\u7c7b"
        if site and site != "all":
            clauses.append("country_category = %(site)s")
            params["site"] = site
        if store and store != "all":
            clauses.append("seller_name_new = %(store)s")
            params["store"] = store
        if keyword:
            clauses.append(
                "(seller_sku_adj like %(keyword)s or seller_name_new like %(keyword)s "
                "or country_category like %(keyword)s or coalesce(max_sku, '') like %(keyword)s)"
            )
            params["keyword"] = f"%{keyword.strip()}%"
        return " and ".join(clauses), params

    def _build_level_flow_payload(
        self,
        rows: list[dict[str, Any]],
        prev_date: str | None,
        cur_date: str | None,
        target_level: str = FLOW_ALL,
        target_flow_type: str = FLOW_ALL,
        target_category: str = FLOW_ALL,
    ) -> dict[str, Any]:
        level_map: dict[str, dict[str, Any]] = {}
        link_map: dict[tuple[str, str], dict[str, Any]] = {}
        items: list[dict[str, Any]] = []
        summary = {
            "sku_count": 0,
            "new_count": 0,
            "in_count": 0,
            "out_count": 0,
            "exit_count": 0,
            "stay_count": 0,
            "replenish_qty_delta": 0.0,
            "replenish_cost_delta": 0.0,
        }
        for row in rows:
            prev_level = row.get("prev_level") or FLOW_ENTRY_LABEL
            cur_level = row.get("cur_level") or FLOW_ENTRY_LABEL
            prev_sort = to_int(row.get("prev_level_sort")) if row.get("prev_level_sort") is not None else 99
            cur_sort = to_int(row.get("cur_level_sort")) if row.get("cur_level_sort") is not None else 99
            flow_type = self._classify_flow_type(row, target_level, target_category)
            if target_level != FLOW_ALL and not self._row_matches_level(row, target_level, target_category):
                continue
            if target_flow_type != FLOW_ALL and flow_type != target_flow_type:
                continue
            self._accumulate_level_change(level_map, row, target_category)
            link_key = (f"\u6628\u5929{prev_level}", f"\u4eca\u5929{cur_level}")
            link = link_map.setdefault(
                link_key,
                {
                    "source": link_key[0],
                    "target": link_key[1],
                    "value": 0,
                    "replenish_qty": 0.0,
                    "replenish_cost": 0.0,
                },
            )
            link["value"] += 1
            link["replenish_qty"] += to_float(row.get("cur_replenish_qty"))
            link["replenish_cost"] += to_float(row.get("cur_replenish_cost"))
            cur_qty = to_float(row.get("cur_replenish_qty"))
            prev_qty = to_float(row.get("prev_replenish_qty"))
            cur_cost = to_float(row.get("cur_replenish_cost"))
            prev_cost = to_float(row.get("prev_replenish_cost"))
            summary["sku_count"] += 1
            summary["replenish_qty_delta"] += cur_qty - prev_qty
            summary["replenish_cost_delta"] += cur_cost - prev_cost
            if flow_type == FLOW_NEW:
                summary["new_count"] += 1
            elif flow_type == FLOW_IN:
                summary["in_count"] += 1
            elif flow_type == FLOW_OUT:
                summary["out_count"] += 1
            elif flow_type == FLOW_EXIT:
                summary["exit_count"] += 1
            elif flow_type == FLOW_STAY:
                summary["stay_count"] += 1
            items.append(self._serialize_flow_item(row, flow_type, self._flow_reason(row), prev_sort, cur_sort))
        nodes = sorted(
            {name for link in link_map.values() for name in (link["source"], link["target"])},
            key=self._sankey_node_sort_key,
        )
        links = sorted(
            link_map.values(),
            key=lambda link: (self._sankey_node_sort_key(link["source"]), self._sankey_node_sort_key(link["target"])),
        )
        return {
            "dates": {"prev_date": prev_date, "cur_date": cur_date},
            "target": {"level": target_level, "flow_type": target_flow_type, "category": target_category},
            "summary": {
                **summary,
                "replenish_qty_delta": round(summary["replenish_qty_delta"], 2),
                "replenish_cost_delta": round(summary["replenish_cost_delta"], 2),
            },
            "level_changes": sorted(level_map.values(), key=lambda item: item["sort"]),
            "sankey": {
                "nodes": [{"name": name, "depth": self._sankey_node_depth(name)} for name in nodes],
                "links": [
                    {
                        **link,
                        "replenish_qty": round(link["replenish_qty"], 2),
                        "replenish_cost": round(link["replenish_cost"], 2),
                    }
                    for link in links
                ],
            },
            "items": items,
        }

    def _sankey_node_sort_key(self, name: str) -> tuple[int, int, str]:
        raw_name = name or ""
        side = 1
        level = raw_name
        if raw_name.startswith("\u6628\u5929"):
            side = 0
            level = raw_name[2:]
        elif raw_name.startswith("\u4eca\u5929"):
            side = 1
            level = raw_name[2:]
        return side, FLOW_LEVEL_ORDER.get(level, 90), raw_name

    def _sankey_node_depth(self, name: str) -> int:
        return 0 if (name or "").startswith("\u6628\u5929") else 1

    def _category_matches(self, value: Any, target_category: str = FLOW_ALL) -> bool:
        if not target_category or target_category == FLOW_ALL:
            return True
        return (value or "未分类") == target_category

    def _accumulate_level_change(
        self,
        level_map: dict[str, dict[str, Any]],
        row: dict[str, Any],
        target_category: str = FLOW_ALL,
    ) -> None:
        prev_level = row.get("prev_level")
        cur_level = row.get("cur_level")
        prev_category_match = self._category_matches(row.get("prev_category"), target_category)
        cur_category_match = self._category_matches(row.get("cur_category"), target_category)
        if cur_level and cur_category_match:
            current = level_map.setdefault(
                cur_level,
                {
                    "level": cur_level,
                    "sort": to_int(row.get("cur_level_sort")),
                    "prev_count": 0,
                    "cur_count": 0,
                    "delta_count": 0,
                    "new_count": 0,
                    "in_count": 0,
                    "out_count": 0,
                    "exit_count": 0,
                    "stay_count": 0,
                },
            )
            current["cur_count"] += 1
            if prev_level in REPLENISHMENT_PASSIVE_LEVELS and cur_level in REPLENISHMENT_ACTIVE_LEVELS:
                current["new_count"] += 1
            elif prev_level == cur_level and prev_category_match:
                current["stay_count"] += 1
            else:
                current["in_count"] += 1
        if prev_level and prev_category_match:
            previous = level_map.setdefault(
                prev_level,
                {
                    "level": prev_level,
                    "sort": to_int(row.get("prev_level_sort")),
                    "prev_count": 0,
                    "cur_count": 0,
                    "delta_count": 0,
                    "new_count": 0,
                    "in_count": 0,
                    "out_count": 0,
                    "exit_count": 0,
                    "stay_count": 0,
                },
            )
            previous["prev_count"] += 1
            if prev_level in REPLENISHMENT_ACTIVE_LEVELS and cur_level in REPLENISHMENT_PASSIVE_LEVELS:
                previous["exit_count"] += 1
            elif cur_level != prev_level or not cur_category_match:
                previous["out_count"] += 1
        for item in level_map.values():
            item["delta_count"] = item["cur_count"] - item["prev_count"]

    def _classify_flow_type(
        self,
        row: dict[str, Any],
        target_level: str = FLOW_ALL,
        target_category: str = FLOW_ALL,
    ) -> str:
        prev_level = row.get("prev_level")
        cur_level = row.get("cur_level")
        prev_category_match = self._category_matches(row.get("prev_category"), target_category)
        cur_category_match = self._category_matches(row.get("cur_category"), target_category)
        if target_level != FLOW_ALL:
            cur_match = cur_level == target_level and cur_category_match
            prev_match = prev_level == target_level and prev_category_match
            if cur_match and prev_level in REPLENISHMENT_PASSIVE_LEVELS and cur_level in REPLENISHMENT_ACTIVE_LEVELS:
                return FLOW_NEW
            if cur_match and not prev_match:
                return FLOW_IN
            if prev_match and prev_level in REPLENISHMENT_ACTIVE_LEVELS and cur_level in REPLENISHMENT_PASSIVE_LEVELS:
                return FLOW_EXIT
            if prev_match and not cur_match:
                return FLOW_OUT
            if cur_match and prev_match:
                return FLOW_STAY
            return FLOW_STAY
        if prev_level in REPLENISHMENT_PASSIVE_LEVELS and cur_level in REPLENISHMENT_ACTIVE_LEVELS:
            return FLOW_NEW
        if not prev_level and cur_level:
            return FLOW_IN
        if prev_level in REPLENISHMENT_ACTIVE_LEVELS and cur_level in REPLENISHMENT_PASSIVE_LEVELS:
            return FLOW_EXIT
        if prev_level and not cur_level:
            return FLOW_OUT
        if prev_level == cur_level:
            return FLOW_STAY
        if row.get("cur_level_sort") is not None and row.get("prev_level_sort") is not None:
            return FLOW_IN if to_int(row.get("cur_level_sort")) < to_int(row.get("prev_level_sort")) else FLOW_OUT
        return FLOW_IN

    def _row_matches_level(self, row: dict[str, Any], level: str, target_category: str = FLOW_ALL) -> bool:
        return (
            (row.get("cur_level") == level and self._category_matches(row.get("cur_category"), target_category))
            or (row.get("prev_level") == level and self._category_matches(row.get("prev_category"), target_category))
        )

    def _flow_reason(self, row: dict[str, Any]) -> str:
        if not row.get("prev_level"):
            return "\u8fdb\u5165\u8865\u8d27\u6c60"
        if not row.get("cur_level"):
            return "\u9000\u51fa\u8865\u8d27\u6c60"
        if row.get("prev_level") in REPLENISHMENT_PASSIVE_LEVELS and row.get("cur_level") in REPLENISHMENT_ACTIVE_LEVELS:
            return "\u8f6c\u5165\u8865\u8d27\u8ba1\u7b97"
        if row.get("prev_level") in REPLENISHMENT_ACTIVE_LEVELS and row.get("cur_level") in REPLENISHMENT_PASSIVE_LEVELS:
            return "\u8f6c\u5165\u57fa\u7840\u6c60"
        support_delta = to_float(row.get("cur_support_inventory_qty")) - to_float(row.get("prev_support_inventory_qty"))
        if support_delta > 0:
            return "\u5e93\u5b58\u589e\u52a0"
        if support_delta < 0:
            return "\u5e93\u5b58\u51cf\u5c11"
        if row.get("cur_daily_avg_sales") is None or row.get("prev_daily_avg_sales") is None:
            return "两期补货日销无法比较"
        sales_delta = to_float(row["cur_daily_avg_sales"]) - to_float(row["prev_daily_avg_sales"])
        if sales_delta > 0:
            return "\u65e5\u9500\u4e0a\u5347"
        if sales_delta < 0:
            return "\u65e5\u9500\u4e0b\u964d"
        return "\u5c42\u7ea7\u9608\u503c\u53d8\u5316"

    def _serialize_flow_item(
        self,
        row: dict[str, Any],
        flow_type: str,
        reason: str,
        prev_sort: int,
        cur_sort: int,
    ) -> dict[str, Any]:
        return {
            "country": row.get("country_category"),
            "store": row.get("seller_name_new"),
            "msku": row.get("seller_sku_adj"),
            "sku": row.get("max_sku"),
            "prev_level": row.get("prev_level") or FLOW_ENTRY_LABEL,
            "cur_level": row.get("cur_level") or FLOW_ENTRY_LABEL,
            "prev_level_sort": prev_sort,
            "cur_level_sort": cur_sort,
            "flow_type": flow_type,
            "reason": reason,
            "prev_support_days": round(to_float(row.get("prev_inventory_support_days")), 2),
            "cur_support_days": round(to_float(row.get("cur_inventory_support_days")), 2),
            "prev_replenish_qty": round(to_float(row.get("prev_replenish_qty")), 2),
            "cur_replenish_qty": round(to_float(row.get("cur_replenish_qty")), 2),
            "prev_replenish_cost": round(to_float(row.get("prev_replenish_cost")), 2),
            "cur_replenish_cost": round(to_float(row.get("cur_replenish_cost")), 2),
            "prev_support_inventory_qty": round(to_float(row.get("prev_support_inventory_qty")), 2),
            "cur_support_inventory_qty": round(to_float(row.get("cur_support_inventory_qty")), 2),
            "prev_daily_sales": _daily_value(row.get("prev_daily_avg_sales")),
            "cur_daily_sales": _daily_value(row.get("cur_daily_avg_sales")),
            "prev_category": row.get("prev_category"),
            "cur_category": row.get("cur_category"),
        }

    def _items(
        self,
        conn,
        filters: str,
        params: dict[str, Any],
        sort_field: str,
        sort_dir: str,
        page: int,
        page_size: int,
        period_metrics: dict[str, str] | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        period_metrics = period_metrics or self._product_category_metric_sql(30)
        source = self._role_source(params, int(period_metrics["period_days"]))
        regular_fields = params.get("regular_fields", False)
        regular_projection = ("r.regular_route, r.regular_reason, r.regular_rule_version, r.sales_status,"
                              if regular_fields else "")
        if params.get("regular_detail_available"):
            regular_projection += " r.regular_detail,"
        regular_projection += "".join(f" r.{name}," for name in DECISION_COLUMNS
                                      if name in params.get("decision_columns", ()))
        amounts = self._snapshot_amounts(regular_fields, detail=True)
        display_level_expr, display_level_sort_expr = self._snapshot_levels(regular_fields)
        display_replenish_qty_expr = amounts["replenish_qty"]
        calculated_replenish_qty_expr = self._calculated_replenish_qty_expr()
        display_replenish_box_qty_expr = amounts["replenish_box_qty"]
        display_replenish_cost_expr = amounts["replenish_cost"]
        display_product_daily_sales_expr = self._display_product_daily_sales_expr(period_metrics, "r")
        display_block_reason_expr = self._display_block_reason_expr("r")
        display_asin_merge_reason_expr = self._display_asin_merge_reason_expr("r")
        if regular_fields:
            # A missing role or eligible month is not necessarily sufficient inventory.
            display_block_reason_expr = (
                "case when r.regular_rule_version is not null or r.replenish_block_reason is not null then r.replenish_block_reason "
                f"else {display_block_reason_expr} end"
            )
            display_asin_merge_reason_expr = (
                "case when r.regular_rule_version is not null then r.asin_merge_reason "
                f"else {display_asin_merge_reason_expr} end"
            )
        display_support_days_expr = self._display_support_days_expr("r")
        sort_map = {
            "level": display_level_sort_expr,
            "country": "country_category",
            "site": "country_category",
            "store": "seller_name_new",
            "msku": "seller_sku_adj",
            "sku": "max_sku",
            "support_days": display_support_days_expr,
            "daily_sales": "daily_avg_sales",
            "category_daily_sales_30d": display_product_daily_sales_expr,
            "profit_rate_30d": period_metrics["margin_col"],
            "available_total": "available_total",
            "afn_fulfillable_quantity": "afn_fulfillable_quantity",
            "oversea_valid_quantity": "oversea_valid_quantity",
            "oversea_shipping_quantity": "oversea_shipping_quantity",
            "stock_up_num": "stock_up_num",
            "local_quantity": "local_quantity",
            "replenish_qty": display_replenish_qty_expr,
            "replenish_cost": display_replenish_cost_expr,
            "cost": display_replenish_cost_expr,
            "sales_30d": "final_sales_30d",
            "need_qty": "replenish_need_qty",
            "box_qty": display_replenish_box_qty_expr,
            "follow_status": "fllow_flag",
            "followed_status": "followed_flag",
            "followed_by_count": "followed_by_count",
            "followed_by_links": "followed_by_links",
            "follow_origin_link": "follow_origin_link",
            "listing_tags": "global_tags",
            "replenish_block_reason": display_block_reason_expr,
            "asin_merge_status": "asin_merge_flag",
            "asin_merge_target": "asin_merge_target",
            "asin_merge_reason": display_asin_merge_reason_expr,
            "category": period_metrics["category_expr"],
            "margin_range": period_metrics["margin_range_expr"],
        }
        sort_column = sort_map.get(sort_field or "", "support_replenish_level_sort")
        direction = "desc" if str(sort_dir or "").lower() == "desc" else "asc"
        order_by = _sku_order(sort_column, direction,
                              regular_level_sort=display_level_sort_expr if regular_fields else None)
        safe_page_size = _page_size(page_size)
        query_params = self._with_display_level_params(params)
        with conn.cursor() as cursor:
            cursor.execute(f"select count(*) as total from {source} role_rows where {filters}", params)
            total = to_int((cursor.fetchone() or {}).get("total"))
            limit = safe_page_size or total
            safe_page = max(1, min(int(page or 1), math.ceil(total / limit))) if limit else 1
            query_params.update({"limit": limit, "offset": (safe_page - 1) * limit})
            cursor.execute(
                f"""
                select
                    cur_date,
                    {display_level_expr} as support_replenish_level,
                    {display_level_sort_expr} as support_replenish_level_sort,
                    country_category,
                    seller_name_new,
                    seller_sku_adj,
                    max_sku,
                    daily_avg_sales,
                    max_cg_price, max_cg_transport_costs, max_cg_box_pcs,
                    {regular_projection}
                    {display_product_daily_sales_expr} as category_daily_sales_30d,
                    {period_metrics["margin_col"]} as pprofit_ratio_30d,
                    {display_support_days_expr} as inventory_support_days,
                    effective_purchase_lead_days,
                    purchase_lead_status,
                    arrival_inventory_support_days,
                    arrival_inventory_qty,
                    lead_time_demand_qty,
                    lead_time_stockout_flag,
                    lead_time_stockout_days,
                    support_inventory_qty,
                    available_total,
                    afn_fulfillable_quantity,
                    oversea_valid_quantity,
                    oversea_shipping_quantity,
                    stock_up_num,
                    local_quantity,
                    sc_quantity_purchase_plan,
                    final_sales_30d,
                    replenish_need_qty,
                    {calculated_replenish_qty_expr} as calculated_replenish_qty,
                    supplier_moq,
                    moq_shortfall_qty,
                    moq_status,
                    {display_replenish_qty_expr} as replenish_qty,
                    {display_replenish_box_qty_expr} as replenish_box_qty,
                    {display_replenish_cost_expr} as replenish_cost,
                    fllow_flag,
                    followed_flag,
                    followed_by_count,
                    followed_by_links,
                    follow_origin_link,
                    global_tags,
                    {display_block_reason_expr} as replenish_block_reason,
                    asin_merge_flag,
                    asin_merge_target,
                    {display_asin_merge_reason_expr} as asin_merge_reason,
                    {period_metrics["category_expr"]} as abcd_category,
                    {period_metrics["margin_range_expr"]} as gp_margin_range
                from {source} r
                where {filters}
                order by {order_by}
                limit %(limit)s offset %(offset)s
                """,
                query_params,
            )
            rows = cursor.fetchall()
            self._attach_country_summaries(cursor, rows)
        return [self._serialize_item(row) for row in rows], total

    def _export_items(
        self,
        conn,
        filters: str,
        params: dict[str, Any],
        sort_field: str,
        sort_dir: str,
        columns: list[str] | None = None,
        period_metrics: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        period_metrics = period_metrics or self._product_category_metric_sql(30)
        sort_map = {
            "level": "support_replenish_level_sort",
            "country": "country_category",
            "site": "country_category",
            "store": "seller_name_new",
            "msku": "seller_sku_adj",
            "sku": "max_sku",
            "support_days": "inventory_support_days",
            "daily_sales": "daily_avg_sales",
            "category_daily_sales_30d": period_metrics["daily_sales_expr"],
            "profit_rate_30d": period_metrics["margin_col"],
            "available_total": "available_total",
            "afn_fulfillable_quantity": "afn_fulfillable_quantity",
            "oversea_valid_quantity": "oversea_valid_quantity",
            "oversea_shipping_quantity": "oversea_shipping_quantity",
            "stock_up_num": "stock_up_num",
            "local_quantity": "local_quantity",
            "replenish_qty": "replenish_qty",
            "replenish_cost": "replenish_cost",
            "cost": "replenish_cost",
            "sales_30d": "final_sales_30d",
            "need_qty": "replenish_need_qty",
            "box_qty": "replenish_box_qty",
            "follow_status": "fllow_flag",
            "followed_status": "followed_flag",
            "followed_by_count": "followed_by_count",
            "followed_by_links": "followed_by_links",
            "replenish_block_reason": "replenish_block_reason",
            "asin_merge_status": "asin_merge_flag",
            "asin_merge_target": "asin_merge_target",
            "asin_merge_reason": "asin_merge_reason",
            "category": period_metrics["category_expr"],
            "margin_range": period_metrics["margin_range_expr"],
        }
        sort_column = sort_map.get(sort_field or "", "support_replenish_level_sort")
        direction = "desc" if str(sort_dir or "").lower() == "desc" else "asc"
        export_columns = columns or [col["name"] for col in self._export_columns(conn)]
        amounts = self._snapshot_amounts("regular_rule_version" in export_columns, detail=True)
        display_level, display_sort = self._snapshot_levels(params.get("regular_fields", False))
        order_by = _sku_order(sort_column, direction,
                              regular_level_sort=display_sort if params.get("regular_fields") else None)
        display_columns = {**amounts, "support_replenish_level": display_level,
                           "support_replenish_level_sort": display_sort}
        select_columns = ",\n                    ".join(
            self._export_select_expression(column, period_metrics, display_columns) for column in export_columns
        )
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                select
                    {select_columns}
                from {self._role_source(params, int(period_metrics['period_days']))} role_rows
                where {filters}
                order by {order_by}
                """,
                params,
            )
            rows = cursor.fetchall()
        for row in rows:
            if "fllow_flag" in row:
                row["fllow_flag"] = format_follow_status(row.get("fllow_flag"))
            if "followed_flag" in row:
                row["followed_flag"] = format_yes_no_status(row.get("followed_flag"))
            if "asin_merge_flag" in row:
                row["asin_merge_flag"] = format_yes_no_status(row.get("asin_merge_flag"))
            if "moq_status" in row:
                row["moq_status"] = format_moq_status(row.get("moq_status"))
        return rows

    def _export_select_expression(
        self, column: str, period_metrics: dict[str, str], amounts: dict[str, str] | None = None,
    ) -> str:
        if column == "regular_detail":
            return "case when regular_route in ('B', 'C') then regular_detail end as regular_detail"
        if column == "role_daily_sales":
            return f"{period_metrics['daily_sales_expr']} as role_daily_sales"
        if column == "role_margin_rate":
            return f"{period_metrics['margin_col']} as role_margin_rate"
        if column == "abcd_category":
            return f"{period_metrics['category_expr']} as {self._quote_identifier(column)}"
        if column == "gp_margin_range":
            return f"{period_metrics['margin_range_expr']} as {self._quote_identifier(column)}"
        display_columns = {
            "support_replenish_level": self._display_level_expr(),
            "support_replenish_level_sort": self._display_level_sort_expr(),
            "calculated_replenish_qty": self._calculated_replenish_qty_expr(),
            **(amounts or self._snapshot_amounts(False, detail=True)),
        }
        if column in display_columns:
            return f"{display_columns[column]} as {self._quote_identifier(column)}"
        return self._quote_identifier(column)

    def _export_columns(self, conn) -> list[dict[str, str]]:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                select
                    column_name as column_name,
                    column_comment as column_comment
                from information_schema.columns
                where table_schema = %(database)s
                  and table_name = 'dashboard_pur_plan_replenish_data'
                order by ordinal_position
                """,
                {"database": self.database},
            )
            rows = cursor.fetchall()
        return [
            {
                "name": row.get("column_name"),
                "label": REPLENISHMENT_EXPORT_LABEL_OVERRIDES.get(row.get("column_name"))
                or row.get("column_comment")
                or REPLENISHMENT_COLUMN_LABELS.get(row.get("column_name"), row.get("column_name")),
            }
            for row in rows
            if row.get("column_name") and row.get("column_name") not in REPLENISHMENT_EXPORT_EXCLUDED_COLUMNS
        ]

    def _quote_identifier(self, value: str) -> str:
        return "`" + value.replace("`", "``") + "`"

    def _attach_low_margin_reviews(self, conn, rows: list[dict[str, Any]], period: int) -> None:
        # One query per bounded key batch, never one query per exported row.
        candidates = [row for row in rows if row.get("abcd_category") in {"瘦狗产品", "问题产品"}
                      and row.get("role_daily_sales") is not None
                      and row.get("role_margin_rate") is not None
                      and row["role_daily_sales"] > 1 and row["role_margin_rate"] < Decimal("0.05")]
        countries: dict[tuple, list[dict[str, Any]]] = {}
        for offset in range(0, len(candidates), 200):
            params: dict[str, Any] = {"period": period}
            predicates = []
            for index, row in enumerate(candidates[offset:offset + 200]):
                fields = (("snapshot_date", "cur_date"), ("country_category", "country_category"),
                          ("seller_name_new", "seller_name_new"), ("seller_sku_adj", "seller_sku_adj"))
                predicates.append("(" + " and ".join(f"{column} = %({column}_{index})s" for column, _ in fields) + ")")
                params.update({f"{column}_{index}": row.get(field) for column, field in fields})
            with conn.cursor() as cursor:
                cursor.execute(f"""select snapshot_date, period_days, country_category, country,
                    seller_name_new, seller_sku_adj, sales_qty, sales_amount, order_gross_profit
                    from dashboard_replenishment_country_metrics
                    where period_days = %(period)s and ({' or '.join(predicates)})""", params)
                for item in cursor.fetchall():
                    countries.setdefault(country_key(item, "snapshot_date"), []).append(item)
        for row in rows:
            review = low_margin_review(row, countries.get(country_key(row, "cur_date"), []), period)
            row["low_margin_review_status"] = review.pop("status")
            row.update(review)

    def _attach_country_summaries(self, cursor, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        params: dict[str, Any] = {}
        predicates: list[str] = []
        # A whole dated aggregation is cheaper than thousands of OR predicates.
        full_date = len(rows) > MAX_PAGE_SIZE
        if full_date:
            params["snapshot_date"] = rows[0]["cur_date"]
            predicates.append("snapshot_date = %(snapshot_date)s")
        for index, row in enumerate(() if full_date else rows):
            params[f"snapshot_date_{index}"] = row.get("cur_date")
            params[f"country_category_{index}"] = row.get("country_category")
            params[f"seller_name_new_{index}"] = row.get("seller_name_new")
            params[f"seller_sku_adj_{index}"] = row.get("seller_sku_adj")
            predicates.append(
                "("
                f"snapshot_date = %(snapshot_date_{index})s "
                f"and country_category = %(country_category_{index})s "
                f"and seller_name_new = %(seller_name_new_{index})s "
                f"and seller_sku_adj = %(seller_sku_adj_{index})s"
                ")"
            )
        cursor.execute(
            f"""
            select
                snapshot_date,
                country_category,
                seller_name_new,
                seller_sku_adj,
                count(*) as country_count,
                substring_index(
                    group_concat(
                        concat(country, ' ', cast(round(sales_qty, 0) as char))
                        order by sales_qty desc, country
                        separator ' | '
                    ),
                    ' | ',
                    1
                ) as top_countries
            from dashboard_replenishment_country_metrics
            where period_days = 30
              and ({' or '.join(predicates)})
            group by snapshot_date, country_category, seller_name_new, seller_sku_adj
            """,
            params,
        )
        summary_map = {
            (
                row.get("snapshot_date"),
                row.get("country_category"),
                row.get("seller_name_new"),
                row.get("seller_sku_adj"),
            ): row
            for row in cursor.fetchall()
        }
        for row in rows:
            summary = summary_map.get(
                (
                    row.get("cur_date"),
                    row.get("country_category"),
                    row.get("seller_name_new"),
                    row.get("seller_sku_adj"),
                ),
                {},
            )
            row["country_count"] = summary.get("country_count")
            row["top_countries"] = summary.get("top_countries")

    def _normalize_product_category_period_days(self, value: int | str | None) -> int:
        return normalize_role_period(value)

    def _product_category_metric_sql(self, period_days: int) -> dict[str, str]:
        safe_period_days = self._normalize_product_category_period_days(period_days)
        daily_sales_expr = f"role_daily_sales_{safe_period_days}d"
        margin_col = f"role_margin_rate_{safe_period_days}d"
        category_expr = role_case(daily_sales_expr, margin_col)
        margin_range_expr = f"""
            case
                when {margin_col} is null then '数据不足'
                when {margin_col} >= 0.15 then '>=15%%'
                when {margin_col} >= 0.10 then '10%%-15%%'
                when {margin_col} >= 0.05 then '5%%-10%%'
                when {margin_col} >= 0 then '0%%-5%%'
                else '<0%%'
            end
        """.strip()
        return {
            "period_days": str(safe_period_days),
            "daily_sales_expr": daily_sales_expr,
            "margin_col": margin_col,
            "category_expr": category_expr,
            "margin_range_expr": margin_range_expr,
        }

    def _normalize_country_period_days(self, value: int | str | None) -> int:
        try:
            period_days = int(value or 30)
        except (TypeError, ValueError):
            period_days = 30
        return period_days if period_days in COUNTRY_METRIC_PERIODS else 30

    def _serialize_country_metric(self, row: dict[str, Any]) -> dict[str, Any]:
        margin_prices = [
            {
                "target": target,
                "label": f"{target}\u6bdb\u5229",
                "price": round(to_float(row.get(f"margin_price_{target}")), 4),
            }
            for target in MARGIN_PRICE_TARGETS
            if row.get(f"margin_price_{target}") is not None
        ]
        return {
            "country": row.get("country") or "-",
            "local_sku_list": row.get("local_sku_list") or "",
            "listing_price": round(to_float(row.get("listing_price")), 4),
            "margin_price_35": round(to_float(row.get("margin_price_35")), 4),
            "margin_price_30": round(to_float(row.get("margin_price_30")), 4),
            "margin_price_25": round(to_float(row.get("margin_price_25")), 4),
            "margin_price_20": round(to_float(row.get("margin_price_20")), 4),
            "margin_price_15": round(to_float(row.get("margin_price_15")), 4),
            "margin_price_10": round(to_float(row.get("margin_price_10")), 4),
            "margin_price_5": round(to_float(row.get("margin_price_5")), 4),
            "margin_price_0": round(to_float(row.get("margin_price_0")), 4),
            "margin_prices": margin_prices,
            "sales_qty": round(to_float(row.get("sales_qty")), 2),
            "natural_daily_sales": round(to_float(row.get("natural_daily_sales")), 4),
            "salable_days": to_int(row.get("salable_days")),
            "salable_daily_sales": round(to_float(row.get("salable_daily_sales")), 4),
            "sales_amount": round(to_float(row.get("sales_amount")), 2),
            "order_gross_profit": round(to_float(row.get("order_gross_profit")), 2),
            "order_gross_margin": round(to_float(row.get("order_gross_margin")), 6),
            "avg_ranking": round(to_float(row.get("avg_ranking")), 2),
            "best_ranking": round(to_float(row.get("best_ranking")), 2),
            "worst_ranking": round(to_float(row.get("worst_ranking")), 2),
            "sessions_total": round(to_float(row.get("sessions_total")), 2),
            "conversion_rate": round(to_float(row.get("conversion_rate")), 6),
            "ad_spend": round(to_float(row.get("ad_spend")), 2),
            "ad_orders": round(to_float(row.get("ad_orders")), 2),
            "ad_sales": round(to_float(row.get("ad_sales")), 2),
            "ad_clicks": round(to_float(row.get("ad_clicks")), 2),
            "ad_impressions": round(to_float(row.get("ad_impressions")), 2),
            "acos": round(to_float(row.get("acos")), 6),
            "ctr": round(to_float(row.get("ctr")), 6),
        }

    def _country_summary(self, row: dict[str, Any]) -> dict[str, Any]:
        parts = [part.strip() for part in str(row.get("top_countries") or "").split("|") if part.strip()]
        return {
            "country_count": to_int(row.get("country_count")),
            "top_countries": " | ".join(parts[:3]),
        }

    def _serialize_item(self, row: dict[str, Any]) -> dict[str, Any]:
        detail = _regular_detail(row.get("regular_detail")) if row.get("regular_rule_version") else None
        decision_stock, stock_source = _decision_stock(row, detail)
        return {
            "cur_date": format_day(row.get("cur_date")),
            "level": row.get("support_replenish_level"),
            "level_sort": to_int(row.get("support_replenish_level_sort")),
            "country": row.get("country_category"),
            "store": row.get("seller_name_new"),
            "msku": row.get("seller_sku_adj"),
            "sku": row.get("max_sku"),
            "daily_sales": _daily_value(row.get("daily_avg_sales")),
            "regular_route": row.get("regular_route"),
            "regular_reason": row.get("regular_reason"),
            "regular_rule_version": row.get("regular_rule_version"),
            "regular_detail": detail,
            **{key: float(row[key]) if row.get(key) is not None else None
               for key in (*DECISION_COLUMNS, "max_cg_price", "max_cg_transport_costs", "max_cg_box_pcs")},
            "decision_stock_qty": decision_stock,
            "decision_stock_source": stock_source,
            "group_support_inventory_qty": decision_stock if row.get("asin_merge_flag") == 1 else None,
            "sales_status": row.get("sales_status"),
            "category_daily_sales_30d": round(to_float(row["category_daily_sales_30d"]), 4) if row.get("category_daily_sales_30d") is not None else None,
            "profit_rate_30d": round(to_float(row["pprofit_ratio_30d"]), 6) if row.get("pprofit_ratio_30d") is not None else None,
            "support_days": (
                round(to_float(row.get("inventory_support_days")), 2)
                if row.get("inventory_support_days") is not None
                else None
            ),
            "effective_purchase_lead_days": (
                round(to_float(row.get("effective_purchase_lead_days")), 2)
                if row.get("effective_purchase_lead_days") is not None
                else None
            ),
            "purchase_lead_status": row.get("purchase_lead_status") or "",
            "arrival_inventory_support_days": (
                round(to_float(row.get("arrival_inventory_support_days")), 2)
                if row.get("arrival_inventory_support_days") is not None
                else None
            ),
            "arrival_inventory_qty": (
                round(to_float(row.get("arrival_inventory_qty")), 2)
                if row.get("arrival_inventory_qty") is not None
                else None
            ),
            "lead_time_demand_qty": (
                round(to_float(row.get("lead_time_demand_qty")), 2)
                if row.get("lead_time_demand_qty") is not None
                else None
            ),
            "lead_time_stockout_flag": to_int(row.get("lead_time_stockout_flag")),
            "lead_time_stockout_days": (
                round(to_float(row.get("lead_time_stockout_days")), 2)
                if row.get("lead_time_stockout_days") is not None
                else None
            ),
            "support_inventory_qty": round(to_float(row.get("support_inventory_qty")), 2),
            "available_total": round(to_float(row.get("available_total")), 2),
            "afn_fulfillable_quantity": (to_int(row["afn_fulfillable_quantity"]) if row.get("afn_fulfillable_quantity") is not None else None),
            "stock_up_num": round(to_float(row.get("stock_up_num")), 2),
            "local_quantity": round(to_float(row.get("local_quantity")), 2),
            "oversea_valid_quantity": (round(to_float(row["oversea_valid_quantity"]), 2) if row.get("oversea_valid_quantity") is not None else None),
            "oversea_shipping_quantity": (round(to_float(row["oversea_shipping_quantity"]), 2) if row.get("oversea_shipping_quantity") is not None else None),
            "purchase_plan_quantity": round(to_float(row.get("sc_quantity_purchase_plan")), 2),
            "sales_30d": round(to_float(row.get("final_sales_30d")), 2),
            "need_qty": round(to_float(row.get("replenish_need_qty")), 2),
            "calculated_replenish_qty": round(to_float(row.get("calculated_replenish_qty")), 2),
            "supplier_moq": round(to_float(row.get("supplier_moq")), 2) if row.get("supplier_moq") is not None else None,
            "moq_shortfall_qty": round(to_float(row.get("moq_shortfall_qty")), 2),
            "moq_status": row.get("moq_status") or "",
            "replenish_qty": round(to_float(row.get("replenish_qty")), 2),
            "box_qty": round(to_float(row.get("replenish_box_qty")), 2),
            "cost": (None if row.get("regular_rule_version") and row.get("replenish_cost") is None
                     else round(to_float(row.get("replenish_cost")), 2)),
            "follow_status": format_follow_status(row.get("fllow_flag")),
            "followed_status": format_yes_no_status(row.get("followed_flag")),
            "followed_by_count": to_int(row.get("followed_by_count")),
            "followed_by_links": row.get("followed_by_links"),
            "follow_origin_link": row.get("follow_origin_link"),
            "listing_tags": row.get("global_tags"),
            "replenish_block_reason": row.get("replenish_block_reason"),
            "asin_merge_status": format_yes_no_status(row.get("asin_merge_flag")),
            "asin_merge_target": row.get("asin_merge_target"),
            "asin_merge_reason": row.get("asin_merge_reason"),
            "country_summary": self._country_summary(row),
            "category": row.get("abcd_category"),
            "margin_range": row.get("gp_margin_range"),
        }

    def _empty_country_metrics(
        self,
        snapshot_date: date | None,
        period_days: int,
        site: str,
        store: str,
        msku: str,
    ) -> dict[str, Any]:
        return {
            "snapshot_date": format_day(snapshot_date),
            "period_days": period_days,
            "period_start": None,
            "period_end": None,
            "parent": {"site": site, "store": store, "msku": msku},
            "summary": {
                "country_count": 0,
                "sales_qty": 0,
                "sales_amount": 0,
                "order_gross_profit": 0,
                "order_gross_margin": 0,
            },
            "items": [],
        }

    def _empty_level_flow(self, prev_date: date | None, cur_date: date | None) -> dict[str, Any]:
        return {
            "dates": {"prev_date": format_day(prev_date), "cur_date": format_day(cur_date)},
            "target": {"level": FLOW_ALL, "flow_type": FLOW_ALL},
            "summary": {
                "sku_count": 0,
                "new_count": 0,
                "in_count": 0,
                "out_count": 0,
                "exit_count": 0,
                "stay_count": 0,
                "replenish_qty_delta": 0,
                "replenish_cost_delta": 0,
            },
            "level_changes": [],
            "sankey": {"nodes": [], "links": []},
            "items": [],
        }

    def _empty_payload(self, page: int, page_size: int) -> dict[str, Any]:
        return {
            "snapshot_date": None,
            "meta": {"dates": [], "sites": [], "stores": [], "levels": []},
            "summary": {},
            "level_summary": [],
            "items": [],
            "total": 0,
            "page": 1,
            "page_size": _page_size(page_size),
            "total_pages": 1,
            "selected_level": "all",
        }


replenishment_service = ReplenishmentDataService()
