"""Regression coverage for the replenishment input barrier and per-query evidence."""
from datetime import datetime, timezone
import json
from threading import Barrier, get_ident
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services.etl_monitor import _query_timings
from etl import replenishment_update as update
from etl.replenishment_timing import observe_sql, set_unit
from etl.run_observability import evidenced_progress


@pytest.mark.parametrize("fail", [None, "listing_basic_sync", "order_profit_source_sync", "product_periods"])
def test_independent_inputs_join_even_if_a_peer_failed(monkeypatch, fail):
    main = get_ident()
    wait = Barrier(3, timeout=5)
    target = Mock()
    clients, events = [], []
    verified = []

    def connect():
        conn = Mock()
        clients.append(conn)
        return conn

    def participate(name, connection):
        assert verified == [target]
        events.append((name, get_ident(), connection))
        wait.wait()
        if name == fail:
            raise RuntimeError(name)

    def sync(conn, source, schemas, step, params, size):
        assert conn is not target and source is not conn
        assert step.projection_keys and size == 50
        participate(step.name, conn)

    monkeypatch.setattr(update, "check_daily_snapshots", lambda db, *_: verified.append(db))
    monkeypatch.setattr(update, "connect_source", connect)
    monkeypatch.setattr(update, "connect_target", connect)
    monkeypatch.setattr(update, "execute_source_load_step", sync)
    monkeypatch.setattr(update, "_prepare_periods", lambda db, *_: participate("product_periods", db))

    def run():
        update._prepare_full_inputs(target, None, {}, 50, parallel=True)

    if fail:
        with pytest.raises(RuntimeError, match=fail):
            run()
    else:
        run()
    assert len({thread for _, thread, _ in events}) == 3
    assert ("product_periods", main, target) in events
    assert len(clients) == 4
    for client in clients:
        client.close.assert_called_once()


def test_optional_serial_mode_and_selective_runs(monkeypatch):
    calls = []
    monkeypatch.setattr(update, "check_daily_snapshots", lambda *_: calls.append("check"))
    monkeypatch.setattr(update, "_sync_input", lambda name, *_: calls.append(name))
    monkeypatch.setattr(update, "_prepare_periods", lambda *_: calls.append("periods"))
    update._prepare_full_inputs(None, None, {}, 10, parallel=False)
    assert calls == ["check", "listing_basic_sync", "order_profit_source_sync", "periods"]
    assert {s.name for s in update.STEPS.values() if getattr(s, "projection_keys", ())} == {
        "listing_basic_sync", "order_profit_source_sync",
    }
    for inline, prepared in [(update.REPLENISHMENT_RESULT_SQL, update.PREPARED_RESULT_SQL),
                             (update.INSERT_SALABLE_DAYS_SQL, update.PREPARED_SALABLE_SQL)]:
        assert update.PERIODS_TABLE not in inline
        assert prepared.count(update.PERIODS_TABLE) == 1
        assert "__PRODUCT_PERIODS__" not in inline + prepared
    # Partial maintenance has to work without a prior connection or cache.
    assert "tmp_repl_periods" not in "\n".join(update.build_replenishment_result_statements(
        update.SchemaConfig("isolated", "etl", "dwd", "prices")))


def test_timings_hide_query_and_values_and_count_one_logical_batch(capsys, tmp_path):
    class Cursor:
        def execute(self, sql, args=None):
            if sql.startswith("delete"):
                raise RuntimeError("secret")
            return 1

        def executemany(self, sql, args):
            return sum(self.execute(sql, values) for values in args)

    conn = SimpleNamespace(cursorclass=Cursor)
    observe_sql(conn, "local")
    set_unit("spikes")
    try:
        cursor = conn.cursorclass()
        assert cursor.executemany("insert into private values (%s)", [("secret",), ("secret",)]) == 2
        with pytest.raises(RuntimeError):
            cursor.execute("delete from private")
    finally:
        set_unit(None)
    lines = capsys.readouterr().out.splitlines()
    assert all("private" not in line and "secret" not in line for line in lines)
    assert all(evidenced_progress(line) is None for line in lines)
    records = [json.loads(line) for line in lines]
    assert [r["status"] for r in records] == ["running", "success", "running", "failed"]
    assert records[0]["id"] == records[1]["id"] and records[0]["batch"] is True
    assert records[-1]["elapsed_ms"] >= 0

    stamp = "20261231_083002"
    path = tmp_path / f"etl_replenishment_run_{stamp}.log"
    bad = [dict(records[1], id=101, op="private"), dict(records[1], id=102, elapsed_ms=-1),
           dict(records[1], id=103, step="private"), dict(records[1], id=104, side="private")]
    lines.extend(json.dumps(item) for item in bad)
    now = datetime.now(timezone.utc)
    lines.append(json.dumps(dict(records[0], id=200, started_ms=int(now.timestamp() * 1000) - 2500)))
    path.write_text("\n".join(lines), encoding="utf8")
    result = _query_timings(tmp_path, stamp, "running", now)
    assert len(result) == 3 and "private" not in str(result)
    assert next(row for row in result if row["id"] == 200)["ms"] == 2500
    completed = _query_timings(tmp_path, stamp, "failed", now)
    assert len(completed) == 2
    assert {r["status"] for r in completed} == {"success", "failed"}
    assert {r["operation"] for r in completed} == {"批量写入", "删除"}
