"""Regular replenishment policy tests, without an ERP or database connection."""

import json
from datetime import date, timedelta
from decimal import Decimal

import pytest

from etl.regular_replenishment_rules import evaluate, qualify


END = date(2026, 12, 21)
DAY = timedelta(days=1)
HISTORY = {90: 103, 180: 101, 365: 102}


def sample(end=END):
    dates = [end - i * DAY for i in range(365)]
    return ({d: (2, 100, 15, True) for d in dates},
            {"美国": {d: (2, 10) for d in dates}})


def test_tags_take_priority_and_group_totals_can_replace_period_labels():
    days, _ = sample()
    assert qualify(END, days, HISTORY) == "B"
    assert qualify(END, {}, HISTORY) == "B"
    assert qualify(END, {}, {90: 102}) is None
    assert qualify(END, {}, {90: 103, 180: 101, 365: 104}) is None
    group = {90: (89, 100, 20), 180: (180, 100, 15), 365: (366, 100, 15)}
    assert qualify(END, {}, group) == "B"
    assert qualify(END, {}, {**group, 180: (200, 100, Decimal("14.9999"))}) is None


def test_only_missing_period_labels_need_complete_sales_history():
    days, sites = sample()
    assert qualify(END, days, {}) == "C"
    del days[END]
    result = evaluate(END, days, sites, {})
    assert result["regular_route"] is None
    assert result["regular_detail"]["periods"]["90"]["observed_days"] == 89
    assert "不足90天" in result["regular_reason"]
    assert qualify(END, days, {90: 101}) == "C"
    assert qualify(END, days, {90: 104, 365: 102}) is None


def test_monthly_review_uses_calendar_denominator_and_missing_month_is_unknown():
    days, _ = sample()
    tags = {**HISTORY, 90: 101}
    for day in list(days):
        if day.month == 10 and day.day > 16:
            del days[day]
    assert qualify(END, days, tags) == "C"  # 32 / 31
    del days[date(2026, 10, 16)]
    assert qualify(END, days, tags) == "B"  # 30 / 31
    no_october = {d: v for d, v in days.items() if d.month != 10}
    assert qualify(END, no_october, tags) is None


def test_seasonal_sales_change_role_but_not_main_site_or_history():
    days, sites = sample()
    sites["德国"] = {d: (1000, 1) for d in days if d.month in (11, 12)}
    for d in days:
        if d.month in (11, 12):
            days[d] = (1000, 100, 14, True)
    result = evaluate(END, days, sites, {**HISTORY, 90: 102})
    assert result["regular_route"] == "B"
    info = result["regular_detail"]
    assert [m["month"] for m in info["recent_months"]] == ["2026-09", "2026-10", "2026-11"]
    assert info["recent_months"][-1]["passed"] is False
    assert info["main_site"] == "美国"
    assert info["selected_months"] == ["2026-10", "2026-09", "2026-08"]
    assert info["smooth_window"] == [["2026-08-03", "2026-10-31"]]
    assert info["smooth_qty"] == 180
    assert result["daily_sales"] == 2
    json.dumps(result["regular_detail"], allow_nan=False)


def test_365_days_are_inclusive_and_only_whole_months_are_candidates():
    end = date(2024, 10, 31)  # Feb 29 is inside the interval
    days, sites = sample(end)
    info = evaluate(end, days, sites, {})["regular_detail"]
    assert info["recent_months"][-1]["month"] == "2024-10"
    assert len(info["months"]) == 10
    assert info["months"][1]["days"] == 29
    end = date(2026, 9, 14)
    days, sites = sample(end)
    info = evaluate(end, days, sites, {})["regular_detail"]
    assert info["months"][0]["month"] == "2025-10"
    assert info["months"][-1]["month"] == "2026-08"


def test_stock_and_rank_coverage_then_double_tail_trim_and_equal_month_weight():
    days, sites = sample()
    for d in days:
        if d.month == 9:
            # 27 available days; one low and one high day removed.
            days[d] = (0 if d.day == 4 else 100 if d.day == 5 else 3, 100, 15, d.day > 3)
            sites["美国"][d] = (3, 10 if d.day <= 24 else None)
        elif d.month == 10:
            days[d] = (5, 100, 15, True)
        else:
            sites["美国"][d] = (2, None)
    result = evaluate(END, days, sites, {90: 101})
    info = result["regular_detail"]
    assert result["daily_sales"] == Decimal("4")
    assert info["selected_months"] == ["2026-09", "2026-10"]
    assert info["months"][-2]["retained_qty"] == 75
    assert info["months"][-2]["retained_days"] == 25
    assert info["months"][-2]["natural_daily"] == pytest.approx((28 * 3 + 100) / 30)
    assert info["months"][-2]["daily"] == 3
    assert not info["take_min"]
    sites["美国"][date(2026, 9, 24)] = (3, None)
    info = evaluate(END, days, sites, {90: 101})["regular_detail"]
    assert info["rule"] == "单月取小"
    assert info["months"][-2]["reason"] == "主站排名覆盖不足80%"
    days[date(2026, 9, 4)] = (0, 100, 15, False)
    info = evaluate(END, days, sites, {90: 101})["regular_detail"]
    assert info["months"][-2]["reason"] == "有货不足90%"


@pytest.mark.parametrize("route,number", [("C", 0), ("B", 0), ("B", 1)])
def test_short_month_history_pauses_without_borrowing_ordinary_months(route, number):
    days, sites = sample()
    sites["美国"] = {d: (2, 10 if d.month <= number else None) for d in days}
    result = evaluate(END, days, sites, {90: 102} if route == "C" else HISTORY)
    assert result["regular_route"] == route
    assert result["regular_detail"]["selected_months"] == []
    assert "合格月" in result["regular_reason"]
    assert result["daily_sales"] is None


def test_history_picks_by_median_then_recency_using_only_main_site():
    days, sites = sample()
    sites["德国"] = {d: (3, 100 if d.month > 3 else d.month) for d in days}
    for d in days:
        if d.month == 1 and d.day == 1:
            sites["德国"][d] = (3, 10000)
    info = evaluate(END, days, sites, HISTORY)["regular_detail"]
    assert info["main_site"] == "德国"
    assert info["selected_months"] == ["2026-01", "2026-02", "2026-03"]
    assert info["take_min"]


def test_c_decline_uses_latest_three_qualified_adjacent_months_only():
    days, sites = sample()
    for d in days:
        qty = {8: 5, 9: 4, 10: 3}.get(d.month, 8)
        days[d] = (qty, 100, 15, True)
    result = evaluate(END, days, sites, {90: 101})
    assert result["regular_detail"]["rule"] == "下降取小"
    assert result["regular_detail"]["down"]
    assert result["daily_sales"] == Decimal(29 * 5 + 30 * 4 + 31 * 3) / 90
    sites["美国"] = {d: v for d, v in sites["美国"].items() if d.month != 9}
    info = evaluate(END, days, sites, {90: 101})["regular_detail"]
    assert info["rule"] == "直接均值"


def test_c_decline_also_requires_last_month_below_history_mean():
    days, sites = sample()
    for d in days:
        qty = {8: 8, 9: 7, 10: 6}.get(d.month, 1)
        days[d] = (qty, 100, 15, True)
    info = evaluate(END, days, sites, {90: 101})["regular_detail"]
    assert info["continuous"] and not info["take_min"]


def test_nonpeak_window_spans_year_end_without_stitching_a_decline():
    end = date(2027, 2, 28)
    days, sites = sample(end)
    for d in days:
        days[d] = ({10: 5, 1: 4, 2: 3}.get(d.month, 8), 100, 15, True)
    info = evaluate(end, days, sites, {90: 101})["regular_detail"]
    assert info["smooth_window"] == [["2026-10-01", "2026-10-31"], ["2027-01-01", "2027-02-28"]]
    assert info["smooth_qty"] == 31 * 5 + 31 * 4 + 28 * 3
    assert not info["take_min"]


def test_stockouts_and_unreported_days_do_not_extend_the_window_or_inflate_sales():
    days, sites = sample()
    for d in days:
        if date(2026, 8, 3) <= d <= date(2026, 10, 31):
            days[d] = (3 if d.day <= 10 else 40, 100, 15, d.month == 10 and d.day <= 10)
    days.pop(date(2026, 10, 20))
    result = evaluate(END, days, sites, HISTORY)
    info = result["regular_detail"]
    assert info["smooth_observed_days"] == 89
    assert info["smooth_live_days"] == 10
    assert "89天" in result["regular_reason"]
    assert result["daily_sales"] == Decimal(30) / 45


def test_no_available_days_and_available_zero_sales_are_distinct():
    days, sites = sample()
    for d in days:
        if date(2026, 8, 3) <= d <= date(2026, 10, 31):
            days[d] = (0, 0, 0, False)
    result = evaluate(END, days, sites, HISTORY)
    assert result["daily_sales"] is None
    assert "未找到有货日" in result["regular_reason"]
    days[date(2026, 10, 31)] = (0, 0, 0, True)
    result = evaluate(END, days, sites, HISTORY)
    assert result["daily_sales"] == Decimal(0)
    assert result["regular_detail"]["smooth_live_days"] == 1


def test_single_month_cap_uses_known_days_without_turning_missing_dates_into_stockouts():
    days, sites = sample()
    sites["美国"] = {d: (2, 10 if d.month == 7 else None) for d in days}
    # 82 confirmed live days with 130 units. Eight missing October reports do not
    # change October's denominator for the role check or count as stockouts.
    for day in range(1, 9):
        del days[date(2026, 10, day)]
    for day in range(3, 20):
        days[date(2026, 8, day)] = (0, 0, 0, True)
    result = evaluate(END, days, sites, {90: 101})
    info = result["regular_detail"]
    assert result["regular_route"] == "C"
    assert info["selected_months"] == ["2026-07"]
    assert info["partial_months"] == ["2026-10"]
    assert info["recent_months"][1]["natural_daily"] == pytest.approx(46 / 31)
    assert (info["smooth_qty"], info["smooth_live_days"], info["smooth_missing_days"]) == (130, 82, 8)
    assert result["daily_sales"] == Decimal(130) / 82
    assert "82天" in result["regular_reason"]


def test_two_month_history_can_cap_below_one_even_when_period_roles_pass():
    days, sites = sample()
    # Only two qualifying months, and the most recent 90 non-peak days sell
    # slowly. Keep the measured cap; do not impose a one-unit minimum.
    for d in days:
        if d.month not in (1, 2):
            days[d] = (int(d.day % 2 == 1), 100, 15, True)
    result = evaluate(END, days, sites, HISTORY)
    info = result["regular_detail"]
    assert info["selected_months"] == ["2026-02", "2026-01"]
    assert info["history_daily"] == 2
    assert info["down"] and result["daily_sales"] == Decimal(46) / 90


def test_unknown_stock_is_excluded_from_cap_and_preserves_sales_role():
    days, sites = sample()
    days[date(2026, 10, 3)] = (25, 1000, 200, None)
    result = evaluate(END, days, sites, HISTORY)
    info = result["regular_detail"]
    assert info["months"][-1]["natural_daily"] == pytest.approx(85 / 31)
    assert info["months"][-1]["live_days"] == 30
    assert info["smooth_observed_days"] == 89
    assert info["smooth_qty"] == 178
    assert result["daily_sales"] == 2


def test_all_time_windows_are_bounded_by_inclusive_business_date():
    days, sites = sample()
    result = evaluate(END, days, sites, {})
    for outside in (END - 365 * DAY, END + DAY):
        days[outside] = (1000, 50000, -100000, True)
        sites["美国"][outside] = (1000, 1)
    assert evaluate(END, days, sites, {}) == result


def test_single_link_label_is_authoritative_even_if_its_metrics_disagree_or_are_absent():
    days, sites = sample()
    tags = {90: 102, 180: 103, 365: 104}
    base = evaluate(END, days, sites, tags)
    with_evidence = evaluate(END, days, sites, tags, label_totals={
        90: (Decimal("45"), Decimal("100"), Decimal("5")),
        180: (100, 100, 15),
    })
    base_periods = base["regular_detail"].pop("periods")
    enriched = with_evidence["regular_detail"].pop("periods")
    assert with_evidence == base
    assert enriched == {"90": {"tag": 102, "source": "整体标签", "passed": True,
                               "qty": 45, "natural_daily": 0.5, "margin": 0.05}}
    # No metrics on the label: never borrow from the complete daily table.
    assert all(base_periods["90"][key] is None for key in ("qty", "natural_daily", "margin"))


def test_fallback_metrics_require_an_entire_period_and_ignore_unrelated_tag_evidence():
    days, sites = sample()
    days[END - 364 * DAY] = (7, 400, 16, False)
    tags = {90: 103}
    info = evaluate(END, days, sites, tags, label_totals={180: (1, 50, 3)})["regular_detail"]
    periods = info["periods"]
    assert periods["180"] == {"source": "日表复算", "passed": True, "observed_days": 180,
                               "qty": 360, "natural_daily": 2, "margin": 0.15}
    assert periods["365"]["qty"] == 735
    assert periods["365"]["natural_daily"] == pytest.approx(735 / 365)
    assert periods["365"]["margin"] == pytest.approx((364 * 15 + 16) / (364 * 100 + 400))
    del days[END - 364 * DAY]
    incomplete = evaluate(END, days, sites, tags)["regular_detail"]["periods"]["365"]
    assert incomplete == {"source": "日表复算", "passed": None, "observed_days": 364,
                          "qty": None, "natural_daily": None, "margin": None}


def test_partial_label_evidence_keeps_observed_zero_distinct_from_unknown():
    tags = {90: 104, 180: 102, 365: 104}
    periods = evaluate(END, {}, {}, tags, label_totals={
        90: (0, 0, 0), 180: (270, None, 123), 365: (None, 20, 0)
    })["regular_detail"]["periods"]
    assert periods["90"]["qty"] == periods["90"]["natural_daily"] == 0
    assert periods["90"]["margin"] is None
    assert periods["180"]["natural_daily"] == 1.5 and periods["180"]["margin"] is None
    assert periods["365"]["qty"] is periods["365"]["natural_daily"] is None
    assert periods["365"]["margin"] == 0
