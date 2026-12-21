from app import dashboard_update_policy
from etl import dashboard_daily_update


def test_frozen_dashboard_pages_remain_registered_and_steps_are_skipped():
    assert dashboard_update_policy.FROZEN_PAGE_IDS == {
        "alerts", "opportunities", "layers", "matrix", "detail",
        "ad_budget", "ad_performance", "price_review", "return_goods", "return_goods_strategy",
    }
    assert dashboard_update_policy.STRUCTURE_PAGE_IDS == {"layers", "matrix", "detail"}
    assert "dashboard" not in dashboard_update_policy.FROZEN_PAGE_IDS
    assert "period_preset_snapshots" in dashboard_update_policy.FROZEN_ETL_STEPS
    selected = dashboard_daily_update.apply_frozen_step_policy(
        ["product_performance_daily", *dashboard_update_policy.FROZEN_ETL_STEPS]
    )
    assert selected == ["product_performance_daily"]


def test_explicit_non_frozen_dashboard_steps_are_preserved():
    selected = dashboard_daily_update.apply_frozen_step_policy(
        ["product_performance_daily", "listing_price_snapshot"]
    )
    assert selected == ["product_performance_daily", "listing_price_snapshot"]


def test_freeze_dates_and_standalone_entrypoints(capsys):
    from importlib import import_module

    assert dashboard_update_policy.PAGE_FREEZE_DATES["alerts"] == "2026-11-20"
    for page in ("price_review", "ad_budget", "ad_performance", "return_goods", "return_goods_strategy"):
        assert dashboard_update_policy.PAGE_FREEZE_DATES[page] == "2026-12-14"
    for module in (
        "return_goods_update", "return_goods_strategy_update", "sp_advertising_update",
        "sp_advertising_recommendations", "sp_product_diagnosis_update", "sp_term_protection_update",
    ):
        assert import_module("etl." + module).main() in (None, 0)
        assert "2026-12-14" in capsys.readouterr().out


def test_calendar_stays_at_freeze_date_after_rollover(monkeypatch):
    from datetime import date
    from app.services import price_review_data

    class FutureDate(date):
        @classmethod
        def today(cls):
            return cls(2027, 1, 20)

    monkeypatch.setattr(price_review_data, "date", FutureDate)
    service = price_review_data.PriceReviewService()
    monkeypatch.setattr(service, "_latest_product_data_date", lambda: None)
    monkeypatch.setattr(service, "_get_adjustment_day_notes", lambda *_: {})
    from unittest.mock import MagicMock
    monkeypatch.setattr(service, "connect", MagicMock())
    days = service.get_daily_adjustment_counts(days=7)
    assert max(day["date"] for day in days) == "2026-12-14"
    assert not any(day["is_today"] for day in days)
