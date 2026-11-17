import os
from pathlib import Path
from uuid import uuid4

import pytest

from etl import replenishment_tracking_summary_update as tracking


def test_latest_row_reuse_only_adds_hints_and_preserves_all_business_sql():
    original = tracking.INSERT_SUMMARY_SQL
    optimized = tracking.materialize_tracking_latest_rows(original)
    assert optimized.count('NO_MERGE(l)') == 2
    assert optimized.replace(' /*+ NO_MERGE(l) */', '') == original
    assert 'SET_VAR' not in optimized
    assert "collate utf8mb4_unicode_ci" in optimized
    assert 'group_concat(distinct m.order_sn order by m.order_create_time' in optimized


def test_sql_shape_changes_require_review_instead_of_silently_skipping_reuse():
    with pytest.raises(RuntimeError, match='latest-row references'):
        tracking.materialize_tracking_latest_rows('select 1')


def test_history_materialization_is_statement_scoped_and_keeps_sql_unchanged():
    original = tracking.INSERT_LEVEL_HISTORY_SQL
    optimized = tracking.materialize_tracking_level_history(original)
    hint = " /*+ SET_VAR(optimizer_switch='derived_merge=off') */"
    assert optimized.count(hint) == 1
    assert optimized.replace(hint, '') == original
    assert optimized.lstrip().startswith('insert /*+')


def test_refresh_uses_optimized_statements_without_setting_session_options():
    executed = []
    class Cursor:
        rowcount = 0
        def execute(self, sql, params=None): executed.append(sql)
        def __enter__(self): return self
        def __exit__(self, *args): pass
    class Connection:
        def cursor(self): return Cursor()
        def commit(self): pass
    from datetime import date
    tracking.refresh_summary(Connection(), date(2026,11,10))
    summary = next(sql for sql in executed if 'with base as' in sql)
    levels = next(sql for sql in executed if 'insert' in sql and 'tracking_summary_level_history' in sql)
    assert 'NO_MERGE(l)' in summary
    assert "SET_VAR(optimizer_switch='derived_merge=off')" in levels
    assert not any(sql.lower().lstrip().startswith('set ') for sql in executed)


@pytest.mark.skipif(os.getenv('DASHBOARD_ETL_PERF_MYSQL') != '1', reason='session-only MySQL opt-in')
def test_mysql_statement_hint_is_restored_after_success_and_duplicate_key_failure():
    import pymysql
    from etl.daily_update_runner import load_dashboard_environment
    from etl.dashboard_daily_update import connect_target
    load_dashboard_environment(Path.cwd())
    name = 'tracking_hint_test_' + uuid4().hex[:12]
    with connect_target() as conn, conn.cursor() as q:
        q.execute("set session optimizer_switch='derived_merge=on'")
        q.execute('select @@session.optimizer_switch as value')
        original = q.fetchone()['value']
        q.execute("select /*+ SET_VAR(optimizer_switch='derived_merge=off') */ @@session.optimizer_switch as value")
        assert 'derived_merge=off' in q.fetchone()['value']
        q.execute('SHOW WARNINGS'); assert not q.fetchall()
        q.execute('select @@session.optimizer_switch as value')
        assert q.fetchone()['value'] == original
        q.execute(f'create temporary table {name} (id int primary key)')
        with pytest.raises(pymysql.err.IntegrityError):
            q.execute(f"insert /*+ SET_VAR(optimizer_switch='derived_merge=off') */ into {name} values (1),(1)")
        q.execute('select @@session.optimizer_switch as value')
        assert q.fetchone()['value'] == original
