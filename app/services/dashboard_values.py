"""Shared dashboard dimensions, calendar windows, IDs and value formatting."""
from __future__ import annotations

import base64
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any


DAILY_SALES_BANDS = ["日销 0", "日销 <1", "日销 1-5", "日销 >5"]
MARGIN_BANDS = ["毛利率 >35%", "毛利率 25-35%", "毛利率 15-25%", "毛利率 10-15%", "毛利率 0-10%", "毛利率 <0%"]
UNKNOWN_TEXT = "未维护"
SALES_GOAL = 135000000
SALES_GOAL_BUFFER = 1.01
MARGIN_GOAL = 0.20
DEFAULT_DASHBOARD_DAYS = int(os.getenv("DASHBOARD_DEFAULT_PERIOD_DAYS", "90"))
MATRIX_ALL_VALUE = "__ALL__"
MATRIX_PERIOD_TABLE = "etl_datasync_test.dashboard_product_matrix_period_snapshot"
ALERT_COMPARISON_TABLE = "etl_datasync_test.dashboard_alert_comparison_snapshot"
ALERT_MONTHLY_METRIC_TABLE = "etl_datasync_test.dashboard_alert_monthly_metric_snapshot"
OPPORTUNITY_COMPARISON_TABLE = "etl_datasync_test.dashboard_opportunity_comparison_snapshot"
ALERT_DAY_COMPARISONS = {7: "d7", 14: "d14", 30: "d30", 60: "d60", 90: "d90"}
MARGIN_TRANSITION_LAYERS = ["\u65e0\u6bdb\u5229", "<0%", "0-10%", "10-15%", "15-25%", "25-35%", ">35%"]
SALES_ROLE_PERIOD_TABLE = "etl_datasync_test.dashboard_sales_role_period_snapshot"
SALES_ROLE_PERIODS = {"3d", "7d", "14d", "30d", "90d"}
SALES_ROLE_SNAPSHOT_CODE_MAP = {
    "star": "star",
    "potential": "potential",
    "dog": "incubation",
    "problem": "eliminate",
}
SALES_ROLE_OPTIONS = [
    {"key": "star", "label": "明星产品", "tone": "positive"},
    {"key": "potential", "label": "潜力产品", "tone": "warning"},
    {"key": "incubation", "label": "瘦狗产品", "tone": "info"},
    {"key": "eliminate", "label": "问题产品", "tone": "negative"},
]
SALES_ROLE_BY_KEY = {option["key"]: option for option in SALES_ROLE_OPTIONS}
SALES_ROLE_DAILY_SALES_BANDS = ["日销 0", "日销 <1", "日销 1-5", "日销 >5"]
SALES_ROLE_MARGIN_BANDS = ["<5%", "5%-10%", "10%-15%", "15%-25%", ">25%"]
SALES_ROLE_DAILY_LOW = Decimal("1")
SALES_ROLE_DAILY_HIGH = Decimal("5")
SALES_ROLE_MARGIN_5 = Decimal("0.05")
SALES_ROLE_MARGIN_10 = Decimal("0.10")
SALES_ROLE_MARGIN_15 = Decimal("0.15")
SALES_ROLE_MARGIN_25 = Decimal("0.25")
LIFECYCLE_DETAIL_TABLE = "etl_datasync_test.dashboard_label_detail_snapshot"
LIFECYCLE_TAG_TABLE = "etl_datasync_test.dashboard_label_fact_snapshot"
LIFECYCLE_PARENT_LABEL_ID = 2
LIFECYCLE_LABEL_IDS = [201, 202, 203, 204, 205]
LIFECYCLE_WINDOW_BY_ID = {
    201: {"key": "trial", "label": "测款期", "label_period": "上架≤30天", "window_days": 30, "tone": "info"},
    202: {"key": "new", "label": "新品期", "label_period": "上架31-120天", "window_days": 90, "tone": "positive"},
    203: {"key": "growth", "label": "成长期", "label_period": "上架121-300天", "window_days": 180, "tone": "warning"},
    204: {"key": "mature", "label": "成熟期", "label_period": "上架>300天", "window_days": 180, "tone": "primary"},
    205: {"key": "decline", "label": "衰退期", "label_period": "人工判断", "window_days": 180, "tone": "negative"},
}


def _to_decimal_or_none(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    return Decimal(str(value))


def classify_sales_role(daily_sales: Any, margin_rate: Any) -> dict[str, str]:
    daily = _to_decimal_or_none(daily_sales) or Decimal("0")
    margin = _to_decimal_or_none(margin_rate)
    if daily <= 0 or margin is None:
        return SALES_ROLE_BY_KEY["eliminate"]

    if daily > SALES_ROLE_DAILY_HIGH and margin > SALES_ROLE_MARGIN_15:
        return SALES_ROLE_BY_KEY["star"]
    if SALES_ROLE_DAILY_LOW <= daily <= SALES_ROLE_DAILY_HIGH and margin > SALES_ROLE_MARGIN_25:
        return SALES_ROLE_BY_KEY["star"]

    if daily > SALES_ROLE_DAILY_HIGH and SALES_ROLE_MARGIN_5 <= margin <= SALES_ROLE_MARGIN_15:
        return SALES_ROLE_BY_KEY["potential"]
    if SALES_ROLE_DAILY_LOW <= daily <= SALES_ROLE_DAILY_HIGH and SALES_ROLE_MARGIN_10 <= margin <= SALES_ROLE_MARGIN_25:
        return SALES_ROLE_BY_KEY["potential"]

    if SALES_ROLE_DAILY_LOW <= daily <= SALES_ROLE_DAILY_HIGH and SALES_ROLE_MARGIN_5 <= margin < SALES_ROLE_MARGIN_10:
        return SALES_ROLE_BY_KEY["incubation"]
    if daily < SALES_ROLE_DAILY_LOW and margin > SALES_ROLE_MARGIN_5:
        return SALES_ROLE_BY_KEY["incubation"]

    return SALES_ROLE_BY_KEY["eliminate"]


def sales_role_daily_sales_band(value: Any) -> str:
    daily = _to_decimal_or_none(value) or Decimal("0")
    if daily <= 0:
        return "日销 0"
    if daily < SALES_ROLE_DAILY_LOW:
        return "日销 <1"
    if daily <= SALES_ROLE_DAILY_HIGH:
        return "日销 1-5"
    return "日销 >5"


def sales_role_margin_band(value: Any) -> str:
    margin = _to_decimal_or_none(value)
    if margin is None or margin < SALES_ROLE_MARGIN_5:
        return "<5%"
    if margin < SALES_ROLE_MARGIN_10:
        return "5%-10%"
    if margin < SALES_ROLE_MARGIN_15:
        return "10%-15%"
    if margin < SALES_ROLE_MARGIN_25:
        return "15%-25%"
    return ">25%"


@dataclass(frozen=True)
class PeriodWindow:
    start_date: date
    end_date: date
    snapshot_date: date
    period_table: str = "etl_datasync_test.dashboard_product_period_90d_snapshot"
    period_code: str = "last_90_days"

    @property
    def days(self) -> int:
        return (self.end_date - self.start_date).days + 1


def parse_day(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def format_day(value: date) -> str:
    return value.strftime("%Y-%m-%d")


def normalize_alert_comparison_code(comparison_code: str | None, compare_days: int | None = 7) -> str:
    code = str(comparison_code or "").strip()
    if code.startswith("d") and code[1:].isdigit() and int(code[1:]) in ALERT_DAY_COMPARISONS:
        return code
    try:
        days = int(compare_days or 7)
    except (TypeError, ValueError):
        days = 7
    if days >= 90:
        return "d90"
    if days >= 60:
        return "d60"
    if days >= 30:
        return "d30"
    if days >= 14:
        return "d14"
    return "d7"


def normalize_alert_month_code(month_code: str | None) -> str:
    code = str(month_code or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}", code):
        return ""
    year, month = code.split("-", 1)
    if 1 <= int(month) <= 12:
        return f"{int(year):04d}-{int(month):02d}"
    return ""


def is_alert_month_mode(comparison_mode: str | None) -> bool:
    return str(comparison_mode or "").strip().lower() == "month"


def alert_compare_days_from_code(comparison_code: str) -> int:
    if comparison_code.startswith("d") and comparison_code[1:].isdigit():
        return int(comparison_code[1:])
    return 0


def to_float(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, Decimal):
        return float(value)
    return float(value)


def to_int(value: Any) -> int:
    return int(round(to_float(value)))


def format_percent(value: float, digits: int = 1) -> str:
    return f"{value * 100:.{digits}f}%"


def compact_currency(value: float) -> str:
    amount = to_float(value)
    absolute = abs(amount)
    if absolute >= 100000000:
        return f"¥{amount / 100000000:.2f}亿"
    if absolute >= 10000:
        return f"¥{amount / 10000:.2f}万"
    return f"¥{amount:,.0f}"


def compact_amount(value: float) -> str:
    amount = to_float(value)
    absolute = abs(amount)
    if absolute >= 100000000:
        return f"{amount / 100000000:.2f}亿"
    if absolute >= 10000:
        return f"{amount / 10000:.2f}万"
    return f"{amount:,.0f}"


def days_in_year(current: date) -> int:
    return (date(current.year + 1, 1, 1) - date(current.year, 1, 1)).days


def day_of_year(current: date) -> int:
    return (current - date(current.year, 1, 1)).days + 1


def days_in_month(current: date) -> int:
    if current.month == 12:
        return 31
    return (date(current.year, current.month + 1, 1) - date(current.year, current.month, 1)).days


def iter_days(start: date, end: date) -> list[date]:
    count = (end - start).days + 1
    return [start + timedelta(days=index) for index in range(max(count, 0))]


def encode_item_id(snapshot_date: date, period_start: date, period_end: date, item_key: str) -> str:
    raw = "\x1f".join([format_day(snapshot_date), format_day(period_start), format_day(period_end), item_key])
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def decode_item_id(value: str) -> tuple[date, date, date, str] | None:
    try:
        padding = "=" * (-len(value) % 4)
        raw = base64.urlsafe_b64decode((value + padding).encode("ascii")).decode("utf-8")
        snapshot_raw, start_raw, end_raw, item_key = raw.split("\x1f", 3)
        snapshot_date = parse_day(snapshot_raw)
        period_start = parse_day(start_raw)
        period_end = parse_day(end_raw)
        if not snapshot_date or not period_start or not period_end:
            return None
        return snapshot_date, period_start, period_end, item_key
    except Exception:
        return None
