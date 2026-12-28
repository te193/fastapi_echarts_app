"""Physical table names and column documentation shared by queries and jobs."""

PERIOD_PRESET_TABLES = {
    "last_7_days": "etl_datasync_test.dashboard_product_period_7d_snapshot",
    "last_14_days": "etl_datasync_test.dashboard_product_period_14d_snapshot",
    "last_30_days": "etl_datasync_test.dashboard_product_period_30d_snapshot",
    "last_90_days": "etl_datasync_test.dashboard_product_period_90d_snapshot",
    "last_month": "etl_datasync_test.dashboard_product_period_last_month_snapshot",
}

TABLE_COMMENTS = {}
COLUMN_COMMENTS = {}
