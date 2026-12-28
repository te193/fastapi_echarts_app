"""Explain the saved decision, without ever recomputing an order from the visible links."""
from __future__ import annotations

import json
import math
import re
from typing import Any

from .replenishment_roles import ROUTE_LABELS


def _qty(value):
    return f"{value:,.2f}".rstrip("0").rstrip(".") if value is not None else "—"


def _missing(detail):
    periods = detail.get("periods") or {}
    return ("90" not in periods or any(p.get("passed") is None for p in periods.values())
            or any(m.get("passed") is None for m in detail.get("recent_months", ()) or ()))


def explain(row):
    """One stable reason code and plain-text explanation for list, drawer and API clients."""
    detail = row.get("regular_detail") or {}
    advice = row.get("trial_advice") or {}
    block = row.get("replenish_block_reason") or ""
    route, level = row.get("regular_route"), row.get("level_sort")
    regular = row.get("regular_rule_version")
    trial = not regular and bool(advice or (row.get("trial_fixed_replenish_qty") or 0) > 0 or block.startswith("新品"))
    # Arrival days in the payload may have been rounded from 90.0001 to 90.00.
    original = row.get("original_level")
    stocked = original == "库存充足" if original else (
        level in (4, 8) or (row.get("arrival_inventory_support_days") or 0) > 90)

    def result(code, label, reason="", kind="stop"):
        return dict(code=code, label=label, reason=reason, kind=kind, trial=trial, stocked=stocked)

    if (row.get("replenish_qty") or 0) > 0:
        if trial:
            return result("trial", "302 · 试销", kind="trial")
        if route in ROUTE_LABELS:
            return result("route_" + route, f"{route} · {ROUTE_LABELS[route]}", kind=route.lower())
        return None
    if row.get("moq_status") == "below_minimum":
        return result("below_moq", "未达起订量",
                      f"测算 {_qty(row.get('calculated_replenish_qty'))} 件，未达到 {_qty(row.get('supplier_moq'))} 件起订量。", "moq")
    if level == 12 or block == "禁补店铺":
        return result("disabled", "禁补店铺", "该店铺已禁补，本链接不生成采购量。")
    if "清货" in block or "清仓" in block:
        return result("clearance", "清货禁补", block)
    target = row.get("asin_merge_target")
    merged = detail.get("merged") or row.get("asin_merge_status") == "是"
    if (level in (11, 13) or "被跟卖" in block or "合并至主链接" in block
            or (target and merged and target.lower() != f"{row.get('store')}/{row.get('msku')}".lower())):
        why = [block or row.get("asin_merge_reason") or row.get("level"), target and "承接链接 " + target]
        return result("no_recipient" if level == 13 else "non_recipient",
                      "无承接店铺" if level == 13 else "非承接链接", " · ".join(filter(None, why)))
    if trial and block == "新品期无有效采购建议":
        if not advice or advice.get("valid_qty"):
            return result("trial_missing", "试销无有效建议", block)
        reason = advice.get("reason") or block
        if advice.get("purchase_status") == "processing":
            return result("trial_processing", "试销采购处理中", reason)
        if advice.get("prerequisite_met") == 0:
            if "未满" in reason or "尚无完整" in reason:
                return result("trial_wait", "试销观察期未满", reason)
            return result("trial_ineligible", "试销条件未达标", reason)
        return result("trial_missing", "试销无有效建议", reason)
    reason = row.get("regular_reason")
    if regular and not route:
        if level == 10 or (level != 14 and _missing(detail)):
            return result("missing", "数据缺失", reason or "缺少销售周期或月度记录，无法核实补货资格。")
        return result("role_failed", "销售角色未达标", reason or "本轮未通过常规补货资格检查。")
    if route and row.get("daily_sales") is None:
        if level == 15 or "合格月" in (reason or ""):
            return result("months", "合格月不足", reason or "未取得补货日销。")
        return result("missing", "数据缺失", reason or "未取得补货日销。")
    if block and block not in ("产品组补货目标链接", "跟卖不补货回退原链接", "同ASIN库存充足不补货", "新品到货后库存超过90天"):
        return result("limited", "查看限制原因", block)
    if row.get("daily_sales") == 0:
        return result("zero_sales", "日销为 0", "快照补货日销为 0，本轮没有新增需求。")
    if stocked:
        return result("stocked", "到货库存充足", "预计到货时库存仍可支撑超过 90 天，本轮不新增采购。", "stock")
    return result("unknown", "查看未补原因", reason or block or "快照未记录具体拦截原因，无法确认本轮未补的原因。")


def regular_detail(raw: Any) -> dict[str, Any] | None:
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


def decision_stock(row, detail):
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
