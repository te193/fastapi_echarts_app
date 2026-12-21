"""Dashboard pages whose snapshots are intentionally retained without refresh."""

DASHBOARD_UPDATES_FROZEN = True
FROZEN_SINCE = "2026-11-20"
STRUCTURE_PAGE_IDS = frozenset({"layers", "matrix", "detail"})
STRUCTURE_PERIOD_END = "2026-11-19"
FROZEN_MESSAGE = "该页面数据已停止更新，保留历史结果供查询。"
DECEMBER_FREEZE = "2026-12-14"
PAGE_FREEZE_DATES = {
    **dict.fromkeys(("alerts", "opportunities", *STRUCTURE_PAGE_IDS), FROZEN_SINCE),
    **dict.fromkeys((
        "price_review", "ad_budget", "ad_performance", "return_goods", "return_goods_strategy",
    ), DECEMBER_FREEZE),
}
FROZEN_PAGE_IDS = frozenset(PAGE_FREEZE_DATES)
DECEMBER_STEPS = frozenset({"ad_budget_snapshot", "price_review_source_load", "price_review_tracking"})
FROZEN_ETL_STEPS = frozenset({
    *DECEMBER_STEPS,
    "period_preset_snapshots",
    "alert_comparison_snapshots",
    "alert_monthly_metric_snapshots",
    "opportunity_comparison_snapshots",
})


def skip_frozen_page_update(page: str) -> bool:
    if DASHBOARD_UPDATES_FROZEN and page in PAGE_FREEZE_DATES:
        print(f"[skipped] {page}: {FROZEN_MESSAGE} 冻结日期：{PAGE_FREEZE_DATES[page]}")
        return True
    return False
