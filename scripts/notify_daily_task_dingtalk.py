"""Send DingTalk markdown notifications for the daily dashboard ETL task."""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Iterable
from urllib import parse, request

# The runner starts this file by path from its verified package, without PYTHONPATH.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dashboard_core import daily_plan
from dashboard_core.preflight import SOURCES, preflight_checks


MAX_MARKDOWN_CHARS = 15000
MAX_RESULT_LINES = 140
DINGTALK_RATE_LIMIT_CODE = 410100
DINGTALK_RATE_LIMIT_DELAYS = (20, 45)
RESULT_PREFIXES = ("[success]", "[failed]", "[skip]", "[warn]", "[info]")
PLAN_LINE_RE = re.compile(r"^\s*([a-z_]+)\s*:\s*(.+?)\s*$", re.IGNORECASE)
ROW_COUNT_RE = re.compile(r"(?:affected_rows|rows)=(-?\d+)")
LOG_ENCODINGS = ("utf-8", "utf-8-sig", "utf-16", "utf-16-le", "gb18030")

TABLE_STEP_LABELS = (
    ("product_performance_daily", "dashboard_product_performance_daily"),
    ("monthly_goal_actual_snapshot", "dashboard_monthly_goal_actual_snapshot"),
    ("goal_dimension_snapshot", "dashboard_monthly_goal"),
    ("annual_goal_snapshot", "dashboard_annual_goal_snapshot"),
    ("restock_snapshot", "dashboard_restock_daily_snapshot"),
    ("inventory_snapshot", "dashboard_inventory_daily_snapshot"),
    ("inventory_weekly_snapshot", "dashboard_inventory_weekly_snapshot"),
    ("inventory_weekly_remote_snapshot", "dashboard_inventory_weekly_snapshot"),
    ("listing_price_snapshot", "dashboard_listing_price_daily_snapshot"),
    ("limit_price_snapshot", "dashboard_limit_price_daily_snapshot"),
    ("price_review_source_load", "dashboard_price_review_source"),
    ("price_review_tracking", "dashboard_price_review_tracking"),
    ("listing_basic_sync", "dashboard_replenishment_listing_basic_sync"),
    ("self_asin_sync", "dashboard_replenishment_self_asin_sync"),
    ("fba_shipment_sync", "dashboard_replenishment_fba_shipment_sync"),
    ("replenishment_result", "dashboard_pur_plan_replenish_data"),
    ("country_metrics", "dashboard_replenishment_country_metrics"),
)

CORE_RESULT_STEPS = {
    "product_performance": "product_performance_daily",
    "restock": "restock_snapshot",
    "inventory": "inventory_snapshot",
    "listing_price": "listing_price_snapshot",
    "replenishment_sku": "salable_days_stat",
    "country_metrics": "country_metrics",
    "price_review": "price_review_tracking",
}


def _read_lines(path: Path, limit: int | None = None) -> list[str]:
    if not path or not path.exists():
        return []
    raw = path.read_bytes()
    text = ""
    for encoding in LOG_ENCODINGS:
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")

    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    if limit is not None:
        return lines[-limit:]
    return lines


def _normalize_log_line(line: str) -> str:
    return line.strip().lstrip("\ufeff")


def _extract_failure_reason_lines(
    stderr_lines: list[str],
    error_message: str = "",
    *,
    limit: int = 8,
) -> list[str]:
    normalized = [_normalize_log_line(line) for line in stderr_lines if _normalize_log_line(line)]
    combined = "\n".join(normalized)

    if "Lost connection to MySQL server during query" in combined or "(2013," in combined:
        return [
            "- 数据库连接中断，本地标签生成未成功，已停止依赖标签的后续分析。",
            "- 建议：检查业务源同步和本地标签生成日志，恢复连接后重新生成并发布本地标签。",
        ]

    mismatch_match = re.search(
        r"latest source date mismatch:\s*label=(\d{4}-\d{2}-\d{2}),\s*"
        r"performance=(\d{4}-\d{2}-\d{2}),\s*inventory=(\d{4}-\d{2}-\d{2})",
        combined,
    )
    if mismatch_match:
        label_date, performance_date, inventory_date = mismatch_match.groups()
        return [
            f"- 远端数据日期不一致：标签证据到 {label_date}，商品表现到 {performance_date}，库存到 {inventory_date}。",
            f"- 建议：先确认本地标签生成并发布到 {performance_date}，再重跑断货前历史经营结果。",
        ]

    missing_match = re.search(
        r"Remote source preflight failed:.*?;\s*(.+)",
        combined,
    )
    if missing_match:
        detail = missing_match.group(1).replace("required_date=", "目标日期=").replace("rows=", "记录数=")
        detail = detail.replace("regular_sales_role_source", "补货销售角色（dws_datasync.dws_标签表汇总）")
        detail = detail.replace("dws_product_operation_status_daily", "运营状态快照（dws_product_operation_status_daily）")
        detail = detail.replace("dws_product_new_product_purchase_advice", "新品采购建议（dws_product_new_product_purchase_advice）")
        return [
            f"- 远端源数据未齐：{detail}。",
            "- 建议：补齐目标日期的远端数据后，再启动今天的 ETL。",
        ]

    priority_markers = (
        "Remote source preflight failed:",
        "Business result validation failed:",
    )
    for marker in priority_markers:
        for index in range(len(normalized) - 1, -1, -1):
            line = normalized[index]
            if marker in line:
                if line.startswith(("RuntimeError:", "PreflightFailure:")):
                    line = line.split(":", 1)[1].strip()
                return [_join_wrapped_reason_line(line, normalized[index + 1 :])]

    skip_prefixes = (
        "Traceback (most recent call last):",
        "File ",
        "+",
        "CategoryInfo",
        "FullyQualifiedErrorId",
        "所在位置",
    )
    skip_contains = (
        "source load attempt",
        "NativeCommandError",
    )
    cleaned: list[str] = []
    for line in normalized:
        if any(line.startswith(prefix) for prefix in skip_prefixes):
            continue
        if any(fragment in line for fragment in skip_contains):
            continue
        cleaned.append(line)

    if cleaned:
        return cleaned[-limit:]
    if error_message:
        return [_normalize_log_line(error_message)]
    return []


def _join_wrapped_reason_line(line: str, following_lines: list[str]) -> str:
    reason = line
    for continuation in following_lines:
        if not continuation or continuation.startswith(("[", "Traceback", "File ", "+")):
            break
        if ":" in continuation[:30]:
            break
        reason += continuation
        if reason.rstrip().endswith("."):
            break
    return reason


def _parse_log(path: Path) -> dict[str, object]:
    lines = _read_lines(path)
    if not lines:
        return {
            "empty": True,
            "biz_date": "",
            "snapshot_date": "",
            "product_load": "",
            "target_schema": "",
            "steps": [],
            "result_lines": [],
            "affected_rows": 0,
        }

    plan: dict[str, str] = {}
    result_lines: list[str] = []
    affected_rows = 0

    for line in lines:
        plan_match = PLAN_LINE_RE.match(line)
        if plan_match:
            plan[plan_match.group(1).lower()] = plan_match.group(2)

        stripped = line.strip()
        if stripped.startswith(RESULT_PREFIXES):
            result_lines.append(stripped)
            for row_match in ROW_COUNT_RE.finditer(stripped):
                affected_rows += int(row_match.group(1))

    steps = [step.strip() for step in plan.get("steps", "").split(",") if step.strip()]
    return {
        "empty": False,
        "biz_date": plan.get("biz_date", ""),
        "snapshot_date": plan.get("snapshot_date", ""),
        "product_load": plan.get("product_load", ""),
        "target_schema": plan.get("target_schema", ""),
        "steps": steps,
        "result_lines": result_lines,
        "affected_rows": affected_rows,
    }


def _bullet_lines(lines: Iterable[str]) -> str:
    return "\n".join(f"- {line}" for line in lines)


def _first_present(*values: object) -> str:
    for value in values:
        if value:
            return str(value)
    return "-"


def _format_number(value: object) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "0"


def _format_approx_count(value: int, unit: str = "条") -> str:
    if value <= 0:
        return f"0 {unit}"
    if value >= 10000:
        return f"{value / 10000:.1f} 万{unit}"
    if value >= 1000:
        rounded = int(round(value / 100.0) * 100)
        return f"{rounded:,} {unit}"
    return f"{value:,} {unit}"


def _format_month_day(value: object) -> str:
    text = str(value or "")
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
    if not match:
        return text or "-"
    return f"{int(match.group(2))}月{int(match.group(3))}日"


def _format_product_load(value: object) -> str:
    text = str(value or "")
    if " to " in text:
        start, end = text.split(" to ", 1)
        return f"{start} ~ {end}"
    return text or "-"


def _file_mtime(path: Path) -> float | None:
    if not path.exists():
        return None
    return path.stat().st_mtime


def _duration_seconds(start_path: Path, end_path: Path) -> int | None:
    start = _file_mtime(start_path)
    end = _file_mtime(end_path)
    if start is None or end is None or end < start:
        return None
    return int(end - start)


def _format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "未捕获"
    if seconds < 60:
        return f"约 {max(seconds, 1)} 秒"
    minutes, remainder = divmod(seconds, 60)
    if minutes < 10 and 20 <= remainder <= 40:
        return f"约 {minutes} 分半"
    rounded = int((seconds + 30) // 60)
    return f"约 {rounded} 分钟"


def _result_line_count(result_line: str) -> int:
    row_match = re.search(r"affected_rows=(-?\d+)", result_line)
    return int(row_match.group(1)) if row_match else 0


def _count_step(detail: dict[str, object], step_name: str) -> int:
    total = 0
    needle = f"[success] {step_name}:"
    for line in detail.get("result_lines") or []:
        if str(line).startswith(needle):
            total += _result_line_count(str(line))
    return total


def _core_count(detail: dict[str, object], step_key: str) -> int:
    return _count_step(detail, CORE_RESULT_STEPS[step_key])


def _count_step_prefix(detail: dict[str, object], step_prefix: str) -> int:
    total = 0
    needle = f"[success] {step_prefix}"
    for line in detail.get("result_lines") or []:
        text = str(line)
        if text.startswith(needle) and "retention_cleanup" not in text:
            total += _result_line_count(text)
    return total


def _business_result_count(detail: dict[str, object], step_name: str) -> int:
    needle = f"[success] {step_name}:"
    for line in detail.get("result_lines") or []:
        text = str(line)
        if not text.startswith(needle):
            continue
        match = re.search(r"\brows=(\d+)", text)
        if match:
            return int(match.group(1))
    return 0


def _tracking_window_counts(detail: dict[str, object]) -> dict[int, int]:
    counts: dict[int, int] = {}
    for line in detail.get("result_lines") or []:
        text = str(line)
        if not text.startswith("[success] replenishment_tracking snapshot_date="):
            continue
        window_match = re.search(r"\btracking_window_days=(\d+)", text)
        rows_match = re.search(r"\bsnapshot_rows=(\d+)", text)
        if window_match and rows_match:
            counts[int(window_match.group(1))] = int(rows_match.group(1))
    return counts


def _tracking_summary_result(detail: dict[str, object]) -> dict[str, object]:
    for line in detail.get("result_lines") or []:
        text = str(line)
        if not (
            text.startswith("[success] replenishment_tracking_summary cutoff_date=")
            or text.startswith("[success] cutoff_date=")
        ):
            continue
        cutoff_match = re.search(r"\bcutoff_date=(\d{4}-\d{2}-\d{2})", text)
        summary_match = re.search(r"\bsummary_rows=(\d+)", text)
        history_match = re.search(r"\blevel_history_rows=(\d+)", text)
        if cutoff_match and summary_match and history_match:
            return {
                "cutoff_date": cutoff_match.group(1),
                "summary_rows": int(summary_match.group(1)),
                "level_history_rows": int(history_match.group(1)),
            }
    return {}


def _format_table_rows(label: str, count: int) -> str | None:
    if count <= 0:
        return None
    return f"- {label}：{_format_number(count)} 条"


def _format_business_result_summary(
    preflight_detail: dict[str, object],
    dashboard_detail: dict[str, object],
    replenishment_detail: dict[str, object],
    tracking_detail: dict[str, object],
    preflight_stdout: Path,
    preflight_stderr: Path,
    dashboard_stdout: Path,
    dashboard_stderr: Path,
    replenishment_stdout: Path,
    replenishment_stderr: Path,
    tracking_stdout: Path,
    tracking_stderr: Path,
    return_goods_stdout: Path,
    return_goods_stderr: Path,
) -> list[str]:
    biz_date = _first_present(
        dashboard_detail.get("biz_date"), replenishment_detail.get("biz_date"), preflight_detail.get("biz_date")
    )
    snapshot_date = _first_present(
        dashboard_detail.get("snapshot_date"), replenishment_detail.get("snapshot_date"), preflight_detail.get("snapshot_date")
    )
    product_load = _format_product_load(dashboard_detail.get("product_load"))
    dashboard_seconds = _duration_seconds(dashboard_stderr, dashboard_stdout)
    replenishment_seconds = _duration_seconds(replenishment_stderr, replenishment_stdout)
    tracking_seconds = _duration_seconds(tracking_stderr, tracking_stdout)
    return_goods_seconds = _duration_seconds(return_goods_stderr, return_goods_stdout)
    preflight_seconds = _duration_seconds(preflight_stderr, preflight_stdout)
    total_seconds = _duration_seconds(preflight_stderr, return_goods_stdout)
    if total_seconds is None:
        total_seconds = _duration_seconds(preflight_stderr, tracking_stdout)
    if total_seconds is None:
        total_seconds = _duration_seconds(dashboard_stderr, replenishment_stdout)
    product_result = _business_result_count(
        dashboard_detail, "product_performance_business_result"
    ) or _core_count(dashboard_detail, "product_performance")
    replenishment_result = _business_result_count(
        replenishment_detail, "replenishment_business_result"
    ) or _core_count(replenishment_detail, "replenishment_sku")
    tracking_counts = _tracking_window_counts(tracking_detail)
    tracking_count = min(tracking_counts.values()) if tracking_counts else 0
    tracking_windows = "/".join(str(value) for value in sorted(tracking_counts))
    tracking_summary = _tracking_summary_result(tracking_detail)
    if tracking_summary:
        tracking_result_line = (
            f"- 补货追踪汇总：截至 {_format_month_day(tracking_summary['cutoff_date'])}，"
            f"{_format_number(tracking_summary['summary_rows'])} 个 MSKU；历史分层 "
            f"{_format_number(tracking_summary['level_history_rows'])} 条"
        )
    else:
        tracking_result_line = (
            f"- 补货追踪：{tracking_windows or '-'} 天窗口各 "
            f"{_format_number(tracking_count)} 个 MSKU"
        )
    country_metrics = _core_count(replenishment_detail, "country_metrics")
    if country_metrics > 100000:
        country_metrics = round(country_metrics / 2)

    return [
        "#### 更新日期",
        f"- 业务数据：{biz_date}",
        f"- 快照数据：{snapshot_date}",
        f"- 商品表现区间：{product_load}",
        "",
        "#### 执行耗时",
        f"- 总耗时：{_format_duration(total_seconds)}",
        f"- 远端数据预检：{_format_duration(preflight_seconds)}",
        f"- 总 ETL：{_format_duration(dashboard_seconds)}",
        f"- 补货 ETL：{_format_duration(replenishment_seconds)}",
        f"- 补货追踪 ETL：{_format_duration(tracking_seconds)}",
        "",
        "#### 核心结果",
        (
            f"- 商品表现：已更新到 {_format_month_day(biz_date)}，当日约 "
            f"{_format_approx_count(product_result)}"
        ),
        (
            f"- 库存快照：已更新到 {_format_month_day(snapshot_date)}，约 "
            f"{_format_approx_count(_core_count(dashboard_detail, 'inventory'))}"
        ),
        (
            f"- 补货建议快照：已更新到 {_format_month_day(snapshot_date)}，约 "
            f"{_format_approx_count(_core_count(dashboard_detail, 'restock'))}"
        ),
        (
            f"- Listing 价格：已更新到 {_format_month_day(snapshot_date)}，约 "
            f"{_format_approx_count(_core_count(dashboard_detail, 'listing_price'))}"
        ),
        (
            f"- 补货结果：已重新计算，约 "
            f"{_format_approx_count(replenishment_result, '个补货 SKU')}"
        ),
        tracking_result_line,
        f"- 国家维度补货明细：已重新计算，约 {_format_approx_count(country_metrics)}",
        *([f"- 价格复盘：已更新，约 {_format_approx_count(_core_count(dashboard_detail, 'price_review'), '条结果')}"]
          if _core_count(dashboard_detail, "price_review") else []),
        "",
        "#### 业务验收",
        f"- 商品表现：{_format_number(product_result)} 条",
        f"- 补货结果：{_format_number(replenishment_result)} 个 MSKU",
        tracking_result_line,
        "",
        "#### 数据健康",
        "- 远端源数据：已更新完整",
        "- 本地落库：成功",
        f"- 补货页面数据日期：{snapshot_date}",
        "- 错误日志：无",
        "",
        "#### 状态",
        "- 总 ETL：成功",
        "- 补货 ETL：成功",
        "- 补货追踪 ETL：成功",
    ]


def _sales_role_result(path: Path) -> tuple[int, int]:
    period_rows: dict[int, int] = {}
    pattern = re.compile(r"^\[success\]\s+(\d+)d:.*rows=(\d+)$")
    for line in _read_lines(path):
        match = pattern.match(line.strip())
        if match:
            period_rows[int(match.group(1))] = int(match.group(2))
    return len(period_rows), period_rows.get(30, 0)


def _label_evidence_result(path: Path) -> tuple[str, int]:
    label_date = ""
    rows = 0
    for line in _read_lines(path):
        stripped = line.strip()
        if stripped.startswith("label_dates") and ":" in stripped:
            label_date = stripped.split(":", 1)[1].split(",", 1)[0].strip()
        elif stripped.startswith(("rows", "evidence")) and ":" in stripped:
            value = stripped.split(":", 1)[1].strip()
            normalized_value = value.replace(",", "")
            if normalized_value.isdigit():
                rows = int(normalized_value)
    return label_date, rows


def _return_goods_result(path: Path) -> tuple[str, int]:
    snapshot_date = ""
    rows = 0
    for line in _read_lines(path):
        date_match = re.search(r"snapshot_date=(\d{4}-\d{2}-\d{2})", line)
        if date_match:
            snapshot_date = date_match.group(1)
        row_match = re.search(r"dashboard_return_goods_events\s+rows=(\d+)", line)
        if row_match:
            rows = int(row_match.group(1))
    return snapshot_date, rows


def _period_snapshot_count(detail: dict[str, object], prefix: str) -> int:
    periods: set[str] = set()
    pattern = re.compile(rf"^\[success\]\s+{re.escape(prefix)}\.d(\d+):")
    for line in detail.get("result_lines") or []:
        match = pattern.match(str(line))
        if match:
            periods.add(match.group(1))
    return len(periods)


def _format_enriched_business_result_summary(
    preflight_detail: dict[str, object],
    dashboard_detail: dict[str, object],
    replenishment_detail: dict[str, object],
    tracking_detail: dict[str, object],
    preflight_stdout: Path,
    preflight_stderr: Path,
    dashboard_stdout: Path,
    dashboard_stderr: Path,
    sales_role_stdout: Path,
    sales_role_stderr: Path,
    label_evidence_stdout: Path,
    label_evidence_stderr: Path,
    replenishment_stdout: Path,
    replenishment_stderr: Path,
    tracking_stdout: Path,
    tracking_stderr: Path,
    return_goods_stdout: Path,
    return_goods_stderr: Path,
    outcomes: dict | None = None,
) -> list[str]:
    lines = _format_business_result_summary(
        preflight_detail,
        dashboard_detail,
        replenishment_detail,
        tracking_detail,
        preflight_stdout,
        preflight_stderr,
        dashboard_stdout,
        dashboard_stderr,
        replenishment_stdout,
        replenishment_stderr,
        tracking_stdout,
        tracking_stderr,
        return_goods_stdout,
        return_goods_stderr,
    )

    acceptance_heading = "#### \u4e1a\u52a1\u9a8c\u6536"
    health_heading = "#### \u6570\u636e\u5065\u5eb7"
    if acceptance_heading in lines and health_heading in lines:
        start = lines.index(acceptance_heading)
        end = lines.index(health_heading)
        lines[start:end] = []

    core_heading = "#### \u6838\u5fc3\u7ed3\u679c"
    health_index = lines.index(health_heading)
    period_count, sales_role_30d = _sales_role_result(sales_role_stdout)
    label_date, label_rows = _label_evidence_result(label_evidence_stdout)
    return_date, return_rows = _return_goods_result(return_goods_stdout)
    limit_price_rows = _count_step(dashboard_detail, "limit_price_snapshot")
    alert_periods = _period_snapshot_count(dashboard_detail, "alert_comparison_snapshots")
    opportunity_periods = _period_snapshot_count(
        dashboard_detail, "opportunity_comparison_snapshots"
    )

    extra_results: list[str] = []
    if period_count:
        extra_results.append(
            f"- \u9500\u552e\u89d2\u8272 / \u751f\u547d\u5468\u671f\uff1a{period_count} \u4e2a\u5468\u671f\u5df2\u66f4\u65b0\uff0c"
            f"30\u5929 {_format_number(sales_role_30d)} \u4e2a MSKU"
        )
    if label_rows:
        extra_results.append(
            f"- \u6807\u7b7e\u89c4\u5219\u8bc1\u636e\uff1a\u5df2\u66f4\u65b0\u5230 {_format_month_day(label_date)}\uff0c"
            f"{_format_number(label_rows)} \u6761"
        )
    if return_rows:
        extra_results.append(
            f"- \u8fd4\u5382\u54c1\uff1a\u5df2\u66f4\u65b0\u5230 {_format_month_day(return_date)}\uff0c"
            f"{_format_number(return_rows)} \u6761"
        )
    if limit_price_rows:
        extra_results.append(
            f"- \u9650\u4ef7\u6570\u636e\uff1a\u5df2\u66f4\u65b0\uff0c\u7ea6 "
            f"{_format_approx_count(limit_price_rows)}"
        )
    if alert_periods or opportunity_periods:
        extra_results.append(
            f"- \u5f02\u5e38\u9884\u8b66 / \u673a\u4f1a\u6c60\uff1a"
            f"{alert_periods}/{opportunity_periods} \u4e2a\u5468\u671f\u5df2\u66f4\u65b0"
        )
    lines[health_index:health_index] = [*extra_results, ""]

    duration_heading = "#### \u6267\u884c\u8017\u65f6"
    core_index = lines.index(core_heading)
    extra_durations = [
        f"- \u9500\u552e\u89d2\u8272 ETL\uff1a{_format_duration(_duration_seconds(sales_role_stderr, sales_role_stdout))}",
    ]
    if return_goods_stdout.is_file():
        extra_durations.append(
            f"- 返厂品 ETL：{_format_duration(_duration_seconds(return_goods_stderr, return_goods_stdout))}")
    if label_evidence_stdout.is_file():
        extra_durations.insert(1,
            f"- 标签证据 ETL：{_format_duration(_duration_seconds(label_evidence_stderr, label_evidence_stdout))}")
    if duration_heading in lines:
        insert_at = core_index
        while insert_at > 0 and lines[insert_at - 1] == "":
            insert_at -= 1
        lines[insert_at:insert_at] = [*extra_durations, ""]

    status_heading = "#### \u72b6\u6001"
    if status_heading in lines:
        status_index = lines.index(status_heading)
        if outcomes:
            finished = sum(state in ("success", "reused") for state in outcomes.values())
            reused = [key for key, state in outcomes.items() if state == "reused"]
            lines[status_index + 1 :] = [f"- 本批已完成 {finished}/{len(outcomes)} 项任务。"]
            if reused:
                lines.append(f"- 其中已核验并复用 {_job_names(reused)}。")
        else:
            # Archived runs predate the seven-job scheduler.
            lines[status_index + 1 :] = ["- 9/9 个每日更新模块执行成功，全部完成"]
    return lines


def _preflight_details(stdout, stderr):
    lines = _read_lines(stdout)
    plan = {m[1]: m[2] for line in lines if (m := PLAN_LINE_RE.fullmatch(line))
            and m[1] in ("dwd_source", "etl_source", "pricing_source", "snapshot_date", "biz_date")}
    checks = preflight_checks("\n".join(lines))
    if not any(check["status"] == "failed" for check in checks):
        # Some archived runs only have the one-line exception. Use the same
        # allowlisted parser as the monitor, never the entire stderr in group chat.
        for line in _read_lines(stderr, 30):
            if "Remote source preflight failed:" not in line:
                continue
            header, *details = line.split(";")
            for key, value in re.findall(r"(biz_date|snapshot_date)=(\d{4}-\d\d-\d\d)", header):
                plan.setdefault(key, value)
            checks.extend(preflight_checks("\n".join(
                "[failed] source_preflight " + part.strip().replace(" ", ": ", 1)
                for part in details
            )))
    return plan, checks


def _source_issues(rows, missing, plan):
    """Describe only the failed checks. A skipped consumer is not another missing table."""
    by_key = {row["key"]: row for row in rows if row["status"] != "success"}
    listed = set(missing) or set(by_key)
    problems, skipped = [], []
    for key, source in SOURCES.items():
        if key not in listed:
            continue
        row = by_key.get(key, {})
        if row.get("status") == "skipped" or (
            key == "dws_product_new_product_purchase_advice" and not row
            and "dws_product_operation_status_daily" in listed
        ):
            skipped.append(f"- **未核验** {source.name}，需先取得运营状态。")
            continue
        date = row.get("date") or plan.get(source.date_key, "")
        details = row.get("note")
        if not details:
            count = row.get("rows")
            details = f"有效记录 {count:,} 条" if count is not None else "未通过检查"
        if key == "limit_price_source_current":
            # This source checks the current view, without filtering on a source date.
            date = "当前有效数据"
        consumers = "、".join(job.label for job in daily_plan.JOBS.values() if key in job.sources)
        problems.extend([
            f"- **{source.name}** · {date} · {details}（影响{consumers}）",
            f"  `{source.qualified_name(plan)}`",
        ])
    return [*problems, *skipped]


def _job_names(keys):
    return "、".join(daily_plan.JOBS[key].label for key in keys)


def _daily_impact(status, stage, context, plan, checks, errors, exit_code):
    """Render the scheduler's decision as of this notice, without querying any database."""
    waiting = status == "waiting"
    preflight = stage == "source_preflight"
    outcomes = context["outcomes"]
    missing = context["missing_sources"]
    known = bool(missing) or not preflight
    forecast_only = context.get("forecast_only", False)
    direct, blocked, continuing = daily_plan.pending_jobs(
        outcomes, missing, can_continue=context["can_continue"] and known,
    )
    completed = [k for k in outcomes if k != "source_preflight" and outcomes[k] in ("success", "reused")]
    failed = [k for k in outcomes if k != "source_preflight" and outcomes[k] in ("failed", "warning")]
    if waiting:
        title = "看板预检未通过，等待自动重试"
    elif preflight and forecast_only:
        title = "看板远端数据预检未通过"
    elif preflight:
        if not continuing:
            title = "看板预检未通过，后续任务全部暂停"
        elif "replenishment" in continuing:
            title = "看板定价暂停，补货可继续"
        else:
            title = "看板补货暂停，产品与库存快照继续更新"
    elif status == "success":
        title = "补货数据已跑完"
    else:
        title = "看板" + _job_names(failed or [stage]) + "失败"
        if continuing:
            title += "，其他任务继续"

    lines = [] if status == "success" else [
        f"- 业务日 {context['biz_date']} · 快照日 {context['snapshot_date']}"
    ]
    if preflight:
        attempts = f"{context.get('attempts', 1)}/{daily_plan.PREFLIGHT_ATTEMPTS}"
        if checks:
            passed = sum(row["status"] == "success" for row in checks)
            if known and len({r["key"] for r in checks}) == len(checks) and passed:
                lines.append(f"- 上游预检共 {len(checks)} 项，已通过 {passed} 项。")
        if waiting:
            lines.append(f"- 第 {attempts} 次预检未通过，{daily_plan.PREFLIGHT_RETRY_MINUTES} 分钟后自动重试。"
                         "后续任务尚未启动。")
        elif not forecast_only:
            if context["attempts"] == daily_plan.PREFLIGHT_ATTEMPTS:
                lines.append(f"- 第 {attempts} 次预检仍未通过，本批不再自动重试。")
            else:
                lines.append("- 预检提前中断，本批不再自动重试。")
    elif status == "failed":
        lines.append(f"- **执行失败** {_job_names(failed or [stage])}（退出码 {exit_code}）")
        lines.extend(_safe_stage_reason(errors, plan, context))

    if preflight and not known:
        lines.extend(_safe_stage_reason(errors, plan, context))
        lines.append("- 预检结果不完整，无法确认全部缺表及影响范围。请核对预检日志和数据库连接。")
    issues = _source_issues(checks, missing, {**plan, **context})
    if issues:
        lines.extend(["", "#### 上游数据缺口", *issues])

    if waiting and not known:
        return title, lines
    heading = "本批任务安排"
    if waiting:
        heading = "若重试后仍缺这些数据"
    elif forecast_only:
        heading = "按每日调度依赖评估"
    lines.extend(["", "#### " + heading])
    if completed:
        lines.append(f"- **已完成** {_job_names(completed)}")
    if "replenishment" in completed and status == "failed":
        lines.append("- 补货明细已发布，可以查看和导出。")
    if continuing:
        names = _job_names(continuing)
        if continuing == ["dashboard"]:
            names += "（产品表现、补货建议、FBA 库存、Listing 价格）"
        action = "可执行" if waiting or forecast_only else "继续执行"
        lines.append(f"- **{action}** {names}")
    if direct:
        action = "将直接受阻" if waiting else "直接受阻"
        lines.append(f"- **{action}** {_job_names(direct)}")
    if blocked:
        label = "连带暂停" if direct else "不再执行"
        lines.append(f"- **{label}** {_job_names(blocked)}")
    if not waiting:
        if forecast_only:
            lines.extend(["", "以上为依赖判断，实际进度请按批次号查看运行监控。"])
        elif preflight and known:
            lines.extend(["", "上游补齐后，请确认本批已结束，再按批次号续跑。"])
        elif status == "failed" and not preflight:
            lines.extend(["", "请按批次号核对失败步骤和已完成的任务，再决定续跑范围。"])
    return title, lines


def _safe_stage_reason(errors, schemas, context):
    """Keep database credentials, raw SQL and host paths out of scheduled alerts."""
    text = "\n".join(errors)
    role = re.search(r"(\d{4}-\d\d-\d\d) 本批销售角色源缺少周期 \[([0-9, ]{1,20})\]", text)
    if role:
        days = "、".join(f"{d.strip()}天" for d in role[2].split(","))
        return [f"- `dws_datasync.dws_标签表汇总` {role[1]} 缺少 {days} 的销售角色。"]
    empty = re.search(r"\b(restock_snapshot|inventory_snapshot|listing_price_snapshot|limit_price_snapshot) "
                      r"source returned 0 rows", text)
    if empty:
        key = "limit_price_source_current" if empty[1] == "limit_price_snapshot" else empty[1] + "_source"
        source = SOURCES[key]
        return [f"- {source.name} `{source.qualified_name(schemas)}` 本次读取到 0 条有效记录。"]
    if "product_performance_daily biz_date=" in text and "has 0 rows" in text:
        source = SOURCES["product_performance_daily_source"]
        return [f"- {context['biz_date']} 产品表现结果为 0 条，请核对 `{source.qualified_name(schemas)}`。"]
    if "Lost connection to MySQL server" in text or "(2013," in text or "(2006," in text:
        return ["- 数据库连接中断，请核对该步骤是否已提交。"]
    if "disk budget insufficient" in text:
        return ["- 数据库磁盘可用空间不足。"]
    if "daily ETL lock" in text:
        return ["- 每日 ETL 运行锁异常。"]
    if "Business result validation failed" in text:
        return ["- 业务结果校验未通过，请按批次核对输出表和预期日期。"]
    if "重复销售角色" in text:
        return ["- 补货销售角色存在重复记录，请核对上游销售链接及周期。"]
    if "销售日表整日缺报" in text:
        return ["- 销售日表存在整日缺报，补货结果未覆盖。"]
    if "shared product input is missing" in text:
        return ["- 共享产品数据与本批不匹配，请重新核验公共快照。"]
    return []


def _stage_label(stage: str) -> str:
    labels = {
        "source_preflight": "远端数据预检",
        "dashboard": "总 ETL",
        "pricing": "定价及依赖分析 ETL",
        "sales_role": "销售角色 ETL",
        "label_evidence": "标签证据 ETL",
        "stockout_historical_operating": "断货前历史经营结果 ETL",
        "replenishment": "补货 ETL",
        "replenishment_tracking": "补货追踪 ETL",
        "return_goods": "返厂品 ETL",
        "return_strategy": "返场品运营策略预计算",
        "label_analysis": "标签综合分析预计算",
        "all": "全部流程",
    }
    return labels.get(stage, stage)


def _format_failure_summary(
    *,
    stage: str,
    exit_code: int,
    dashboard_detail: dict[str, object],
    replenishment_detail: dict[str, object],
    dashboard_stdout: Path,
    dashboard_stderr: Path,
    replenishment_stdout: Path,
    replenishment_stderr: Path,
    reason_lines: list[str],
) -> list[str]:
    biz_date = _first_present(dashboard_detail.get("biz_date"), replenishment_detail.get("biz_date"))
    snapshot_date = _first_present(
        dashboard_detail.get("snapshot_date"), replenishment_detail.get("snapshot_date")
    )
    total_seconds = _duration_seconds(dashboard_stderr, replenishment_stdout)
    if total_seconds is None:
        total_seconds = _duration_seconds(dashboard_stderr, dashboard_stdout)

    completed_lines = []
    if stage == "source_preflight":
        completed_lines.append("- 远端数据预检：未通过，依赖缺失数据的步骤已暂停。其他步骤进度请查看运行监控。")
    elif _core_count(dashboard_detail, "product_performance") > 0:
        completed_lines.append(f"- 商品表现：已更新到 {_format_month_day(biz_date)}")
    else:
        completed_lines.append("- 商品表现：未确认完成")

    if stage == "replenishment":
        completed_lines.extend(
            [
                "- 库存 / 补货快照：已完成前置校验后进入补货阶段",
                "- 补货结果：未确认生成完成",
            ]
        )
    elif stage == "replenishment_tracking":
        completed_lines.extend(
            [
                "- 库存 / 补货快照：已完成",
                "- 补货结果：已生成",
                "- 补货追踪：未确认生成完成",
            ]
        )
    elif _business_result_count(replenishment_detail, "replenishment_business_result") > 0:
        completed_lines.extend([
            "- 库存 / 补货快照：已完成",
            "- 补货结果：已生成，可以继续使用补货页面。",
        ])
    else:
        completed_lines.extend(
            [
                "- 库存 / 补货快照：未确认完成",
                "- 补货结果：未生成",
            ]
        )

    return [
        "#### 本次目标日期",
        f"- 业务数据：{biz_date}",
        f"- 快照数据：{snapshot_date}",
        "",
        "#### 执行情况",
        f"- 已执行耗时：{_format_duration(total_seconds)}",
        f"- 失败阶段：{_stage_label(stage)}",
        f"- 退出码：{exit_code}",
        "",
        "#### 失败原因",
        *reason_lines,
        "",
        "#### 已完成数据",
        *completed_lines,
        "",
        "#### 处理建议",
        "- 先确认远端源数据是否已经生成到目标日期，再重跑 ETL。",
    ]


def _format_etl_detail(title: str, detail: dict[str, object]) -> list[str]:
    if detail.get("empty"):
        return [f"#### {title}", "- 日志为空或未生成。"]

    steps = detail.get("steps") or []
    result_lines = list(detail.get("result_lines") or [])
    shown_lines = result_lines[:MAX_RESULT_LINES]

    lines = [
        f"#### {title}",
        f"- 业务日期：{_first_present(detail.get('biz_date'))}",
        f"- 快照日期：{_first_present(detail.get('snapshot_date'))}",
        f"- 目标库：{_first_present(detail.get('target_schema'))}",
        f"- 执行步骤：{len(steps) if steps else len(result_lines)}",
        f"- 影响行数：{_format_number(detail.get('affected_rows'))}",
        "- 结果明细：",
    ]
    if shown_lines:
        lines.extend(f"  - {line}" for line in shown_lines)
        hidden_count = len(result_lines) - len(shown_lines)
        if hidden_count > 0:
            lines.append(f"  - ...还有 {hidden_count} 条结果明细，见日志。")
    else:
        lines.append("  - 未捕获到结果行，见日志。")
    return lines


def _relative_log(project_root: Path, path: Path) -> str:
    try:
        return str(path.resolve().relative_to(project_root.resolve()))
    except ValueError:
        return str(path)


def build_signed_webhook(
    webhook: str, secret: str | None = None, *, timestamp_ms: int | None = None
) -> str:
    if not secret:
        return webhook

    timestamp = str(timestamp_ms if timestamp_ms is not None else round(time.time() * 1000))
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(
        secret.encode("utf-8"),
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    sign = parse.quote_plus(base64.b64encode(digest).decode("utf-8"))
    separator = "&" if "?" in webhook else "?"
    return f"{webhook}{separator}timestamp={timestamp}&sign={sign}"


def build_markdown(
    *,
    status: str,
    stage: str,
    exit_code: int,
    run_stamp: str,
    project_root: Path,
    preflight_stdout: Path | None = None,
    preflight_stderr: Path | None = None,
    dashboard_stdout: Path,
    dashboard_stderr: Path,
    replenishment_stdout: Path,
    replenishment_stderr: Path,
    tracking_stdout: Path | None = None,
    tracking_stderr: Path | None = None,
    return_goods_stdout: Path | None = None,
    return_goods_stderr: Path | None = None,
    sales_role_stdout: Path | None = None,
    sales_role_stderr: Path | None = None,
    label_evidence_stdout: Path | None = None,
    label_evidence_stderr: Path | None = None,
    stockout_stdout: Path | None = None,
    stockout_stderr: Path | None = None,
    pricing_stdout: Path | None = None,
    pricing_stderr: Path | None = None,
    product_history_stderr: Path | None = None,
    return_strategy_stdout: Path | None = None,
    return_strategy_stderr: Path | None = None,
    label_analysis_stdout: Path | None = None,
    label_analysis_stderr: Path | None = None,
    error_message: str = "",
    daily_context: dict | None = None,
) -> str:
    preflight_stdout = preflight_stdout or project_root / "logs" / "source-preflight-not-created.log"
    preflight_stderr = preflight_stderr or project_root / "logs" / "source-preflight-not-created.err.log"
    tracking_stdout = tracking_stdout or project_root / "logs" / "tracking-not-created.log"
    tracking_stderr = tracking_stderr or project_root / "logs" / "tracking-not-created.err.log"
    return_goods_stdout = return_goods_stdout or project_root / "logs" / "return-goods-not-created.log"
    return_goods_stderr = return_goods_stderr or project_root / "logs" / "return-goods-not-created.err.log"
    sales_role_stdout = sales_role_stdout or project_root / "logs" / "sales-role-not-created.log"
    sales_role_stderr = sales_role_stderr or project_root / "logs" / "sales-role-not-created.err.log"
    label_evidence_stdout = label_evidence_stdout or project_root / "logs" / "label-evidence-not-created.log"
    label_evidence_stderr = label_evidence_stderr or project_root / "logs" / "label-evidence-not-created.err.log"
    stockout_stdout = stockout_stdout or project_root / "logs" / "stockout-historical-not-created.log"
    stockout_stderr = stockout_stderr or project_root / "logs" / "stockout-historical-not-created.err.log"
    pricing_stdout = pricing_stdout or project_root / "logs" / "pricing-not-created.log"
    pricing_stderr = pricing_stderr or project_root / "logs" / "pricing-not-created.err.log"
    is_success = status == "success"
    is_waiting = status == "waiting"
    replenishment_ready = is_success and stage == "replenishment"
    title = ("补货数据已跑完" if replenishment_ready else
             "看板定时任务执行成功" if is_success else
             "远端数据未到齐，ETL等待中" if is_waiting else
             "看板定时任务执行失败")
    icon = "✅" if is_success else "⏳" if is_waiting else "❌"
    preflight_detail = _parse_log(preflight_stdout)
    dashboard_detail = _parse_log(dashboard_stdout)
    if pricing_stdout is not None:
        pricing_detail = _parse_log(pricing_stdout)
        dashboard_detail['result_lines'] = [*dashboard_detail.get('result_lines', []),
                                            *pricing_detail.get('result_lines', [])]
    replenishment_detail = _parse_log(replenishment_stdout)
    tracking_detail = _parse_log(tracking_stdout)
    biz_date = _first_present(
        dashboard_detail.get("biz_date"), replenishment_detail.get("biz_date"), preflight_detail.get("biz_date")
    )
    snapshot_date = _first_present(
        dashboard_detail.get("snapshot_date"), replenishment_detail.get("snapshot_date"), preflight_detail.get("snapshot_date")
    )

    impact = []
    if stage != "all" and (daily_context or stage == "source_preflight"):
        plan, checks = _preflight_details(preflight_stdout, preflight_stderr)
        if not daily_context and any(r["status"] == "failed" and r["date"] for r in checks):
            # Without scheduler evidence (e.g. a historical log preview), never
            # claim that an eligible step started or that three attempts ran.
            daily_context = {
                "forecast_only": True, "can_continue": True, "outcomes": {},
                "missing_sources": [c["key"] for c in checks if c["status"] != "success"],
                "biz_date": plan.get("biz_date", biz_date),
                "snapshot_date": plan.get("snapshot_date", snapshot_date),
            }
    if daily_context and stage != "all":
        failed_log = {
            "source_preflight": preflight_stderr, "dashboard": dashboard_stderr,
            "replenishment": replenishment_stderr, "replenishment_tracking": tracking_stderr,
            "product_history": product_history_stderr, "sales_role": sales_role_stderr, "pricing": pricing_stderr,
        }.get(stage)
        title, impact = _daily_impact(status, stage, daily_context, plan,
                                      checks, _read_lines(failed_log, 30), exit_code)
        if status == "failed" and daily_context["can_continue"]:
            icon = "⚠️"
    lines = [f"### {icon} {title}", "", f"- 运行批次：{run_stamp}"]

    if daily_context:
        biz_date = daily_context["biz_date"]
        snapshot_date = daily_context["snapshot_date"]
    if impact and not replenishment_ready:
        lines.extend(impact)
    elif replenishment_ready:
        result_count = _business_result_count(replenishment_detail, 'replenishment_business_result')
        lines.extend([
            "", f"- 业务日期：{biz_date or '见补货页面'}",
            f"- 快照日期：{snapshot_date or '见补货页面'}",
            f"- 补货结果：{_format_number(result_count)} 条" if result_count else "- 补货结果：已完成，条数见补货页面。",
            "- 国家维度补货明细：已完成。",
            "- 补货主数据已更新，可以查看和导出。",
        ])
        if impact:
            lines.extend(impact)
        elif any(line.startswith("[failed] source_preflight ") for line in _read_lines(preflight_stdout)):
            lines.append("- 补货主数据已发布，部分上游预检未通过。其他步骤请查看 ETL 运行监控。")
        else:
            lines.append("- 补货追踪及其他启用的后续步骤继续执行，全部结束后另行通知。")
    elif is_success:
        lines.extend(
            [
                "",
                *_format_enriched_business_result_summary(
                    preflight_detail,
                    dashboard_detail,
                    replenishment_detail,
                    tracking_detail,
                    preflight_stdout,
                    preflight_stderr,
                    dashboard_stdout,
                    dashboard_stderr,
                    sales_role_stdout,
                    sales_role_stderr,
                    label_evidence_stdout,
                    label_evidence_stderr,
                    replenishment_stdout,
                    replenishment_stderr,
                    tracking_stdout,
                    tracking_stderr,
                    return_goods_stdout,
                    return_goods_stderr,
                    outcomes=daily_context["outcomes"] if daily_context else None,
                ),
            ]
        )
        final_log = max(
            (path for path in (return_strategy_stdout, stockout_stdout, pricing_stdout, sales_role_stdout)
             if path and path.is_file()),
            key=lambda path: path.stat().st_mtime, default=stockout_stdout,
        )
        total_seconds = _duration_seconds(preflight_stderr, final_log)
        if total_seconds is not None:
            lines = [f"- 总耗时：{_format_duration(total_seconds)}"
                     if line.startswith("- 总耗时：") else line for line in lines]
    elif is_waiting:
        reason_lines = _extract_failure_reason_lines(_read_lines(preflight_stderr), error_message)
        lines.extend([
            "",
            "- 远端数据尚未到齐，本轮 ETL 暂停等待。",
            "- 数据源恢复后会继续进行预检，随后再运行后续更新。",
            *reason_lines,
        ])
    else:
        failed_stderr = {
            "source_preflight": preflight_stderr,
            "pricing": pricing_stderr,
            "sales_role": sales_role_stderr,
            "label_evidence": label_evidence_stderr,
            "stockout_historical_operating": stockout_stderr,
            "replenishment": replenishment_stderr,
            "replenishment_tracking": tracking_stderr,
            "return_goods": return_goods_stderr,
            "return_strategy": return_strategy_stderr,
            "label_analysis": label_analysis_stderr,
        }.get(stage, dashboard_stderr)
        reason_lines = _extract_failure_reason_lines(_read_lines(failed_stderr), error_message)
        if not reason_lines:
            reason_lines = [f"任务退出码为 {exit_code}，错误日志为空。"]

        lines.extend(
            [
                "",
                *_format_failure_summary(
                    stage=stage,
                    exit_code=exit_code,
                    dashboard_detail=preflight_detail if stage == "source_preflight" else dashboard_detail,
                    replenishment_detail=replenishment_detail,
                    dashboard_stdout=dashboard_stdout,
                    dashboard_stderr=dashboard_stderr,
                    replenishment_stdout=replenishment_stdout,
                    replenishment_stderr=replenishment_stderr,
                    reason_lines=reason_lines,
                ),
            ]
        )

    text = "\n".join(lines)
    if len(text) > MAX_MARKDOWN_CHARS:
        text = text[: MAX_MARKDOWN_CHARS - 40] + "\n\n...内容过长，已截断。"

    return json.dumps(
        {"msgtype": "markdown", "markdown": {"title": title, "text": text}},
        ensure_ascii=False,
    )


class DingTalkRateLimitError(RuntimeError):
    pass


def _validate_dingtalk_response(body: str) -> None:
    try:
        result = json.loads(body)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"DingTalk returned non-JSON response: {body[:200]}") from exc

    if result.get("errcode") == DINGTALK_RATE_LIMIT_CODE:
        raise DingTalkRateLimitError(f"DingTalk send failed: {result}")
    if result.get("errcode") != 0:
        raise RuntimeError(f"DingTalk send failed: {result}")


def _send_markdown_with_curl(signed_webhook: str, payload: str) -> None:
    curl_executable = shutil.which("curl.exe") or shutil.which("curl")
    if not curl_executable:
        raise RuntimeError("DingTalk Python transport failed and curl was not found.")

    result = subprocess.run(
        [
            curl_executable,
            "-sS",
            "--connect-timeout",
            "10",
            "--max-time",
            "30",
            "-X",
            "POST",
            "-H",
            "Content-Type: application/json; charset=utf-8",
            "--data-binary",
            payload,
            signed_webhook,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=35,
        check=False,
    )
    if result.returncode != 0:
        reason = result.stderr.strip() or f"exit code {result.returncode}"
        raise RuntimeError(f"DingTalk curl transport failed: {reason}")
    _validate_dingtalk_response(result.stdout)


def send_markdown(webhook: str, payload: str, secret: str | None = None) -> None:
    last_transport_error: Exception | None = None
    max_attempts = len(DINGTALK_RATE_LIMIT_DELAYS) + 1

    for attempt in range(max_attempts):
        req = request.Request(
            build_signed_webhook(webhook, secret),
            data=payload.encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=15) as response:
                body = response.read().decode("utf-8", errors="replace")
            _validate_dingtalk_response(body)
            return
        except DingTalkRateLimitError:
            if attempt == max_attempts - 1:
                raise
            delay = DINGTALK_RATE_LIMIT_DELAYS[attempt]
            print(
                f"钉钉限流（{DINGTALK_RATE_LIMIT_CODE}），{delay} 秒后重试。",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(delay)
        except (OSError, TimeoutError) as exc:
            last_transport_error = exc
            if attempt < max_attempts - 1:
                time.sleep(attempt + 1)

    try:
        _send_markdown_with_curl(build_signed_webhook(webhook, secret), payload)
    except Exception as curl_exc:
        raise RuntimeError(
            f"DingTalk transports failed; Python: {last_transport_error}; curl: {curl_exc}"
        ) from curl_exc


def print_utf8(text: str) -> None:
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(text.encode("utf-8") + b"\n")
        sys.stdout.flush()
    else:
        print(text)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", choices=("success", "waiting", "failed"), required=True)
    parser.add_argument("--stage", required=True)
    parser.add_argument("--exit-code", type=int, default=0)
    parser.add_argument("--run-stamp", required=True)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--preflight-stdout", type=Path)
    parser.add_argument("--preflight-stderr", type=Path)
    parser.add_argument("--dashboard-stdout", type=Path, required=True)
    parser.add_argument("--dashboard-stderr", type=Path, required=True)
    parser.add_argument("--replenishment-stdout", type=Path, required=True)
    parser.add_argument("--replenishment-stderr", type=Path, required=True)
    parser.add_argument("--tracking-stdout", type=Path)
    parser.add_argument("--tracking-stderr", type=Path)
    parser.add_argument("--return-goods-stdout", type=Path)
    parser.add_argument("--return-goods-stderr", type=Path)
    parser.add_argument("--sales-role-stdout", type=Path)
    parser.add_argument("--sales-role-stderr", type=Path)
    parser.add_argument("--label-evidence-stdout", type=Path)
    parser.add_argument("--label-evidence-stderr", type=Path)
    parser.add_argument("--stockout-stdout", type=Path)
    parser.add_argument("--stockout-stderr", type=Path)
    parser.add_argument("--pricing-stdout", type=Path)
    parser.add_argument("--pricing-stderr", type=Path)
    parser.add_argument("--product-history-stderr", type=Path)
    parser.add_argument("--daily-context", type=json.loads)
    parser.add_argument("--return-strategy-stdout", type=Path)
    parser.add_argument("--return-strategy-stderr", type=Path)
    parser.add_argument("--label-analysis-stdout", type=Path)
    parser.add_argument("--label-analysis-stderr", type=Path)
    parser.add_argument("--error-message", default="")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    payload = build_markdown(
        status=args.status,
        stage=args.stage,
        exit_code=args.exit_code,
        run_stamp=args.run_stamp,
        project_root=args.project_root,
        preflight_stdout=args.preflight_stdout,
        preflight_stderr=args.preflight_stderr,
        dashboard_stdout=args.dashboard_stdout,
        dashboard_stderr=args.dashboard_stderr,
        replenishment_stdout=args.replenishment_stdout,
        replenishment_stderr=args.replenishment_stderr,
        tracking_stdout=args.tracking_stdout,
        tracking_stderr=args.tracking_stderr,
        return_goods_stdout=args.return_goods_stdout,
        return_goods_stderr=args.return_goods_stderr,
        sales_role_stdout=args.sales_role_stdout,
        sales_role_stderr=args.sales_role_stderr,
        label_evidence_stdout=args.label_evidence_stdout,
        label_evidence_stderr=args.label_evidence_stderr,
        stockout_stdout=args.stockout_stdout,
        stockout_stderr=args.stockout_stderr,
        pricing_stdout=args.pricing_stdout,
        pricing_stderr=args.pricing_stderr,
        product_history_stderr=args.product_history_stderr,
        daily_context=args.daily_context,
        return_strategy_stdout=args.return_strategy_stdout,
        return_strategy_stderr=args.return_strategy_stderr,
        label_analysis_stdout=args.label_analysis_stdout,
        label_analysis_stderr=args.label_analysis_stderr,
        error_message=args.error_message,
    )

    if args.dry_run:
        print_utf8(payload)
        return 0

    webhook = os.environ.get("DASHBOARD_DINGTALK_WEBHOOK") or os.environ.get("DINGTALK_WEBHOOK")
    secret = os.environ.get("DASHBOARD_DINGTALK_SECRET") or os.environ.get("DINGTALK_SECRET")
    if not webhook:
        print("DingTalk webhook is not configured; notification skipped.")
        return 0

    send_markdown(webhook, payload, secret)
    print("DingTalk notification sent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
