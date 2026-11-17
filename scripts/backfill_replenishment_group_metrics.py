"""Restore the latest snapshot's group inputs from verified ETL working data.

Dry run by default. Rebuild only group calculations into connection-local temporary
tables. Never rerun procurement, MOQ, source syncs, or write to the working tables.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import hashlib
import json
import re

from app.services.replenishment_data import ReplenishmentDataService
from etl import replenishment_update as etl


FIELDS = {
    'group_fulfillable_quantity': 'decimal(24,4) null',
    'group_daily_avg_sales': 'decimal(30,14) null',
}


def legacy_digest(rows):
    data = [{k: v for k, v in r.items() if k not in FIELDS} for r in rows]
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()


def run(snapshot_date, apply=False):
    schemas = etl.build_schema_config()
    service = ReplenishmentDataService()
    params = {'snapshot_date': snapshot_date, 'biz_date': snapshot_date - timedelta(days=1)}
    table = 'dashboard_pur_plan_replenish_data'
    rebuilt = ['tmp_asin_merge_group_daily_base', 'tmp_asin_merge_group_daily_parts',
               'tmp_asin_merge_groups', 'tmp_asin_merge_assignments']
    replacements = {etl.render_replenishment_work_table(name, schemas): f'audit_group_{n}'
                    for n, name in enumerate(rebuilt)}

    def rendered(sql):
        value = etl.render_replenishment_work_sql(sql, schemas)
        for source, target in replacements.items():
            value = value.replace(source, target)
        return value

    with service.connect() as conn, conn.cursor() as cursor:
        if apply:
            cursor.execute(f'show columns from {table}')
            existing = {r['Field'] for r in cursor.fetchall()}
            for field, definition in FIELDS.items():
                if field not in existing:
                    cursor.execute(f'alter table {table} add column {field} {definition}')
        cursor.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT')
        try:
            cursor.execute("select snapshot_date,status from dashboard_etl_task_log "
                           "where task_name='replenishment_result' order by id desc limit 1")
            last = cursor.fetchone()
            if not last or last['snapshot_date'] != snapshot_date or last['status'] != 'success':
                raise RuntimeError('Latest successful ETL batch does not match the requested date')
            cursor.execute(f'select max(cur_date) day from {table}')
            if cursor.fetchone()['day'] != snapshot_date:
                raise RuntimeError('Only the latest snapshot can be recovered from current work tables')

            # Reading the work tables in this transaction holds their metadata locks
            # until commit, so a concurrent CTAS refresh cannot replace them midway.
            for name in rebuilt:
                prefix = f'create temporary table {name} as'
                stmt = next(s for s in etl.split_sql_statements(etl.REPLENISHMENT_RESULT_SQL)
                            if s.lower().startswith(prefix))
                select = stmt[len(prefix):]
                target = replacements[etl.render_replenishment_work_table(name, schemas)]
                cursor.execute(f'create temporary table {target} as ' + rendered(select), params)

            ddl = etl.render_replenishment_sql(etl.CREATE_REPLENISHMENT_RESULT_SQL, schemas)
            ddl = re.sub(r'create table if not exists \S+\s*\(',
                         'create temporary table audit_group_result (', ddl, count=1, flags=re.I)
            cursor.execute(ddl)
            insert = next(s for s in etl.split_sql_statements(etl.REPLENISHMENT_RESULT_SQL)
                          if s.lower().startswith('insert into etl_datasync_test.dashboard_pur_plan_replenish_data'))
            insert = re.sub(r'insert into \S+\s*\(', 'insert into audit_group_result (', insert, count=1, flags=re.I)
            cursor.execute(rendered(insert), params)

            order = 'country_category,seller_name_new,seller_sku_adj'
            cursor.execute(f'select * from {table} where cur_date=%(snapshot_date)s order by {order}', params)
            before = cursor.fetchall()
            cursor.execute(f'select * from audit_group_result order by {order}')
            rebuilt_rows = cursor.fetchall()
            # Validate dated membership and the original input/output chain, not
            # just group totals or a matching task-log timestamp.
            checked = ('cur_date','country_category','seller_name_new','seller_sku_adj',
                       'max_asin','max_sku','asin_merge_flag','afn_fulfillable_quantity',
                       'daily_avg_sales','pre_daily_avg_sales','support_inventory_qty',
                       'inventory_support_days','final_sales_3d','final_sales_7d',
                       'final_sales_14d','final_sales_30d','r_3d_salable_days',
                       'r_7d_salable_days','r_14d_salable_days','r_30d_salable_days')
            a = [tuple(r[k] for k in checked) for r in before]
            b = [tuple(r[k] for k in checked) for r in rebuilt_rows]
            if not a or a != b:
                differences = sum(x != y for x, y in zip(a, b))
                raise RuntimeError(f'Work tables do not reproduce the dated snapshot: '
                                   f'{len(a)} vs {len(b)} rows, {differences} differing rows')
            merged = [r for r in rebuilt_rows if r['asin_merge_flag'] == 1]
            if any(r[k] is None or r[k] < 0 for r in merged for k in FIELDS):
                raise RuntimeError('Missing or negative rebuilt group metrics')
            if apply:
                cursor.execute(f'''update {table} r join audit_group_result a
                    on a.cur_date=r.cur_date and a.country_category=r.country_category
                   and a.seller_name_new=r.seller_name_new and a.seller_sku_adj=r.seller_sku_adj
                    set r.group_fulfillable_quantity=a.group_fulfillable_quantity,
                        r.group_daily_avg_sales=a.group_daily_avg_sales,
                        r.updated_at=r.updated_at
                    where r.cur_date=%(snapshot_date)s and r.asin_merge_flag=1''', params)
                cursor.execute(f'select * from {table} where cur_date=%(snapshot_date)s order by {order}', params)
                after = cursor.fetchall()
                if legacy_digest(before) != legacy_digest(after):
                    raise RuntimeError('Unexpected changes to original snapshot fields')
                for actual, expected in zip(after, rebuilt_rows):
                    if actual['asin_merge_flag'] == 1 and any(actual[k] != expected[k] for k in FIELDS):
                        raise RuntimeError('Persisted group metrics differ from reconstruction')
                conn.commit()
            else:
                conn.rollback()
            print(json.dumps({'date':str(snapshot_date),'validated_rows':len(before),
                              'merged_rows':len(merged),'groups':len({(r['country_category'],r['max_asin']) for r in merged}),
                              'applied':apply},ensure_ascii=False))
        except Exception:
            conn.rollback()
            raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot-date', required=True, type=date.fromisoformat)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    run(args.snapshot_date, args.apply)
