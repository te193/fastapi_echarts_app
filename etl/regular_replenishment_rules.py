"""Daily demand for a single regional replenishment object (one link or one merged group).

biz_date is the last *included* day of sales.  The caller owns group membership,
allocation to the receiving link, inventory and order quantities.  Dates omitted
from the input are unknown, even if neighbouring dates show no stock.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from statistics import median
from typing import Mapping


Number = int | Decimal
Totals = tuple[Number, Number, Number]  # units, sales amount, order gross profit
LabelTotals = Mapping[int, tuple[Number | None, Number | None, Number | None] | None]
Days = Mapping[date, tuple[Number, Number, Number, bool | None]]
Sites = Mapping[str, Mapping[date, tuple[Number, Number | None]]]
Tags = Mapping[int, int | Totals]  # single link label or merged member totals
SITES = ("美国", "英国", "德国", "法国", "意大利", "西班牙", "荷兰")
PEAK_MONTHS = (11, 12)
DAY = timedelta(days=1)


@lru_cache(maxsize=64)
def _months(end: date) -> tuple[tuple[date, ...], ...]:
    """Only entire calendar months contained in the inclusive trailing 365 days."""
    start = end - 364 * DAY
    last = (end + DAY).replace(day=1) - DAY
    result = []
    while last.replace(day=1) >= start:
        result.append(tuple(last.replace(day=i) for i in range(1, last.day + 1)))
        last = last.replace(day=1) - DAY
    return tuple(reversed(result))


@lru_cache(maxsize=64)
def _smooth_dates(end: date) -> tuple[date, ...]:
    # First fix the 90 calendar dates. Missing days and stockouts never extend them.
    result = []
    while len(result) < 90:
        if end.month not in PEAK_MONTHS:
            result.append(end)
        end -= DAY
    return tuple(reversed(result))


def _ranges(dates: tuple[date, ...]) -> list[list[str]]:
    spans = []
    first = last = dates[0]
    for day in dates[1:]:
        if day != last + DAY:
            spans.append([first.isoformat(), last.isoformat()])
            first = day
        last = day
    spans.append([first.isoformat(), last.isoformat()])
    return spans


def _role(qty: Number, amount: Number, profit: Number, span: int) -> bool:
    # Both potential and star roles qualify. Never round near the 15% boundary.
    return qty >= span and amount > 0 and profit * 100 >= amount * 15


def _sales(days: Days, dates: tuple[date, ...]) -> tuple[Totals, int]:
    qty = amount = profit = count = 0
    for day in dates:
        row = days.get(day)
        if row is None or None in row[:3] or row[0] < 0:
            continue
        qty += row[0]
        amount += row[1]
        profit += row[2]
        count += 1
    return (qty, amount, profit), count


def _period_metrics(span: int, totals: tuple | None) -> dict:
    """Explain a gate using only its own evidence. Margin is a ratio, not a percent."""
    qty, amount, profit = totals if totals is not None else (None, None, None)
    return {
        "qty": float(qty) if qty is not None else None,
        "natural_daily": float(qty / span) if qty is not None else None,
        "margin": float(profit / amount) if amount is not None and amount > 0 and profit is not None else None,
    }


def _period(end: date, days: Days, tags: Tags, span: int, label_totals: LabelTotals | None) -> dict:
    value = tags.get(span)
    if value in (101, 102, 103, 104):
        return {"passed": value in (101, 102), "source": "整体标签", "tag": int(value),
                **_period_metrics(span, label_totals.get(span) if label_totals else None)}
    if isinstance(value, tuple) and None not in value:
        return {"passed": _role(*value, span), "source": "组员周期合计",
                **_period_metrics(span, value)}
    totals, count = _sales(days, tuple(end - i * DAY for i in range(span)))
    return {"passed": _role(*totals, span) if count == span else None,
            "source": "日表复算", "observed_days": count,
            **_period_metrics(span, totals if count == span else None)}


def _month_role(days: Days, dates: tuple[date, ...]) -> dict:
    # Monthly reviews use available reports and the calendar denominator. A
    # completely absent month is unknown, not a month with zero reported units.
    totals, count = _sales(days, dates)
    return {"month": dates[0].isoformat()[:7], "days": len(dates),
            "observed_days": count, "passed": _role(*totals, len(dates)) if count else None,
            "qty": float(totals[0]) if count else None,
            "natural_daily": float(totals[0] / len(dates)) if count else None,
            "margin": float(totals[2] / totals[1]) if totals[1] > 0 else None}


def _qualify(end: date, days: Days, tags: Tags, label_totals: LabelTotals | None = None) -> tuple[str | None, str, dict]:
    periods = {"90": _period(end, days, tags, 90, label_totals)}
    detail = {"biz_date": end.isoformat(), "periods": periods, "recent_months": []}
    if periods["90"]["passed"] is None:
        return None, "缺近90天标签或组员周期合计，日表不足90天", detail
    if periods["90"]["passed"]:
        recent = [_month_role(days, dates) for dates in _months(end)[-3:]]
        detail["recent_months"] = recent
        detail["partial_months"] = [m["month"] for m in recent if 0 < m["observed_days"] < m["days"]]
        if all(m["passed"] for m in recent):
            return "C", "近90天及最近三个完整月均达标", detail
        if not any(m["passed"] is False for m in recent):
            missing = "、".join(m["month"] for m in recent if m["passed"] is None)
            return None, f"{missing}缺月度销售记录", detail
        gate = "逐月不稳定"
    else:
        gate = "近90天未达标"

    for span in (180, 365):
        period = periods[str(span)] = _period(end, days, tags, span, label_totals)
        if period["passed"] is None:
            return None, f"缺近{span}天标签或组员周期合计，日表不足{span}天", detail
        if not period["passed"]:
            return None, f"{gate}，近{span}天角色未达标", detail
    return "B", f"{gate}，近180天和365天均达标", detail


def qualify(biz_date: date, days: Days, tags: Tags) -> str | None:
    """Filter before loading site rankings. Uses the same gate as evaluate()."""
    return _qualify(biz_date, days, tags)[0]


def _main_site(sites: Sites, months: tuple[tuple[date, ...], ...]) -> str | None:
    totals = {}
    for site in SITES:
        if site in sites:
            records = sites[site]
            totals[site] = sum(records[d][0] for month in months for d in month
                               if d in records and records[d][0] is not None)
    best = max(totals, key=totals.get, default=None)
    return best if best and totals[best] > 0 else None


def _live_qty(days: Days, dates: tuple[date, ...]) -> tuple[list[Number], int]:
    quantities = []
    observed = 0
    for day in dates:
        row = days.get(day)
        if row is None or row[0] is None or row[0] < 0 or row[3] is None:
            continue
        observed += 1
        if row[3]:
            quantities.append(row[0])
    return quantities, observed


def _candidate(days: Days, dates: tuple[date, ...], ranks: Mapping) -> tuple[dict, Decimal | None]:
    record = _month_role(days, dates)
    qty, observed = _live_qty(days, dates)
    ranking = [ranks[d][1] for d in dates if d in ranks and ranks[d][1] is not None and ranks[d][1] > 0]
    record.update(live_days=len(qty), stock_observed_days=observed, rank_days=len(ranking),
                  rank_median=float(median(ranking)) if ranking else None)
    if record["passed"] is None:
        reason = "无销售记录"
    elif not record["passed"]:
        reason = "月度角色未达标"
    elif len(qty) * 10 < len(dates) * 9:
        reason = "有货不足90%" if observed == len(dates) else "可确认有货日不足90%"
    elif len(ranking) * 5 < len(dates) * 4:
        reason = "主站排名覆盖不足80%"
    else:
        qty.sort()
        trim = len(qty) // 20
        kept = qty[trim:len(qty) - trim]
        daily = Decimal(sum(kept)) / len(kept)
        record.update(trim_each=trim, retained_days=len(kept), retained_qty=float(sum(kept)),
                      daily=float(daily), reason="合格")
        return record, daily
    record["reason"] = reason
    return record, None


def evaluate(biz_date: date, days: Days, sites: Sites, tags: Tags, *,
             label_totals: LabelTotals | None = None) -> dict:
    """Return unrounded Decimal demand and a JSON-compatible explanation."""
    route, reason, detail = _qualify(biz_date, days, tags, label_totals)
    result = {"daily_sales": None, "regular_route": route,
              "regular_reason": reason, "regular_detail": detail}
    if not route:
        return result

    detail["entry_reason"] = reason
    months = tuple(m for m in _months(biz_date) if m[0].month not in PEAK_MONTHS)
    main = _main_site(sites, months)
    candidates = [_candidate(days, m, sites.get(main, {})) for m in months]
    passed = [i for i, (_, daily) in enumerate(candidates) if daily is not None]
    detail.update(main_site=main, months=[record for record, _ in candidates],
                  qualified_months=len(passed), selected_months=[])
    required = 2 if route == "B" else 1
    if len(passed) < required:
        result["regular_reason"] = ("七站均无可用销量，无法确定主站" if main is None else
                                    f"路径{route}仅有{len(passed)}个合格月，至少需要{required}个")
        return result

    selected = passed
    if route == "B":
        selected = sorted(passed, key=lambda i: (candidates[i][0]["rank_median"], -i))[:3]
    historical = sum(candidates[i][1] for i in selected) / len(selected)
    # Never bridge a gap in qualification or stitch October and January together.
    last = months[-3:]
    recent = [daily for _, daily in candidates[-3:]]
    continuous = (last[0][-1] + DAY == last[1][0] and last[1][-1] + DAY == last[2][0]
                  and None not in recent)
    declining = continuous and recent[0] > recent[1] > recent[2] and recent[2] < historical
    take_min = route == "B" or len(selected) == 1 or declining
    if route == "B":
        rule = "历史取小"
    elif len(selected) == 1:
        rule = "单月取小"
    elif declining:
        rule = "下降取小"
    else:
        rule = "直接均值"

    smooth_dates = _smooth_dates(biz_date)
    live, observed = _live_qty(days, smooth_dates)
    smooth = Decimal(sum(live)) / max(45, len(live)) if live else None
    detail.update(selected_months=[candidates[i][0]["month"] for i in selected],
                  history_daily=float(historical), continuous=continuous, declining=declining,
                  rule=rule, take_min=take_min, smooth_window=_ranges(smooth_dates),
                  smooth_observed_days=observed, smooth_live_days=len(live),
                  smooth_missing_days=90 - observed, smooth_qty=float(sum(live)) if observed else None,
                  smooth_daily=float(smooth) if live else None)
    if take_min and smooth is None:
        result["regular_reason"] = f"非旺季90天仅{observed}天有销量和库存记录，未找到有货日"
        return result
    daily = min(historical, smooth) if take_min else historical
    detail["down"] = daily < historical
    result["daily_sales"] = daily
    result["regular_reason"] = f"路径{route}，{len(passed)}个合格月，{rule}"
    if detail.get("partial_months"):
        result["regular_reason"] += "，" + "、".join(detail["partial_months"]) + "月报表缺日"
    if take_min and observed < 90:
        result["regular_reason"] += f"，非旺季90天仅{observed}天有销量和库存记录"
    return result
