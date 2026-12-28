from datetime import datetime
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app import etl_monitor_routes as routes
from app.services.etl_monitor import Monitor, ZONE
from dashboard_core.daily_plan import JOBS
from etl.run_observability import evidenced_progress

STAMP = "20261228_083002"
NOW = datetime(2026, 12, 28, 8, 35, tzinfo=ZONE)


def write(path, **values):
    path.write_text(json.dumps(values, ensure_ascii=False), encoding="utf8")


def summary(root, stamp=STAMP, **updates):
    values = dict(run_stamp=stamp, dry_run=False, started_at="2026-12-28T08:30:02",
                  steps=[], status="failed", elapsed_seconds=122, snapshot_date="2026-12-28")
    write(root / f"etl_run_summary_{stamp}.json", **{**values, **updates})


@pytest.fixture
def monitor(tmp_path, monkeypatch):
    monkeypatch.delenv("DASHBOARD_PROGRESS_DIR", raising=False)
    return Monitor(tmp_path, now=lambda: NOW)


def test_empty_or_invalid_run_never_reads_arbitrary_file(monitor, tmp_path, monkeypatch):
    summary(tmp_path, dry_run=True)
    summary(tmp_path, "malformed")
    (tmp_path / "etl_run_summary_20261229_083002.json").write_text("{")
    assert monitor.read()["run"] is None
    monkeypatch.setattr(routes, "monitor", monitor)
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)
    assert client.post("/api/etl-monitor").status_code == 405
    assert client.get("/api/etl-monitor?run_stamp=../.env").status_code == 422
    assert client.get("/api/etl-monitor?run_stamp=" + STAMP).status_code == 404
    assert client.get("/api/etl-monitor").headers["cache-control"] == "no-store"


def test_projection_limits_log_contents_and_labels_failures(monitor, tmp_path):
    summary(tmp_path, steps=[dict(key="source_preflight", status="failed", attempts=3,
                                  stderr="privatepath", elapsed_seconds=120)],
            checkpoint={"inputs": "private", "local": {"pwd": "private"}},
            blocked={"replenishment": ["regular_sales_role_source", "private"]},
            notifications=[dict(stage="source_preflight", status="failed", state="sending",
                                delivery="unknown", message="private")])
    (tmp_path / f"etl_source_preflight_run_{STAMP}.log").write_text(
        "biz_date: 2026-12-27\n[failed] source_preflight regular_sales_role_source: "
        "required_date=2026-12-27 就绪周期=1/3 缺失周期=90天,180天 private\n"
        "[success] source_preflight private: required_date=2026-12-27 rows=1", encoding="utf8")
    result = monitor.read()["run"]
    assert "private" not in str(result)
    assert result["can_validate"] is True
    assert result["biz_date"] == "2026-12-27"
    assert result["timeline"][2]["blocked_by"] == ["补货销售角色"]
    assert result["notifications"][0]["state"] == "unknown"
    assert "dws_标签表汇总" in result["issues"][0]["reason"]
    assert len(result["checks"]) == 1 and result["checks"][0]["periods"] == "1/3"


@pytest.mark.parametrize("heartbeat, state", [
    ("2026-12-28T00:34:59+00:00", "running"),
    ("2026-12-28T00:31:00+00:00", "stale"),
])
def test_observer_progress_is_evidence_not_an_estimate(monitor, tmp_path, heartbeat, state):
    summary(tmp_path, status="running")
    event = evidenced_progress(json.dumps(dict(stage="replenishment_sql", step="sku_metrics",
                                              total=58, done=10, unsafe="private")))
    write(tmp_path / f"etl_run_progress_{STAMP}.json", run_stamp=STAMP, observer_heartbeat_at_utc=heartbeat,
          elapsed_seconds=120, steps={"replenishment": dict(status="running", elapsed_seconds=20,
                                    started_at_utc="2026-12-28T00:32:00Z", business_progress=event)})
    result = monitor.read()["run"]
    assert result["status"] == state
    assert result["seconds"] == 120
    assert result["timeline"][2]["status"] == state
    assert result["timeline"][2]["progress"] == dict(label="计算 SKU 表现", done=10, total=58, rows=None)
    assert result["timeline"][2]["started_at"].endswith("08:32:00+08:00")
    assert bool(result["issues"]) == (state == "stale")


def test_latest_history_uses_preceding_successes_only(monitor, tmp_path):
    for i in range(1, 38):
        summary(tmp_path, f"20261228_0830{i:02d}", status="success",
                steps=[dict(key="dashboard", status="reused" if i == 34 else "success", elapsed_seconds=i)])
    data = monitor.read("20261228_083035")
    assert len(data["history"]) == 30 and data["history"][0]["run_stamp"].endswith("37")
    assert data["run"]["timeline"][1]["avg"] == 30.0  # 27..33
    assert data["run"]["timeline"][1]["samples"] == 7
    with pytest.raises(LookupError):
        monitor.read(STAMP)


def test_invalid_fields_and_untrusted_log_suffix_do_not_crash_or_leak(monitor, tmp_path):
    summary(tmp_path, release="private", steps=[{}, {"key": []}, {"key":"replenishment", "status":"failed"}],
            blocked={"pricing": [[]]}, notifications=123)
    write(tmp_path / f"etl_run_progress_{STAMP}.json", run_stamp=STAMP,
          steps={"dashboard": 3, "recovery_check": 4, "replenishment": {"business_progress": {"event": []}}})
    (tmp_path / f"etl_replenishment_run_{STAMP}.err.log").write_text(
        "private\nOperationalError: (2013, connection closed: private)", encoding="utf8")
    result = monitor.read()["run"]
    assert "private" not in str(result)
    assert "连接" in result["issues"][0]["reason"]
    assert len(result["timeline"]) == len(JOBS)


def test_each_work_table_emits_a_known_step_without_sql_or_parameters(monkeypatch, capsys):
    from etl import replenishment_update as worker
    from dashboard_core.daily_plan import REPLENISHMENT_UNITS

    statements = worker.build_replenishment_result_statements(worker.build_schema_config())
    monkeypatch.setenv("DASHBOARD_RUN_STAMP", STAMP)
    for i, sql in enumerate(statements):
        unit = worker._work_unit(sql)
        assert unit in REPLENISHMENT_UNITS
        worker._progress(unit, i, len(statements))
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == len(statements)
    assert [evidenced_progress(line)["done"] for line in lines] == list(range(len(lines)))
    assert all("dashboard_" not in line for line in lines)


def _replenishment_run(folder, state="success", checkpoint=None, log=""):
    summary(folder, status="running" if state == "running" else "success",
            steps=[dict(key="replenishment", status=state)], checkpoint=checkpoint,
            notifications=[dict(stage="replenishment", status="success", state="skipped")])
    write(folder / f"etl_run_progress_{STAMP}.json", run_stamp=STAMP,
          observer_heartbeat_at_utc=NOW.isoformat(), steps={"replenishment": {
              "status": state, "business_progress": evidenced_progress(
                  "[success] replenishment_result: affected_rows=10084")}})
    (folder / f"etl_replenishment_run_{STAMP}.log").write_text(log, encoding="utf8")


_BATCH = "b" * 32
_VERIFIED = "[success] replenishment_business_result: snapshot_date=2026-12-28 rows=10039\n"
_COMMIT = f"[success] replenishment_published: snapshot_date=2026-12-28 batch_id={_BATCH}\n"
_WRITES = "[success] replenishment_result: affected_rows=10084\n"


@pytest.mark.parametrize("state", ["success", "reused"])
@pytest.mark.parametrize("rows", [0, 2345])
def test_monitor_uses_published_count_even_for_an_empty_or_reused_batch(monitor, tmp_path, state, rows):
    _replenishment_run(tmp_path, state, {"publication": _BATCH, "result_rows": rows},
                       _VERIFIED + _COMMIT + _WRITES)
    data = monitor.read()["run"]
    assert data["timeline"][2]["progress"]["rows"] == rows
    assert "10084" not in str(data) and _BATCH not in str(data)


@pytest.mark.parametrize("log,expected", [
    (_VERIFIED + _COMMIT + _WRITES, 10039),
    (_VERIFIED.replace("10039", "0") + _COMMIT + _WRITES, 0),
    (_VERIFIED + _COMMIT.replace(_BATCH, "a" * 32) + _WRITES, None),
    (_VERIFIED.replace("2026-12-28", "2026-12-27") + _COMMIT + _WRITES, None),
    (_VERIFIED + _COMMIT.replace("2026-12-28", "2026-12-27") + _WRITES, None),
    (_VERIFIED + _VERIFIED + _COMMIT + _WRITES, None),
    (_COMMIT + _VERIFIED + _WRITES, None),
    (_VERIFIED + _WRITES, None),
    (_WRITES, None),
])
def test_earlier_summary_needs_the_same_publication_and_date(monitor, tmp_path, log, expected):
    _replenishment_run(tmp_path, checkpoint={"publication": _BATCH}, log=log)
    step = monitor.read()["run"]["timeline"][2]
    assert (step["progress"] or {}).get("rows") == expected


@pytest.mark.parametrize("state", ["running", "failed"])
def test_no_published_count_for_unconfirmed_step(monitor, tmp_path, state):
    _replenishment_run(tmp_path, state, {"publication": _BATCH, "result_rows": 10039}, _VERIFIED + _WRITES)
    step = monitor.read()["run"]["timeline"][2]
    assert (step["progress"] or {}).get("rows") is None


def test_manual_dingtalk_confirmation_overrides_only_the_matching_skipped_notice(monitor, tmp_path):
    _replenishment_run(tmp_path)
    path = tmp_path / f"dingtalk_notify_run_{STAMP}_replenishment_success.manual.json"
    receipt = dict(run_stamp=STAMP, manual=True, state="sent", status="success", stage="replenishment",
                   delivery="confirmed", http=200, errcode=0, message="private")
    for change in ({"run_stamp": "20261228_091201"}, {"errcode": 123}, {"delivery": "unknown"},
                   {"manual": False}, {"http": 500}, {"state": "sending"}):
        write(path, **{**receipt, **change})
        assert monitor.read()["run"]["notifications"][0]["state"] == "skipped"
    write(path, **receipt)
    notices = monitor.read()["run"]["notifications"]
    assert len(notices) == 1 and notices[0]["state"] == "sent"
    assert notices[0]["manual"] is True and "private" not in str(notices)


@pytest.mark.parametrize("rows", [True, -1, "7", 8.5, {}, 10**20])
def test_bad_publication_metadata_never_falls_back_to_write_volume(monitor, tmp_path, rows):
    _replenishment_run(tmp_path, checkpoint={"publication": _BATCH, "result_rows": rows}, log=_WRITES)
    assert monitor.read()["run"]["timeline"][2]["progress"] is None


def test_legacy_without_a_marker_uses_only_checked_business_rows_for_its_date(monitor, tmp_path):
    _replenishment_run(tmp_path, log=_VERIFIED + _WRITES)
    assert monitor.read()["run"]["timeline"][2]["progress"]["rows"] == 10039
    _replenishment_run(tmp_path, log=_VERIFIED.replace("2026-12-28", "2026-12-27") + _WRITES)
    assert monitor.read()["run"]["timeline"][2]["progress"] is None
