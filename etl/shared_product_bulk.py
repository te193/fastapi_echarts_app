"""Native fact inserts for a verified, unchanged shared input generation.

The caller retains ownership of its fact transaction. Anything that cannot
prove equivalence returns None so the existing pinned-reader copy is used.
"""
from contextlib import suppress
import json
from uuid import uuid4

import pymysql


def _semantics(conn):
    with conn.cursor() as q:
        q.execute('select @@server_uuid as server_uuid,@@session.sql_mode as sql_mode,'
                  '@@session.collation_connection as collation_connection,@@session.time_zone as time_zone,'
                  '@@session.div_precision_increment as div_precision_increment,'
                  '@@session.default_week_format as default_week_format,'
                  '@@session.sql_select_limit as sql_select_limit')
        # Drain even a one-row result: the shared reader uses SSDictCursor.
        return q.fetchall()[0]


def try_insert_shared_product_rows(target, source, schemas, step, source_sql, params):
    """Return written rows, or None before any insert when fast-copy is unsafe."""
    from etl.dashboard_daily_update import PRODUCT_DAILY_COLUMNS, build_target_insert_sql
    from etl.product_consumer_contract import validate_sql
    from etl.shared_product_inputs import LocalProductConnection, can_reuse, local_product_sql, LOCAL_TABLE

    if (not isinstance(source, LocalProductConnection)
            or source.target_schema != schemas.target_schema
            or tuple(step.target_columns) != PRODUCT_DAILY_COLUMNS
            or target.get_autocommit()):
        return None
    pinned = getattr(source, 'shared_product_item', {})
    if not pinned.get('sha256') or not can_reuse(pinned):
        return None
    try:
        validate_sql(step.source_select_statement)
    except ValueError:
        return None
    local_sql = local_product_sql(source_sql, schemas.dwd_source_schema, schemas.target_schema)
    if local_sql == source_sql:
        return None
    expected, actual = _semantics(source), _semantics(target)
    if any(expected[k] != actual[k] for k in (
            'server_uuid', 'sql_mode', 'collation_connection', 'div_precision_increment',
            'default_week_format', 'sql_select_limit')):
        return None
    # SELECT obeys sql_select_limit, whereas INSERT SELECT does not. Never use
    # the native path for a reader with an implicit result-row limit.
    if int(expected['sql_select_limit']) != 2**64-1:
        return None
    lock = 'label_local_generation:' + schemas.target_schema
    with target.cursor() as q:
        q.execute('select get_lock(%s,0) as acquired', (lock,))
        if q.fetchone()['acquired'] != 1:
            return None
    changed_zone = False
    try:
        with target.cursor() as q:
            # A locking read sees the current manifest, rather than an older
            # target RR snapshot created while comparing existing facts. The
            # generation lock prevents a publisher changing the input during
            # INSERT SELECT. The row lock remains owned by the fact transaction.
            q.execute(f'select manifest_json from `{schemas.target_schema}`.dashboard_label_local_input '
                      'where singleton=1 for share')
            row = q.fetchone()
            if not row:
                return None
            manifest = json.loads(row['manifest_json'])
            items = [x for x in manifest.get('sources', ()) if x.get('local_name') == LOCAL_TABLE]
            if len(items) != 1 or not can_reuse(items[0]):
                return None
            current = items[0]
            if any(current.get(k) != pinned.get(k) for k in
                   ('sha256', 'columns', 'rows', 'fingerprint_version', 'partition_expression')):
                return None
            if actual['time_zone'] != expected['time_zone']:
                q.execute('set session time_zone=%s', (expected['time_zone'],))
                changed_zone = True
            insert = build_target_insert_sql(step.target_table, step.target_columns, schemas)
            insert = insert.split(' values ', 1)[0] + '\n' + local_sql.strip().rstrip(';')
            savepoint = 'shared_bulk_' + uuid4().hex[:12]
            q.execute('savepoint ' + savepoint)
            try:
                q.execute(insert, params)
            except pymysql.err.MySQLError as exc:
                # Strict INSERT SELECT may reject source conversions that an
                # ordinary SELECT only warns about. Keep the old reader path
                # for those inputs, without committing or losing prior deletes.
                if exc.args[0] not in {1264,1265,1292,1365,1366}:
                    raise
                q.execute('rollback to savepoint ' + savepoint)
                q.execute('release savepoint ' + savepoint)
                return None
            written = max(q.rowcount, 0)
            q.execute('release savepoint ' + savepoint)
            return written
    finally:
        try:
            if changed_zone:
                with target.cursor() as q:
                    q.execute('set session time_zone=%s', (actual['time_zone'],))
        finally:
            with suppress(Exception):
                with target.cursor() as q:
                    q.execute('select release_lock(%s)', (lock,))
