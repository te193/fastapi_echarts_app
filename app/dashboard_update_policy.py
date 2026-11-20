"""Dashboard pages whose snapshots are intentionally retained without refresh."""

DASHBOARD_UPDATES_FROZEN = True
FROZEN_SINCE = "2026-11-20"
FROZEN_MESSAGE = "该页面数据已停止更新，保留历史结果供查询。"
FROZEN_PAGE_IDS = frozenset({"alerts", "opportunities", "layers", "matrix"})
FROZEN_ETL_STEPS = frozenset({
    "period_preset_snapshots",
    "alert_comparison_snapshots",
    "alert_monthly_metric_snapshots",
    "opportunity_comparison_snapshots",
})
