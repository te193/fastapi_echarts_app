from contextlib import nullcontext
from datetime import date, datetime
import json
import os
from types import SimpleNamespace

import pytest
from etl import daily_checkpoint as cp, daily_update_runner as runner
from dashboard_core import daily_plan as plan

STAMP = "20261228_083002"
NOW = datetime(2026, 12, 28, 13, 0)
OLD = 'a' * 32
FRESH = 'b' * 32


def execute_run(root, *, missing=(), fail="", recovery=None, code=1):
    calls, notices = [], []

    def execute(cmd, out, err, emit):
        key = next(s.key for s in runner.DEFAULT_STEPS if s.module == cmd[2])
        calls.append(key)
        if key == "source_preflight" and missing:
            readiness = {name: name not in missing for name in plan.SOURCE_KEYS}
            out.write_text(plan.PREFLIGHT_PREFIX + json.dumps(readiness))
            return code
        return code if key == fail else 0

    result = runner.run_daily_update(
        project_root=root, now=lambda: NOW, emit=lambda _: None, sleep=lambda _: None,
        step_executor=execute, notifier=notices.append, checkpoints=recovery)
    report = json.loads((root / "logs" / f"etl_run_summary_{result.run_stamp}.json").read_bytes())
    return report, calls, [(n.status, n.stage) for n in notices]


@pytest.mark.parametrize("missing,expected", [
    ("regular_sales_role_source", ["dashboard"]),
    ("dws_product_operation_status_daily", ["dashboard"]),
    ("limit_price_source_current", ["dashboard", "replenishment", "replenishment_tracking", "product_history", "sales_role"]),
    ("listing_price_snapshot_source", []),
    ("inventory_snapshot_source", []),
])
def test_missing_source_only_blocks_confirmed_dependents(tmp_path, missing, expected):
    report, calls, notices = execute_run(tmp_path, missing=[missing])
    assert calls == ["source_preflight"] * 3 + expected
    assert report["status"] == "failed" and report["missing_sources"] == [missing]
    assert ("success", "all") not in notices
    assert set(report["blocked"]) == set(plan.JOBS) - set(calls)


def test_independent_branch_continues_without_fake_success(tmp_path):
    report, calls, notices = execute_run(tmp_path, fail="replenishment_tracking", code=17)
    assert calls == list(plan.JOBS)
    assert report["exit_code"] == 17
    assert notices == [("success", "replenishment"), ("failed", "replenishment_tracking")]


def test_unclassified_failure_never_releases_jobs(tmp_path):
    report, calls, notices = execute_run(tmp_path, fail="source_preflight")
    assert calls == ["source_preflight"] * 3 and report["status"] == "failed"
    assert notices == [("waiting", "source_preflight"), ("failed", "source_preflight")]
    f = tmp_path / "bad.txt"
    f.write_text(plan.PREFLIGHT_PREFIX + '{"x": false}')
    assert plan.failed_sources(f) is None


def test_resume_flag_not_forwarded_and_args_are_pinned():
    for cli in (["--resume", STAMP], ["--resume="+STAMP]):
        opts = runner.parse_args([*cli, "--no-notify", "--serial", "--legacy-regular"])
        assert opts.resume == STAMP and opts.etl_args == ("--legacy-regular",)
        assert not opts.notifications_enabled and not opts.parallel_pricing
    assert cp.pin_dates([], NOW.date()) == ("--biz-date", "2026-12-27", "--snapshot-date", "2026-12-28")
    assert cp.pin_dates(["--biz-date=2026-12-01"], NOW.date())[0] == "--biz-date=2026-12-01"


@pytest.mark.parametrize("invalid", ["../old", "2026", "20261228_083002/../", "20261228_083002\n"])
def test_invalid_parent_name(tmp_path, invalid):
    with pytest.raises(ValueError):
        cp.read_parent(tmp_path, invalid)


@pytest.mark.parametrize("status,dry", [("failed", True), ("success", False)])
def test_reject_dry_and_finished_parent(tmp_path, status, dry):
    (tmp_path/f"etl_run_summary_{STAMP}.json").write_text(json.dumps(
        dict(run_stamp=STAMP, dry_run=dry, status=status)))
    with pytest.raises(ValueError):
        cp.read_parent(tmp_path, STAMP)


def test_receipt_is_order_independent_and_detects_ties_and_nulls():
    def value(rows):
        d = cp.RowDigest(("a", "b", "updated_at"))
        d.add([dict(a=a, b=b) for a,b in rows])
        return d.result()
    assert value([(1, 2), (1, None)]) == value([(1, None), (1, 2)])
    assert value([(1, None)]) != value([(1, "")])
    assert value([(1, 2), (1, 2)]) != value([(1, 2)])


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    monkeypatch.setattr("etl.daily_update_guard.check_stage_disk", lambda: None)
    monkeypatch.setenv(cp.RUN_ENV, FRESH)
    monkeypatch.setenv("DASHBOARD_RUN_STAMP", "test")
    fake = SimpleNamespace(cursor=lambda: nullcontext(SimpleNamespace(execute=lambda *args: None)))
    for name in ("connect_source", "connect_target"):
        monkeypatch.setattr(cp, name, lambda: nullcontext(fake))
    monkeypatch.setattr(cp, "_local_proof", lambda *args: "matched")
    monkeypatch.setattr(cp, "_source_proof", lambda *args: {"stock": "unchanged"})
    monkeypatch.setattr(cp, "_check_raw_product", lambda *args: True)
    monkeypatch.setattr(cp, "_check_product_facts", lambda *args: True)
    monkeypatch.setattr(cp, "_publication", lambda *args: {"batch_id": "published", "result_rows": 137})
    check = cp.Checkpoints(tmp_path, (), NOW.date())
    check.parent = {
        "steps": [{"key": key, "status": "success"} for key in ("dashboard", "replenishment")],
        "checkpoint": dict(check.state, local="matched", inputs={"stock": "unchanged"},
                           shared_run=OLD, publication="published"),
        "run_stamp": STAMP, "notifications": [
            {"status": "success", "stage": "replenishment", "state": "sent"}]}
    return check


@pytest.mark.parametrize("probe,value", [("_source_proof", {"stock":"changed"}), ("_check_raw_product", False),
                                          ("_check_product_facts", False), ("_local_proof", "changed")])
def test_changed_dependency_refuses_reuse_and_restores_new_id(monkeypatch, evidence, probe, value):
    monkeypatch.setattr(cp, probe, lambda *args: value)
    assert evidence.validate(print) == set()
    assert os.environ[cp.RUN_ENV] == FRESH


def test_changed_code_prevents_resume(evidence):
    evidence.parent["checkpoint"]["scope"] = "prior"
    assert not evidence.validate(print)


def test_published_batch_change_invalidates_replenishment_only(monkeypatch, evidence):
    monkeypatch.setattr(cp, "_publication", lambda *args: {"batch_id": "different"})
    assert evidence.validate(print) == {"dashboard"}


def test_recovery_rechecks_preflight_reuses_published_steps_and_deduplicates_notices(tmp_path, evidence):
    report, calls, notices = execute_run(tmp_path, recovery=evidence)
    assert calls == ["source_preflight", "replenishment_tracking", "product_history", "sales_role", "pricing"]
    assert report["resumed_from"] == STAMP and report["checkpoint"]["shared_run"] == OLD
    assert report["status"] == "success" and notices == [("success", "all")]
    assert [s["status"] for s in report["steps"]][1:3] == ["reused", "reused"]
    assert report["notifications"][0]["state"] == "inherited"
    assert report["checkpoint"]["result_rows"] == 137


def test_preview_cannot_truncate_a_simultaneous_run(tmp_path):
    real, _, _ = execute_run(tmp_path)
    old = tmp_path / "logs" / f"etl_run_summary_{real['run_stamp']}.json"
    preview = runner.run_daily_update(project_root=tmp_path, now=lambda: NOW, emit=lambda _: None,
                                     dry_run=True, step_executor=lambda *_: 0)
    assert preview.run_stamp != real["run_stamp"]
    assert json.loads(old.read_bytes()) == real


@pytest.mark.parametrize("key", ["source_preflight", "replenishment_tracking"])
def test_unconfirmed_process_exit_never_unblocks_jobs(tmp_path, key):
    calls = []

    def execute(cmd, out, err, emit):
        name = next(s.key for s in runner.DEFAULT_STEPS if s.module == cmd[2])
        calls.append(name)
        if name == key:
            if key == "source_preflight":
                out.write_text(plan.PREFLIGHT_PREFIX + json.dumps(
                    {n: n != "limit_price_source_current" for n in plan.SOURCE_KEYS}))
                if calls.count(name) < 3:
                    return 1
            raise RuntimeError("child-tree shutdown is unconfirmed")
        return 0

    result = runner.run_daily_update(project_root=tmp_path, now=lambda: NOW, emit=lambda _: None,
                                     sleep=lambda _: None, step_executor=execute, notifier=lambda *_: None)
    assert result.exit_code != 0 and calls[-1] == key


def test_forced_full_load_and_conflicting_dates_never_reuse_rolling_evidence(tmp_path, evidence):
    whole = cp.Checkpoints(tmp_path, ("--product-full-load",), NOW.date(), evidence.parent)
    whole.parent["checkpoint"]["scope"] = whole.state["scope"]
    assert not whole.validate(print)
    with pytest.raises(ValueError, match="重复的日期参数"):
        cp.pin_dates(["--biz-date", "2026-12-27", "--biz-date=2026-12-25"], NOW.date())
