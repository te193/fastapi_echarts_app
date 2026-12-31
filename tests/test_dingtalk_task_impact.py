"""Exercise the actual notification command without sending a group message."""
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys

import pytest

from dashboard_core import daily_plan as plan
from etl import daily_update_runner as runner
from scripts import notify_daily_task_dingtalk as ding

ROOT = Path(__file__).resolve().parents[1]
ROLE = "regular_sales_role_source"
PRICE = "limit_price_source_current"
OPS = "dws_product_operation_status_daily"
ADVICE = "dws_product_new_product_purchase_advice"
JOBS = tuple(plan.JOBS)[1:]


def preflight(*missing, details=None):
    skipped = {ADVICE} if OPS in missing else set()
    results = {k: k not in missing and k not in skipped for k in sorted(plan.SOURCE_KEYS)}
    lines = ["  biz_date : 2026-12-28", "  snapshot_date : 2026-12-29",
             "  dwd_source : dwd_datasync", "  etl_source : etl_datasync",
             "  pricing_source : temporary_dwd"]
    for key, good in results.items():
        if key in skipped:
            lines.append(f"[skipped] source_preflight {key}: 缺少运营状态快照，无法核对302覆盖")
            continue
        day = "2026-12-28" if key in (OPS, ADVICE, ROLE, "product_performance_daily_source") else "2026-12-29"
        result = "success" if good else "failed"
        stats = (details or {}).get(key, "rows=9" if good else "rows=0")
        lines.append(f"[{result}] source_preflight {key}: required_date={day} {stats}")
    if missing:
        lines.append(plan.PREFLIGHT_PREFIX + json.dumps(results))
    return "\n".join(lines)


def run(tmp_path, monkeypatch, capsys, attempts, *, fail=(), parallel=False, cli=False):
    messages, calls, waits = [], [], []
    monkeypatch.setattr(ding, "send_markdown", lambda *a: pytest.fail("unexpected webhook"))
    monkeypatch.setenv("DASHBOARD_DINGTALK_WEBHOOK", "https://example.invalid/never")
    monkeypatch.setattr(runner, "load_dashboard_environment", lambda *_: None)

    def execute(command, out, err, emit):
        stage = next(k for k, job in plan.JOBS.items() if job.module == command[2])
        calls.append(stage)
        if stage == "source_preflight":
            text = attempts[min(calls.count(stage), len(attempts))-1]
            out.write_text(text, encoding="utf-8")
            err.write_text("password=never-show-this\n" if text.startswith("incomplete") else "", encoding="utf-8")
            return int("incomplete" in text or "[failed]" in text)
        if stage == "replenishment" and stage not in fail:
            out.write_text("[success] replenishment_business_result: snapshot_date=2026-12-29 rows=121\n",
                           encoding="utf-8")
        return int(stage in fail)

    def capture(notice):
        paths = runner.build_log_paths(tmp_path, notice.run_stamp)
        args = runner.build_notification_command(notice, python_executable=sys.executable,
                                                 project_root=ROOT, logs=paths)
        args.append("--dry-run")
        if cli:
            result = subprocess.run(args, check=True, capture_output=True, cwd=tmp_path)
            payload = json.loads(result.stdout)
        else:
            monkeypatch.setattr(sys, "argv", args[1:])
            assert ding.main() == 0
            payload = json.loads(capsys.readouterr().out)
        messages.append(payload["markdown"])

    result = runner.run_daily_update(project_root=tmp_path, now=lambda: datetime(2026, 12, 29, 8, 30, 2),
                                     parallel_pricing=parallel, step_executor=execute, notifier=capture,
                                     sleep=waits.append, emit=lambda *_: None)
    summary = json.loads((tmp_path/"logs"/f"etl_run_summary_{result.run_stamp}.json").read_bytes())
    assert [r["state"] for r in summary["notifications"]] == ["sent"] * len(messages)
    return messages, calls, summary


def test_wait_and_final_report_use_the_right_attempt_and_explain_the_whole_chain(tmp_path, monkeypatch, capsys):
    first = preflight("inventory_snapshot_source")
    last = preflight(ROLE, details={ROLE: "就绪周期=0/3 缺失周期=90天,180天,365天"})
    messages, calls, summary = run(tmp_path, monkeypatch, capsys, [first, last, last], cli=True)
    assert calls == ["source_preflight"] * 3 + ["dashboard"]
    assert len(messages) == 2
    early, final = messages
    assert "15 分钟" in early["text"] and "1/3" in early["text"]
    assert "etl_datasync.etl_dispose_lx_storage_fba_warehouse_detail" in early["text"]
    assert "后续任务尚未启动" in early["text"] and "若" in early["text"]
    assert "自动重试" in early["text"] and "续跑" not in early["text"]
    assert "补货" in final["title"] and "继续" in final["title"]
    text = final["text"]
    assert "3/3" in text and "不再自动重试" in text
    assert "dws_datasync.dws_标签表汇总" in text and "2026-12-28" in text
    assert "缺少 90天、180天、365天" in text
    assert "etl_dispose_lx_storage" not in text and "正在执行" not in text
    assert "产品与库存快照" in text and "继续执行" in text
    assert set(summary["blocked"]) == set(JOBS) - {"dashboard"}
    for key in summary["blocked"]:
        assert plan.JOBS[key].label in text
    assert "直接受阻" in text and "连带暂停" in text and "续跑" in text
    assert "看板定时任务执行失败" not in text and "已完成数据" not in text


def test_limit_price_does_not_stop_replenishment_and_is_still_in_milestone(tmp_path, monkeypatch, capsys):
    messages, _, summary = run(tmp_path, monkeypatch, capsys, [preflight(PRICE)])
    assert set(summary["blocked"]) == {"pricing"}
    assert len(messages) == 3
    assert "定价" in messages[1]["title"] and "补货" in messages[1]["title"]
    for notice in messages[1:]:
        text = notice["text"]
        assert "temporary_dwd.在库节点_输出定价表" in text and "定价及依赖分析" in text
        assert "补货追踪" in text and "继续执行" in text
        assert "全部结束后另行通知" not in text
    assert "121 条" in messages[2]["text"] and "补货数据已跑完" in messages[2]["title"]
    assert "补货暂停" not in messages[2]["text"]


def test_skipped_trial_evidence_is_not_reported_as_missing(tmp_path, monkeypatch, capsys):
    messages, _, _ = run(tmp_path, monkeypatch, capsys, [preflight(OPS)])
    text = messages[-1]["text"]
    assert "dws_datasync.dws_product_operation_status_daily" in text
    assert "未核验" in text and "新品采购建议" in text
    assert "dws_product_new_product_purchase_advice" not in text.split("未核验")[0]


def test_trial_coverage_shows_counts_and_incomplete_coverage_not_empty_table(tmp_path, monkeypatch, capsys):
    report = preflight(ADVICE, details={ADVICE: "rows=57 302应匹配=57 缺失=2 重复=1 无效键=1"})
    messages, _, _ = run(tmp_path, monkeypatch, capsys, [report])
    text = messages[-1]["text"]
    assert "dws_datasync.dws_product_new_product_purchase_advice" in text
    for word in ["应匹配 57", "缺失 2", "重复 1", "无效键 1"]:
        assert word in text
    assert "0 条" not in text


def test_all_blocked_lists_multiple_physical_tables_and_dates(tmp_path, monkeypatch, capsys):
    report = preflight("listing_price_snapshot_source", "restock_snapshot_source",
                       "inventory_snapshot_source", "product_performance_daily_source", PRICE)
    report = report.replace("dwd_source : dwd_datasync", "dwd_source : dwd_test")
    messages, _, summary = run(tmp_path, monkeypatch, capsys, [report])
    text = messages[-1]["text"]
    for table in ["dwd_test.lx_sales_mws_listing", "dwd_test.lx_statistics_product_performance",
                  "etl_datasync.etl_dispose_lx_replenishment_suggest_restocking",
                  "etl_datasync.etl_dispose_lx_storage_fba_warehouse_detail", "temporary_dwd.在库节点_输出定价表"]:
        assert text.count(table) == 1
    for key in JOBS:
        assert key in summary["blocked"] and plan.JOBS[key].label in text
    assert "全部暂停" in messages[-1]["title"] and "继续执行" not in text
    assert "0 条" in text and "2026-12-28" in text and "2026-12-29" in text


def test_lost_or_unrecognized_checklist_is_not_a_continuation(tmp_path, monkeypatch, capsys):
    report = "incomplete\n" + preflight(ROLE).split(plan.PREFLIGHT_PREFIX)[0]
    messages, calls, _ = run(tmp_path, monkeypatch, capsys, [report])
    text = messages[-1]["text"]
    assert set(calls) == {"source_preflight"}
    assert "无法确认" in text and "继续执行" not in text
    assert "never-show-this" not in text and str(tmp_path) not in text


def test_recovered_preflight_does_not_carry_over_stale_failures(tmp_path, monkeypatch, capsys):
    messages, _, summary = run(tmp_path, monkeypatch, capsys, [preflight(ROLE), preflight()])
    assert summary["status"] == "success"
    assert len(messages) == 3 and "dws_标签表汇总" in messages[0]["text"]
    assert "部分上游" not in messages[1]["text"] and "暂停" not in messages[1]["text"]
    assert messages[-1]["title"] == "看板定时任务执行成功"


def test_independent_steps_continue_if_tracking_fails(tmp_path, monkeypatch, capsys):
    messages, _, summary = run(tmp_path, monkeypatch, capsys, [preflight()], fail={"replenishment_tracking"})
    assert set(summary["blocked"]) == set()
    text = messages[-1]["text"]
    assert "补货追踪" in messages[-1]["title"] and "继续" in messages[-1]["title"]
    assert "已发布" in text and "产品历史修正" in text and "定价及依赖分析" in text
    assert "继续执行" in text and "再重跑 ETL" not in text


def test_parallel_peer_is_already_finished_when_notified(tmp_path, monkeypatch, capsys):
    messages, _, _ = run(tmp_path, monkeypatch, capsys, [preflight()], fail={"sales_role"}, parallel=True)
    final = messages[-1]["text"]
    assert "销售角色与生命周期" in final and "定价及依赖分析" in final
    assert "已完成" in final and "继续执行" not in final and "已发布" in final


def test_milestone_lists_next_jobs_and_final_report_counts_the_real_steps(tmp_path, monkeypatch, capsys):
    messages, _, summary = run(tmp_path, monkeypatch, capsys, [preflight()])
    milestone, final = messages
    assert len(summary["steps"]) == 7
    assert "7/7" in final["text"] and "9/9" not in final["text"]
    assert "已发布" not in final["title"] and "全部完成" not in milestone["text"]
    remaining = milestone["text"].split("**继续执行**")[1]
    for key in JOBS[2:]:
        assert plan.JOBS[key].label in remaining
    assert "补货计算" not in remaining


def test_source_catalog_covers_real_plan_and_all_gate_combinations():
    from dashboard_core.preflight import SOURCES
    from etl.dashboard_source_preflight import SOURCE_READINESS_CHECKS
    assert SOURCES.keys() == plan.SOURCE_KEYS == {check.name for check in SOURCE_READINESS_CHECKS}
    for check in SOURCE_READINESS_CHECKS:
        source = SOURCES[check.name]
        assert source.date_key == check.required_date_key
        assert source.qualified_name({}) in check.sql.replace(chr(96), "")
    keys = sorted(SOURCES)
    for mask in range(1 << len(keys)):
        missing = {key for i, key in enumerate(keys) if mask & (1 << i)}
        first, downstream, proceeding = plan.pending_jobs({}, missing, can_continue=True)
        assert len(first + downstream + proceeding) == len(JOBS)
        assert set(first + downstream + proceeding) == set(JOBS)
        expected = set()
        if not missing.intersection(plan.JOBS["dashboard"].sources):
            expected.add("dashboard")
            if not missing.intersection(plan.JOBS["replenishment"].sources):
                expected.update({"replenishment", "replenishment_tracking", "product_history", "sales_role"})
                if PRICE not in missing:
                    expected.add("pricing")
        assert set(proceeding) == expected
        assert set(first) == {k for k in JOBS if missing.intersection(plan.JOBS[k].sources)}


def test_stage_failure_after_partial_preflight_never_promises_remaining_jobs(tmp_path, monkeypatch, capsys):
    messages, calls, summary = run(tmp_path, monkeypatch, capsys, [preflight(PRICE)], fail={"dashboard"})
    assert calls[-1] == "dashboard" and summary["status"] == "failed"
    text = messages[-1]["text"]
    assert "产品与库存快照" in text and "在库节点_输出定价表" in text
    assert "继续执行" not in text and "补货已发布" not in text
    assert "补货计算" in text and "退出码 1" in text


def test_standalone_preview_explains_table_and_dependencies_without_claiming_jobs_started(tmp_path):
    path = tmp_path / "gate.log"
    err = tmp_path / "gate.err"
    err.write_text("Remote source preflight failed: biz_date=2026-12-28 snapshot_date=2026-12-29; "
                   "regular_sales_role_source required_date=2026-12-28 就绪周期=1/3 缺失周期=180天,365天",
                   encoding="utf8")
    for use_stdout in (True, False):
        path.write_text(preflight(ROLE, details={ROLE: "就绪周期=1/3 缺失周期=180天,365天"})
                        if use_stdout else "", encoding="utf-8")
        notice = json.loads(ding.build_markdown(
            stage="source_preflight", status="failed", exit_code=1, run_stamp="20261229_083002",
            project_root=tmp_path, preflight_stdout=path, preflight_stderr=err,
            dashboard_stdout=tmp_path/"out", dashboard_stderr=tmp_path/"err",
            replenishment_stdout=tmp_path/"out", replenishment_stderr=tmp_path/"err",
        ))["markdown"]
        assert "dws_datasync.dws_标签表汇总" in notice["text"]
        assert "缺少 180天、365天" in notice["text"] and "2026-12-28" in notice["text"]
        assert "补货计算" in notice["text"] and "产品与库存快照" in notice["text"]
        assert "补货追踪" in notice["text"] and "定价及依赖分析" in notice["text"]
        assert "正在执行" not in notice["text"] and "已完成数据" not in notice["text"]


def test_preflight_transport_error_is_not_a_missing_table(tmp_path, monkeypatch, capsys):
    messages, _, _ = run(tmp_path, monkeypatch, capsys, ["incomplete"])
    assert len(messages) == 2
    for notice in messages:
        assert "无法确认" in notice["text"] and "上游数据缺口" not in notice["text"]
        assert "never-show-this" not in notice["text"]
    assert "全部暂停" in messages[-1]["title"] and "继续执行" not in messages[-1]["text"]


def test_missing_source_after_preflight_is_reported_with_safe_schema_name(tmp_path):
    err = tmp_path / "dashboard.err"
    err.write_text("Traceback\npassword=do-not-send\nRuntimeError: listing_price_snapshot "
                   "source returned 0 rows; preserving the last successful snapshot", encoding="utf8")
    gate = tmp_path / "preflight.log"
    gate.write_text("  dwd_source : test_source\n", encoding="utf8")
    notice = json.loads(ding.build_markdown(
        status="failed", stage="dashboard", exit_code=1, run_stamp="20261229_083002", project_root=tmp_path,
        dashboard_stdout=tmp_path/"out", dashboard_stderr=err, preflight_stdout=gate,
        replenishment_stdout=tmp_path/"out", replenishment_stderr=tmp_path/"err",
        daily_context={"outcomes": {"dashboard": "failed"}, "can_continue": False,
                       "missing_sources": [], "snapshot_date": "2026-12-29", "biz_date": "2026-12-28"},
    ))["markdown"]
    assert "test_source.lx_sales_mws_listing" in notice["text"]
    assert "0 条有效记录" in notice["text"] and "do-not-send" not in notice["text"]
    assert "补货计算" in notice["text"] and "继续执行" not in notice["text"]
