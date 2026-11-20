from app import dashboard_update_policy
from etl import dashboard_daily_update


def test_frozen_dashboard_pages_remain_registered_and_steps_are_skipped():
    assert dashboard_update_policy.FROZEN_PAGE_IDS == {
        "alerts", "opportunities", "layers", "matrix",
    }
    selected = dashboard_daily_update.apply_frozen_step_policy(
        ["product_performance_daily", *dashboard_update_policy.FROZEN_ETL_STEPS]
    )
    assert selected == ["product_performance_daily"]


def test_explicit_non_frozen_dashboard_steps_are_preserved():
    selected = dashboard_daily_update.apply_frozen_step_policy(
        ["product_performance_daily", "listing_price_snapshot"]
    )
    assert selected == ["product_performance_daily", "listing_price_snapshot"]
