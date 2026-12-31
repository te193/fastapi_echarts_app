"""Read-only projection of the runner's bounded summaries. Never return log lines or file paths."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
import json
import math
import os
from pathlib import Path
import re
import shutil
from statistics import mean

from dashboard_core.daily_plan import JOBS, REPLENISHMENT_UNITS
from dashboard_core.etl_limits import DISK_STARTUP_GIB, DISK_WARNING_GIB, environment_number
from dashboard_core.preflight import SOURCES, preflight_checks
from dashboard_core.runtime import log_dir, version

ZONE = timezone(timedelta(hours=8))
STAMP = re.compile(r"[0-9]{8}_[0-9]{6}")
UNITS = {
    "product_performance_daily": "产品表现", "restock_snapshot": "补货建议",
    "inventory_snapshot": "库存快照", "listing_price_snapshot": "Listing 价格",
    "disabled_store_sync": "区域禁补", "clearance_list_sync": "清货名单",
    "listing_basic_sync": "Listing 基础信息", "order_profit_source_sync": "订单利润",
    "supplier_moq_sync": "最小起订量", "salable_days_stat": "可售天数",
    "country_metrics": "国家表现",
    "regular_replenishment": "常规补货", "trial_fixed_replenishment": "新品试销",
    "limit_price_snapshot": "定价快照", "sales_spike_refresh": "销量异常检查",
    "moq_gating": "起订量检查",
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


def _query_timings(folder, stamp, state, now):
    """Project a bounded log tail. Only approved labels and numeric evidence leave the server."""
    operations = {"select": "查询", "insert": "写入", "replace": "替换", "delete": "删除",
                  "update": "更新", "create": "创建表或索引", "drop": "清理工作表",
                  "alter": "调整表结构", "other": "执行"}
    sides = {"local": "本地", "remote": "远端"}
    records = {}
    for line in _file(folder / f"etl_replenishment_run_{stamp}.log").splitlines():
        if not line.startswith("{") or "replenishment_timing" not in line or len(line) > 512:
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(row, dict) or row.get("stage") != "replenishment_timing":
            continue
        seq, start = row.get("id"), row.get("started_ms")
        if not (type(seq) is int and 0 < seq < 10**9 and type(start) is int and 0 < start < 10**13):
            continue
        name = REPLENISHMENT_UNITS.get(str(row.get("step")))
        action = operations.get(str(row.get("op")))
        side = sides.get(str(row.get("side")))
        status = row.get("status")
        if not (name and action and side and status in ("running", "success", "failed")):
            continue
        if status == "running":
            if state != "running":
                continue  # A stopped process cannot still be executing this statement.
            ms = max(0, int(now.timestamp() * 1000) - start)
        else:
            ms = row.get("elapsed_ms")
            if type(ms) is not int or not 0 <= ms <= 10**12:
                continue
        if row.get("batch") is True:
            action = "批量" + action
        records[seq] = dict(id=seq, label=name, operation=action, side=side, status=status,
                            started_at=datetime.fromtimestamp(start / 1000, ZONE).isoformat(), ms=ms)
    return sorted(records.values(), key=lambda r: (r["status"] == "success", -r["ms"], r["id"]))


def _published_rows(folder, stamp, day, checkpoint):
    """Keep the count tied to this run, even if that day has since been republished."""
    batch = checkpoint.get("publication")
    if batch is not None and not (isinstance(batch, str) and re.fullmatch("[0-9a-f]{32}", batch)):
        return None
    if batch and "result_rows" in checkpoint:
        rows = checkpoint["result_rows"]
        return rows if type(rows) is int and number(rows) is not None else None

    # Older summaries didn't store the count. Match the checked detail to its commit,
    # never to the aggregate affected_rows of the INSERT and DELETE statements.
    if not day:
        return None
    text = _file(folder / f"etl_replenishment_run_{stamp}.log")
    results = list(re.finditer(
        r"^\[success\] replenishment_business_result: snapshot_date=(\d{4}-\d\d-\d\d) rows=(\d{1,12})\r?$",
        text, re.M))
    if len(results) != 1 or results[0][1] != day:
        return None
    commits = list(re.finditer(
        r"^\[success\] replenishment_published: snapshot_date=(\d{4}-\d\d-\d\d) batch_id=([a-f0-9]{32})\r?$",
        text, re.M))
    if batch or commits:
        if len(commits) != 1 or commits[0].start() < results[0].end() or commits[0][1] != day:
            return None
        if batch and commits[0][2] != batch:
            return None
    return int(results[0][2])


def _notifications(records, manual):
    result = []
    for row in records if isinstance(records, list) else ():
        if not isinstance(row, dict):
            continue
        if (row.get("stage") in (*JOBS, "all") and row.get("status") in ("success", "waiting", "failed")
                and isinstance(row.get("state"), str) and row.get("state") in NOTICE):
            item = dict(stage=JOBS[row["stage"]].label if row["stage"] in JOBS else "全部任务",
                        status=row["status"], state="unknown" if row.get("delivery") == "unknown" else row["state"])
            # A confirmed manual receipt replaces only this skipped milestone in the view.
            if (row["stage"] == "replenishment" and row["status"] == "success" and item["state"] == "skipped"
                    and manual.get("manual") is True and manual.get("stage") == "replenishment"
                    and manual.get("status") == "success" and manual.get("state") == "sent"
                    and manual.get("delivery") == "confirmed" and manual.get("http") == 200
                    and type(manual.get("errcode")) is int and manual["errcode"] == 0):
                item.update(state="sent", manual=True)
            result.append(item)
    return result


def _fixed_drive_usage(root):
    """Probe a local fixed volume only. Never open a path supplied by a log."""
    if os.name != "nt":
        return None
    from ctypes import windll
    if windll.kernel32.GetDriveTypeW(root) != 3:  # DRIVE_FIXED
        return None
    return shutil.disk_usage(root)


def _disk_sample(progress):
    disks = progress.get("disks")
    db = disks.get("database") if isinstance(disks, dict) else None
    if not isinstance(db, dict):
        return None, None
    directory = db.get("directory")
    drive = re.match(r"^([A-Za-z]):[\\/]", directory) if isinstance(directory, str) else None
    low = db.get("min_free_bytes")
    return (drive[1].upper() + ":\\" if drive else None,
            low if type(low) is int and 0 <= low < 2**63 else None)


def _disk_capacity(reports, selected, progress, folder, now):
    # The live reading and the seven calendar days always follow the current
    # volume. The selected batch can be much older or from a different disk.
    def gib(value):
        return round(value / 1024**3, 2) if value is not None else None

    today = now.astimezone(ZONE).date()
    days = {today - timedelta(days=i): None for i in range(6, -1, -1)}
    root = None
    for run in reports:
        run_day = _time(run["started_at"]).date()
        if run_day not in days and root:
            continue
        stamp = run["run_stamp"]
        record = progress if stamp == selected else _json(folder / f"etl_run_progress_{stamp}.json", stamp)
        drive, low = _disk_sample(record)
        if not drive:
            continue
        root = root or drive
        if drive == root and low is not None and run_day in days:
            previous = days[run_day]
            days[run_day] = min(previous, low) if previous is not None else low

    result = dict(state="unknown", free_gib=None, total_gib=None, warning_gib=None, startup_gib=None,
                  minimum_gib=gib(_disk_sample(progress)[1]),
                  trend=[dict(day=d.isoformat(), minimum_gib=gib(v)) for d, v in days.items()])
    try:
        result["startup_gib"] = startup = environment_number("DASHBOARD_DISK_STARTUP_MIN_GIB", DISK_STARTUP_GIB)
        result["warning_gib"] = warning = environment_number("DASHBOARD_DISK_WARN_GIB", DISK_WARNING_GIB)
        usage = _fixed_drive_usage(root) if root else None
        if usage and 0 <= usage.free <= usage.total and usage.total > 0:
            state = "blocked" if usage.free < startup * 1024**3 else (
                "warning" if usage.free < warning * 1024**3 else "ok")
            result.update(state=state, free_gib=gib(usage.free), total_gib=gib(usage.total))
    except (OSError, ValueError):
        pass  # An unavailable drive or invalid policy must not hide ETL progress.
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
        result["disk"] = _disk_capacity(reports, stamp, progress, self.progress, now)
        status = _status(row, now)
        check_log = _file(self.folder / f"etl_source_preflight_run_{stamp}.log")
        checks = preflight_checks(check_log)
        steps = {s.get("key"): s for s in row["steps"] if isinstance(s, dict) and isinstance(s.get("key"), str)}
        blocked = row.get("blocked") or {}
        if not isinstance(blocked, dict):
            blocked = {}
        active = status in ("running", "stale")
        issues, timeline, query_timings = [], [], []
        live = progress.get("steps") or {}
        if not isinstance(live, dict):
            live = {}
        dates = {}
        for name in ("snapshot_date", "biz_date"):
            logged = re.search(rf"\b{name}\s*:\s*(\d{{4}}-\d\d-\d\d)", check_log)
            dates[name] = (row.get(name) if re.fullmatch(r"\d{4}-\d\d-\d\d", str(row.get(name))) else
                           logged[1] if logged else None)
        checkpoint = row["checkpoint"] if isinstance(row.get("checkpoint"), dict) else {}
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
            why = [JOBS[n].label if n in JOBS else SOURCES[n].name for n in reasons
                   if isinstance(n, str) and (n in JOBS or n in SOURCES)]
            business = detail.get("business_progress") or {}
            if key == "replenishment" and state in ("running", "success", "failed", "stale"):
                query_timings = _query_timings(self.folder, stamp, state, now)
            if key == "replenishment" and state in ("success", "reused"):
                rows = _published_rows(self.folder, stamp, dates["snapshot_date"], checkpoint)
                label = "已复用补货明细" if state == "reused" else "已发布补货明细"
                info = dict(label=label, rows=rows, done=None, total=None) if rows is not None else None
            else:
                info = _progress(business) if isinstance(business, dict) else None
            timeline.append(dict(key=key, name=job.label, status=state, blocked_by=why,
                                 started_at=_iso(s.get("started_at") or s.get("started_at_utc")),
                                 seconds=number(s.get("elapsed_seconds")), attempts=number(s.get("attempts")),
                                 progress=info,
                                 avg=round(mean(samples), 1) if samples else None, samples=len(samples)))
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
        manual = _json(self.folder / f"dingtalk_notify_run_{stamp}_replenishment_success.manual.json", stamp)
        result["run"] = dict(run_stamp=stamp, status=status, started_at=_iso(row.get("started_at")),
            finished_at=_iso(row.get("finished_at")), seconds=elapsed, issues=issues, checks=checks,
            heartbeat=_iso(progress.get("observer_heartbeat_at_utc")), timeline=timeline,
            query_timings=query_timings,
            resumed_from=origin if STAMP.fullmatch(str(origin)) else None,
            release=release if re.fullmatch(r"[0-9a-f]{20}|dev", str(release)) else None,
            recovery_check=bool(active and isinstance(recovery, dict) and recovery.get("status") == "running"),
            can_validate=bool(status in ("failed","stale")
                              and checkpoint.get("local") and checkpoint.get("inputs")),
            notifications=_notifications(row.get("notifications"), manual), **dates)
        return result
