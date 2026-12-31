"""Ordinary sales roles and export review for replenishment only.

Country metrics contain the object's own sales, never follow/ASIN compensation.
SQL is shared by readers and ETL; independent sales-role modules are untouched.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re
from typing import Any, Iterable, Mapping

ROLE_LABELS = {101: "明星产品", 102: "潜力产品", 103: "瘦狗产品", 104: "问题产品"}
ROLE_IDS = tuple(ROLE_LABELS)
PASS_ROLES = (101, 102)
MIN_DAILY = 1
HIGH_DAILY = 5
MIN_MARGIN_PERCENT = 15
HIGH_STAR_MARGIN = Decimal("0.20")
LOW_STAR_MARGIN = Decimal("0.25")
MIN_MARGIN = Decimal(MIN_MARGIN_PERCENT) / 100
ROUTE_LABELS = {"C": "近期稳定", "B": "历史优秀"}
ROLE_PERIODS = {7, 14, 30, 90}
REVIEW_COUNTRIES = {
    "欧洲站": ("德国", "法国", "意大利", "西班牙", "荷兰"),
    "英国站": ("英国",),
    "北美站": ("美国",),
}
REVIEW_COLUMNS = (
    {"name": "low_margin_review_note", "label": "低毛利核查说明"},
    {"name": "qualifying_country_metrics", "label": "日均销量＞1件/天且毛利率＞5%的国家"},
)


def normalize_role_period(value: Any) -> int:
    try:
        period = int(value or 30)
    except (ValueError, TypeError):
        period = 30
    return period if period in ROLE_PERIODS else 30


def expression_period(expr: str) -> int:
    match = re.search(r"role_(?:daily_sales|margin_rate)_(\d+)d", expr)
    return normalize_role_period(match[1] if match else 30)


def meets_role(qty, amount, profit, span: int) -> bool:
    """Potential and star qualify. Compare whole totals without rounding daily sales or margin."""
    return qty >= span * MIN_DAILY and amount > 0 and profit * 100 >= amount * MIN_MARGIN_PERCENT


def role_case(daily: str, margin: str) -> str:
    """Own-link roles per DWS 101–104 (overall_sales_role_20261218)."""
    return f"""case
        when ({daily}) is null then null
        when ({daily}) = 0 then '{ROLE_LABELS[104]}'
        when ({margin}) is null then null
        when ({daily}) > {HIGH_DAILY} and ({margin}) >= {HIGH_STAR_MARGIN} then '{ROLE_LABELS[101]}'
        when ({daily}) between {MIN_DAILY} and {HIGH_DAILY} and ({margin}) >= {LOW_STAR_MARGIN} then '{ROLE_LABELS[101]}'
        when ({daily}) >= {MIN_DAILY} and ({margin}) >= {MIN_MARGIN} then '{ROLE_LABELS[102]}'
        when ({daily}) >= {MIN_DAILY} then '{ROLE_LABELS[103]}'
        when ({daily}) > 0 and ({margin}) >= {MIN_MARGIN} then '{ROLE_LABELS[103]}'
        when ({daily}) > 0 then '{ROLE_LABELS[104]}'
        else null end"""


def role_aggregate_sql(period: Any, date_params: Iterable[str] = (), *,
                       snapshot_dates_sql: str | None = None, tracked: bool = False) -> str:
    period = normalize_role_period(period)
    names = tuple(date_params)
    if any(not re.fullmatch(r"[a-z_]+", name) for name in names):
        raise ValueError("invalid snapshot parameter")
    dates = f"and snapshot_date in ({', '.join('%(' + name + ')s' for name in names)})" if names else ""
    if snapshot_dates_sql:
        dates += f" and snapshot_date in ({snapshot_dates_sql})"
    source = "tracking_role_metrics" if tracked else "dashboard_replenishment_country_metrics"
    return f"""select snapshot_date, country_category, seller_name_new, seller_sku_adj,
        sum(sales_qty) / {period}.0 as role_daily_sales_{period}d,
        sum(order_gross_profit) / nullif(sum(sales_amount), 0) as role_margin_rate_{period}d
        from {source}
        where period_days = {period} {dates}
        group by snapshot_date, country_category, seller_name_new, seller_sku_adj"""


def replenishment_source_sql(period: Any, date_params: Iterable[str] = ()) -> str:
    period = normalize_role_period(period)
    daily = f"role_agg.role_daily_sales_{period}d"
    if period == 30:
        # Approved: merged links with an explicit zero-sales snapshot belong to
        # problem products even when no own-country rows exist for this window.
        # Preserve unknown evidence for other links and other selected windows.
        daily = f"""case when role_agg.snapshot_date is null
            and role_base.asin_merge_flag = 1
            and role_base.final_sales_30d = 0 and role_base.daily_avg_sales = 0
            then 0 else {daily} end"""
    return f"""(select role_base.*, {daily} as role_daily_sales_{period}d,
        role_agg.role_margin_rate_{period}d
        from dashboard_pur_plan_replenish_data role_base
        left join ({role_aggregate_sql(period, date_params)}) role_agg
          on role_agg.snapshot_date = role_base.cur_date
         and role_agg.country_category = role_base.country_category collate utf8mb4_unicode_ci
         and role_agg.seller_name_new = role_base.seller_name_new collate utf8mb4_unicode_ci
         and role_agg.seller_sku_adj = role_base.seller_sku_adj collate utf8mb4_unicode_ci)"""


def tracking_summary_source_sql(period: Any) -> str:
    period = normalize_role_period(period)
    category = role_case(f"role_agg.role_daily_sales_{period}d", f"role_agg.role_margin_rate_{period}d")
    # Bound the input by tracked identities before aggregating their own countries.
    # Match the indexed metric keys in their native collation.
    aggregate = f"""select metric.snapshot_date, metric.country_category,
        metric.seller_name_new, metric.seller_sku_adj,
        sum(metric.sales_qty) / {period}.0 as role_daily_sales_{period}d,
        sum(metric.order_gross_profit) / nullif(sum(metric.sales_amount), 0) as role_margin_rate_{period}d
        from dashboard_replenishment_tracking_summary scope
        join dashboard_replenishment_country_metrics metric
          on metric.snapshot_date = scope.latest_replenishment_date
         and metric.period_days = {period}
         and metric.country_category = scope.country_category collate utf8mb4_0900_ai_ci
         and metric.seller_name_new = scope.seller_name_new collate utf8mb4_0900_ai_ci
         and metric.seller_sku_adj = scope.seller_sku_adj collate utf8mb4_0900_ai_ci
        where scope.cutoff_date = %(cutoff_date)s
        group by metric.snapshot_date, metric.country_category, metric.seller_name_new, metric.seller_sku_adj"""
    return f"""(select role_base.*, {category} as current_role_category
        from dashboard_replenishment_tracking_summary role_base
        left join ({aggregate}) role_agg
          on role_agg.snapshot_date = role_base.latest_replenishment_date
         and role_agg.country_category = role_base.country_category collate utf8mb4_unicode_ci
         and role_agg.seller_name_new = role_base.seller_name_new collate utf8mb4_unicode_ci
         and role_agg.seller_sku_adj = role_base.seller_sku_adj collate utf8mb4_unicode_ci
        where role_base.cutoff_date = %(cutoff_date)s)"""


def _decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _day(value: Any) -> str:
    if isinstance(value, datetime):
        value = value.date()
    return value.isoformat() if isinstance(value, date) else str(value or "")


def country_key(row: Mapping[str, Any], date_column: str) -> tuple[str, Any, Any, Any]:
    return (_day(row.get(date_column)), row.get("country_category"),
            row.get("seller_name_new"), row.get("seller_sku_adj"))


def low_margin_review(row: Mapping[str, Any], countries: Iterable[Mapping[str, Any]], period: Any) -> dict[str, str]:
    result = {"status": "", "low_margin_review_note": "", "qualifying_country_metrics": ""}
    daily, margin = _decimal(row.get("role_daily_sales")), _decimal(row.get("role_margin_rate"))
    if row.get("abcd_category") not in {"瘦狗产品", "问题产品"} or daily is None or margin is None or daily <= 1 or margin >= Decimal("0.05"):
        return result
    period = normalize_role_period(period)
    expected = REVIEW_COUNTRIES.get(str(row.get("country_category")), ())
    if not expected:
        return result
    key = country_key(row, "cur_date")
    records = {item.get("country"): item for item in countries
               if country_key(item, "snapshot_date") == key and item.get("period_days") == period
               and item.get("country") in expected}
    qualifying = []
    for name in expected:
        item = records.get(name, {})
        qty, amount, profit = (_decimal(item.get(field)) for field in ("sales_qty", "sales_amount", "order_gross_profit"))
        if qty is None or amount is None or profit is None or amount <= 0:
            # No evaluable country record is treated as not operated for this
            # export review, per the user's updated business convention.
            continue
        country_daily, country_margin = qty / period, profit / amount
        if country_daily > 1 and country_margin > Decimal("0.05"):
            qualifying.append(f"{name}：日销{country_daily:.2f}件/天，毛利率{country_margin * 100:.2f}%")
    if qualifying:
        result.update(status="qualified", low_margin_review_note="总日均销量＞1件/天且总毛利率＜5%；当前类别有国家站点日均销量＞1件/天且毛利率＞5%",
                      qualifying_country_metrics="；".join(qualifying))
    else:
        result.update(status="none", low_margin_review_note="总日均销量＞1件/天且总毛利率＜5%；当前类别无国家站点同时满足：日均销量＞1件/天且毛利率＞5%")
    return result


def snapshot_sales_role(metrics: dict) -> str:
    """Use the stored label first, otherwise apply the same unrounded gates as role_case."""
    tag = metrics.get("tag")
    if tag in ROLE_LABELS:
        return ROLE_LABELS[tag]
    daily, margin = _decimal(metrics.get("natural_daily")), _decimal(metrics.get("margin"))
    if daily == 0:
        return "问题产品"
    if daily is None or daily < 0 or margin is None:
        return "待核"
    if daily >= MIN_DAILY:
        if margin >= (HIGH_STAR_MARGIN if daily > HIGH_DAILY else LOW_STAR_MARGIN):
            return ROLE_LABELS[101]
        return ROLE_LABELS[102 if margin >= MIN_MARGIN else 103]
    return ROLE_LABELS[103 if margin >= MIN_MARGIN else 104]


def route_sales_roles(route: str, detail: dict | None) -> str:
    if route not in ("B", "C"):
        return ""
    if not detail:
        return "缺少路径快照，待核"
    scope = {True: "跟卖组", False: "本链接"}.get(detail.get("merged"), "补货判定")
    periods = detail.get("periods", {})

    def period(days):
        return f"近{days}天 {snapshot_sales_role(periods.get(str(days), {}))}"

    if route == "B":
        return f"{scope} · {period(180)}\n{period(365)}"
    months = [f"{m['month']} {snapshot_sales_role(m)}" for m in detail.get("recent_months", [])]
    if len(months) != 3:
        months.append("月度记录不全，待核")
    return f"{scope} · {period(90)}\n" + "  /  ".join(months)
