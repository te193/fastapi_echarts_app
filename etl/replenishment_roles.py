"""Backward compatible import path for existing ETL scripts."""
from dashboard_core.replenishment_roles import (
    ROLE_PERIODS,
    REVIEW_COUNTRIES,
    REVIEW_COLUMNS,
    normalize_role_period,
    expression_period,
    role_case,
    role_aggregate_sql,
    replenishment_source_sql,
    tracking_summary_source_sql,
    country_key,
    low_margin_review,
    snapshot_sales_role,
    route_sales_roles,
)
