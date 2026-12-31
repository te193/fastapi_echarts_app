"""Per-statement wall time for the replenishment CLI. Never log SQL or bindings."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from itertools import count
import json
import sys
import time

from dashboard_core.daily_plan import REPLENISHMENT_UNITS

_unit = ContextVar("replenishment_unit", default=None)
_serial = count(1)
_OPERATIONS = frozenset({"select", "insert", "replace", "update", "delete", "drop", "create", "alter"})


def set_unit(name):
    _unit.set(name if name in REPLENISHMENT_UNITS else None)


def _emit(record):
    # One write per line, even when the independent inputs finish together.
    try:
        sys.stdout.write(json.dumps(record, separators=(",", ":")) + "\n")
        sys.stdout.flush()
    except OSError:
        pass  # An unavailable log sink must not change transaction outcomes.


@contextmanager
def _timing(side, query, *, batch=False):
    unit = _unit.get()
    if unit is None:
        yield
        return
    tokens = query[:64].split(None, 1)
    verb = str(tokens[0]).lower() if tokens else ""
    if verb == "with":
        verb = "select"
    event = dict(stage="replenishment_timing", id=next(_serial), step=unit, side=side,
                 op=verb if verb in _OPERATIONS else "other", batch=batch,
                 started_ms=time.time_ns() // 1_000_000)
    _emit({**event, "status": "running"})
    start = time.perf_counter_ns()
    status = "failed"
    try:
        yield
        status = "success"
    finally:
        elapsed = (time.perf_counter_ns() - start) // 1_000_000
        _emit({**event, "status": status, "elapsed_ms": elapsed})


def observe_sql(conn, side):
    """Install on a dedicated CLI connection only. Keep its buffered/streaming behavior."""
    base = conn.cursorclass
    if not isinstance(base, type):
        return

    class MeasuredCursor(base):
        _in_batch = False

        def execute(self, query, args=None):
            if self._in_batch:
                return super().execute(query, args)
            with _timing(side, query):
                return super().execute(query, args)

        def executemany(self, query, args):
            # PyMySQL may split one logical batch into multiple wire requests.
            with _timing(side, query, batch=True):
                self._in_batch = True
                try:
                    return super().executemany(query, args)
                finally:
                    self._in_batch = False

    conn.cursorclass = MeasuredCursor
