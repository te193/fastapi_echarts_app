"""Read-only projection of the runner's bounded summaries. Never return log lines or file paths."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
import json
import math
import os
from pathlib import Path
import re
from statistics import mean

from dashboard_core.daily_plan import JOBS, REPLENISHMENT_UNITS
from dashboard_core.runtime import log_dir, version

ZONE = timezone(timedelta(hours=8))
STAMP = re.compile(r"[0-9]{8}_[0-9]{6}")
SOURCES = {
    "product_performance_daily_source": ("产品表现", "lx_statistics_product_performance"),
    "restock_snapshot_source": ("补货建议", "etl_dispose_lx_replenishment_suggest_restocking"),
    "inventory_snapshot_source": ("FBA 库存", "etl_dispose_lx_storage_fba_warehouse_detail"),
    "listing_price_snapshot_source": ("Listing 价格", "lx_sales_mws_listing"),
    "limit_price_source_current": ("定价数据", "在库节点_输出定价表"),
    "dws_product_operation_status_daily": ("运营状态", "dws_product_operation_status_daily"),
    "dws_product_new_product_purchase_advice": ("新品采购建议", "dws_product_new_product_purchase_advice"),
    "regular_sales_role_source": ("补货销售角色", "dws_标签表汇总"),
}
UNITS = {
    "product_performance_daily": "产品表现", "restock_snapshot": "补货建议",
    "inventory_snapshot": "库存快照", "listing_price_snapshot": "Listing 价格",
    "disabled_store_sync": "区域禁补", "clearance_list_sync": "清货名单",
    "listing_basic_sync": "Listing 基础信息", "order_profit_source_sync": "订单利润",
    "supplier_moq_sync": "最小起订量", "salable_days_stat": "可售天数",
    "replenishment_business_result": "补货结果", "country_metrics": "国家表现",
    "regular_replenishment": "常规补货", "trial_fixed_replenishment": "新品试销",
    "limit_price_snapshot": "定价快照", "sales_spike_refresh": "销量异常检查",
    "replenishment_result": "补货结果", "moq_gating": "起订量检查",
}
EVENTS = {
    "preflight_attempt": "正在预检", "preflight_wait": "等待 15 分钟后重试",
    "source_delta_copy": "同步变化记录", "source_progress": "同步上游数据",
    "source_partition_plan": "识别变更分区", "source_partition_reconciled": "核对变更分区",
    "source_incremental_complete": "增量同步完成", "shared_product_ready": "公共产品数据已就绪",
}
STATES = {"running", "success", "failed", "warning", "skipped", "reused"}
NOTICE = {"sent", "failed", "skipped", "sending", "inherited"}


def number(value):
    return value if type(value) in (int, float) and 0 <= value <= 10**12 and math.isfinite(value) else None


def _file(path, limit=262144):
    try:
        if path.is_symlink():
            return ""
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - limit))
            return stream.read(limit).decode("utf-8-sig", errors="replace")
    except OSError:
        return ""


def _json(path, stamp):
    try:
        row = json.loads(_file(path))
        if isinstance(row, dict) and row.get("run_stamp") == stamp:
            return row
    except (ValueError, RecursionError):
        pass
    return {}


def _time(value):
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            return parsed.astimezone(ZONE) if parsed.tzinfo else parsed.replace(tzinfo=ZONE)
        except (ValueError, OverflowError):
            pass
    return None


def _iso(value):
    parsed = _time(value)
    return parsed.isoformat(timespec="seconds") if parsed else None


def _status(row, now):
    state = row.get("status", "")
    if not isinstance(state, str) or state not in STATES:
        return "unknown"
    if state == "running":
        heartbeat = _time(row.get("observer_heartbeat_at_utc") or row.get("started_at"))
        if not heartbeat or (now-heartbeat).total_seconds() > 180:
            return "stale"
    return state


def _preflight(text):
    result = []
    for line in text.splitlines():
        match = re.match(r"^\[(success|failed|skipped)\] source_preflight (\w+):", line)
        if not match or match[2] not in SOURCES:
            continue
        name, table = SOURCES[match[2]]
        count = re.search(r"\brows=(\d{1,12})", line)
        day = re.search(r"required_date=(\d{4}-\d\d-\d\d)", line)
        periods = re.search(r"就绪周期=(\d/\d)", line)
        missing = re.search(r"缺失周期=([0-9天,]+)", line)
        expected = re.search(r"302应匹配=(\d+)\s+缺失=(\d+)\s+重复=(\d+)\s+无效键=(\d+)", line)
        note = ""
        if match[1] == "skipped":
            note = "需先取得运营状态"
        if missing:
            note = f"缺少 {missing[1].replace(',', '、')}"
        if expected:
            note = f"应匹配 {expected[1]}，缺失 {expected[2]}，重复 {expected[3]}，无效键 {expected[4]}"
        result.append(dict(key=match[2], name=name, table=table, status=match[1], note=note,
                           date=day[1] if day else None, rows=int(count[1]) if count else None,
                           periods=periods[1] if periods else None))
    return result


def _problem(key, errors, checks):
    if key == "source_preflight":
        failed = [f"{row['name']}（{row['table']}）{row['note']}" for row in checks if row["status"] == "failed"]
        if failed:
            return "、".join(failed) + "。请先核对目标日期和上游数据。"
    missing = re.search(r"(\d{4}-\d\d-\d\d) 本批销售角色源缺少周期 \[([0-9, ]{1,20})\]", errors)
    if missing:
        periods = "、".join(s.strip() for s in missing[2].split(","))
        return f"{missing[1]} 的 dws_标签表汇总 缺少 {periods} 天销售角色，补货结果未覆盖。"
    if "shared product input is missing" in errors:
        return "共享产品数据与当前批次不匹配，需要重新核验公共快照。"
    if "OperationalError: (2013," in errors or "OperationalError: (2006," in errors:
        return "数据库连接在执行过程中断，请检查连接及该步骤的提交情况。"
    if "disk budget insufficient" in errors:
        return "数据库磁盘可用空间不足，任务暂停。"
    if "daily ETL lock" in errors:
        return "任务锁异常，已停止后续写入。"
    return "执行未完成，请按批次号核对本机日志。"


def _progress(data):
    event = data.get("event")
    unit = data.get("unit")
    if not isinstance(event, str) or not isinstance(unit, (str, type(None))):
        return None
    if event in ("replenishment_sql", "replenishment_stage"):
        label = REPLENISHMENT_UNITS.get(unit)
    elif event == "step_result":
        unit_name = UNITS.get(unit)
        label = f"已完成{unit_name}" if unit_name else None
    else:
        label = EVENTS.get(event)
    if not label:
        return None
    return dict(label=label, rows=number(data.get("rows")), done=number(data.get("done")),
                total=number(data.get("total")))


def _notifications(records):
    result = []
    for row in records if isinstance(records, list) else ():
        if not isinstance(row, dict):
            continue
        if (row.get("stage") in (*JOBS, "all") and row.get("status") in ("success", "waiting", "failed")
                and isinstance(row.get("state"), str) and row.get("state") in NOTICE):
            result.append(dict(stage=JOBS[row["stage"]].label if row["stage"] in JOBS else "全部任务",
                               status=row["status"], state="unknown" if row.get("delivery") == "unknown" else row["state"]))
    return result


class Monitor:
    def __init__(self, folder=None, *, now=lambda: datetime.now(ZONE)):
        self.folder = Path(folder or log_dir(Path(__file__).resolve().parents[2]))
        self.progress = Path(os.getenv("DASHBOARD_PROGRESS_DIR") or self.folder)
        self.now = now

    def _runs(self):
        found = []
        for file in sorted(self.folder.glob("etl_run_summary_*.json"), reverse=True)[:128]:
            stamp = file.stem.removeprefix("etl_run_summary_")
            if not STAMP.fullmatch(stamp):
                continue
            row = _json(file, stamp)
            if (row.get("dry_run") is not False or not _time(row.get("started_at"))
                    or not isinstance(row.get("steps"), list)):
                continue
            if row.get("status") == "running":
                live = _json(self.progress / f"etl_run_progress_{stamp}.json", stamp)
                row["observer_heartbeat_at_utc"] = live.get("observer_heartbeat_at_utc")
            found.append(row)
            if len(found) == 30:
                break
        return found

    def read(self, stamp=""):
        now = self.now()
        reports = self._runs()
        choices = [dict(run_stamp=r["run_stamp"], started_at=_iso(r["started_at"]),
                        status=_status(r, now), seconds=number(r.get("elapsed_seconds"))) for r in reports]
        result = dict(release=version(), observed_at=_iso(now.isoformat()), history=choices, run=None)
        if stamp and not any(r["run_stamp"] == stamp for r in reports):
            raise LookupError("未找到该运行批次")
        if not reports:
            return result
        stamp = stamp or reports[0]["run_stamp"]
        row = next(r for r in reports if r["run_stamp"] == stamp)
        progress = _json(self.progress / f"etl_run_progress_{stamp}.json", stamp)
        status = _status(row, now)
        check_log = _file(self.folder / f"etl_source_preflight_run_{stamp}.log")
        checks = _preflight(check_log)
        steps = {s.get("key"): s for s in row["steps"] if isinstance(s, dict) and isinstance(s.get("key"), str)}
        blocked = row.get("blocked") or {}
        if not isinstance(blocked, dict):
            blocked = {}
        active = status in ("running", "stale")
        issues, timeline = [], []
        live = progress.get("steps") or {}
        if not isinstance(live, dict):
            live = {}
        for key, job in JOBS.items():
            detail = live[key] if isinstance(live.get(key), dict) else {}
            s = steps.get(key) or detail
            state = s.get("status")
            if not isinstance(state, str) or state not in STATES:
                state = "blocked" if key in blocked or status == "failed" else ("pending" if active else "skipped")
            if state == "running" and status != "running":
                state = "stale"
            if state == "failed":
                errors = _file(self.folder / f"{job.prefix}_{stamp}.err.log", 16384)
                issues.append(dict(step=job.label, reason=_problem(key, errors, checks)))
            samples = [number(step.get("elapsed_seconds")) for item in reports if item["run_stamp"] < stamp
                       for step in item["steps"] if isinstance(step, dict) and step.get("key") == key
                       and step.get("status") == "success"]
            samples = [v for v in samples if v is not None][:7]
            reasons = blocked[key] if isinstance(blocked.get(key), list) else []
            why = [JOBS[n].label if n in JOBS else SOURCES[n][0] for n in reasons
                   if isinstance(n, str) and (n in JOBS or n in SOURCES)]
            business = detail.get("business_progress") or {}
            timeline.append(dict(key=key, name=job.label, status=state, blocked_by=why,
                                 started_at=_iso(s.get("started_at") or s.get("started_at_utc")),
                                 seconds=number(s.get("elapsed_seconds")), attempts=number(s.get("attempts")),
                                 progress=_progress(business) if isinstance(business, dict) else None,
                                 avg=round(mean(samples), 1) if samples else None, samples=len(samples)))
        dates = {}
        for name in ("snapshot_date", "biz_date"):
            logged = re.search(rf"\b{name}\s*:\s*(\d{{4}}-\d\d-\d\d)", check_log)
            dates[name] = (row.get(name) if re.fullmatch(r"\d{4}-\d\d-\d\d", str(row.get(name))) else
                           logged[1] if logged else None)
        if status == "stale":
            issues.append(dict(step="监控信号中断", reason="已超过 3 分钟没有收到运行心跳，暂时无法确认任务是否仍在执行。"))
        if status == "failed" and not issues:
            issues.append(dict(step="任务调度", reason="批次未正常结束，请核对调度日志。"))
        elapsed = number(progress.get("elapsed_seconds")) if active else None
        if elapsed is None:
            elapsed = number(row.get("elapsed_seconds"))
        recovery = live.get("recovery_check")
        if active:
            next(choice for choice in choices if choice["run_stamp"] == stamp)["seconds"] = elapsed
        origin = row.get("resumed_from")
        release = row.get("release", "")
        checkpoint = row.get("checkpoint") or {}
        result["run"] = dict(run_stamp=stamp, status=status, started_at=_iso(row.get("started_at")),
            finished_at=_iso(row.get("finished_at")), seconds=elapsed, issues=issues, checks=checks,
            heartbeat=_iso(progress.get("observer_heartbeat_at_utc")), timeline=timeline,
            resumed_from=origin if STAMP.fullmatch(str(origin)) else None,
            release=release if re.fullmatch(r"[0-9a-f]{20}|dev", str(release)) else None,
            recovery_check=bool(active and isinstance(recovery, dict) and recovery.get("status") == "running"),
            can_validate=bool(status in ("failed","stale") and isinstance(checkpoint, dict)
                              and checkpoint.get("local") and checkpoint.get("inputs")),
            notifications=_notifications(row.get("notifications") or []), **dates)
        return result
