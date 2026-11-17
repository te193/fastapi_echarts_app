"""Fingerprint reuse must change the execution plan, never the fingerprint."""
import os
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from etl import dashboard_daily_update as daily
from etl import label_incremental_sources as raw
from etl import product_history_fingerprints as history
from etl.label_local_sources import source_specs


def test_raw_product_hash_is_materialized_without_changing_other_sources():
    product = next(s for s in source_specs() if s.local_name == 'dashboard_label_source_performance')
    sql = raw.fingerprint_sql(product, ['start_date', 'volume'], 'select * from frozen_input')
    assert 'NO_MERGE(hashed)' in sql
    assert sql.count('sha2(') == 1
    assert 'json_array(`start_date`, `volume`)' in sql
    assert 'sum(cast(conv(substr(row_hash,1,16)' in sql
    assert 'sum(cast(conv(substr(row_hash,17,16)' in sql
    other = next(s for s in source_specs() if s.local_name == 'dashboard_label_source_orders')
    assert 'NO_MERGE' not in raw.fingerprint_sql(other, ['id'], 'select * from frozen_input')


def test_history_row_sha_is_reused_for_all_eight_accumulators():
    sql = history.fingerprint_sql('select * from frozen_input')
    assert 'NO_MERGE(fingerprint_rows)' in sql
    assert sql.count('sha2(') == 1
    for index in range(4):
        assert f'as hash_sum_{index}' in sql
        assert f'as hash_xor_{index}' in sql


def test_daily_crc_is_computed_once_with_unchanged_sum_xor_and_precision():
    sql = daily._product_fingerprint_sql('select * from frozen_input')
    assert 'NO_MERGE(hashed)' in sql
    assert sql.count('crc32(') == 1
    assert 'sum(row_crc)' in sql
    assert 'bit_xor(row_crc)' in sql
    assert 'char(31)' in sql
    assert 'decimal(18,4)' in sql
    assert 'group by dt_date' in sql
    assert 'order by dt_date' in sql


@pytest.mark.skipif(os.getenv('DASHBOARD_ETL_PERF_MYSQL') != '1', reason='isolated MySQL opt-in')
def test_mysql_hash_reuse_preserves_null_duplicates_unicode_spaces_and_decimals():
    from etl.daily_update_runner import load_dashboard_environment
    load_dashboard_environment(Path.cwd())
    schema = 'etl_fp_validation_' + uuid4().hex[:12]
    assert re.fullmatch(r'etl_fp_validation_[0-9a-f]{12}', schema)
    created = False
    with daily.connect_target() as conn, conn.cursor() as q:
        try:
            q.execute(f'create database `{schema}` character set utf8mb4 collate utf8mb4_0900_ai_ci')
            created = True
            definitions = []
            for column in daily.PRODUCT_DAILY_COLUMNS:
                kind = ('date' if column == 'dt_date' else
                        'datetime' if column in {'created_at', 'updated_at'} else
                        'decimal(18,4)' if column in daily.PRODUCT_FINGERPRINT_DECIMAL_COLUMNS else
                        'bigint' if column in daily.PRODUCT_FINGERPRINT_INTEGER_COLUMNS else 'varchar(255)')
                definitions.append(f'`{column}` {kind} null')
            q.execute(f'create table `{schema}`.seed ({",".join(definitions)})')
            samples = [None, '', 'SKU', 'SKU', 'sku', 'SKU ', '中文\x1f"\\', 'é', 'e']
            for index, name in enumerate(samples):
                # Exact duplicate rows and two dates exercise multiset grouping.
                q.execute(f'''insert into `{schema}`.seed
                    (dt_date,local_sku,sales_qty,sales_amount) values (%s,%s,%s,%s)''',
                          (date(2026,1,1) if index < 7 else date(2026,1,2), name,
                           2 if index in (2,3) else index, Decimal('1.2345')))
            rows_sql = f'select * from `{schema}`.seed'
            hash_values = ','.join(daily._product_fingerprint_value_sql(c)
                                   for c in daily.PRODUCT_DAILY_COLUMNS if c not in {'created_at','updated_at'})
            old_crc = f'''select dt_date,count(*) as row_count,
                coalesce(sum(crc32(concat_ws(char(31),{hash_values}))),0) as checksum_sum,
                coalesce(bit_xor(crc32(concat_ws(char(31),{hash_values}))),0) as checksum_xor
                from ({rows_sql}) product_rows group by dt_date order by dt_date'''
            new_crc = daily._product_fingerprint_sql(rows_sql)
            new_hist = history.fingerprint_sql(rows_sql)
            product = next(s for s in source_specs() if s.local_name=='dashboard_label_source_performance')
            new_raw = raw.fingerprint_sql(product,['start_date','local_sku','sales_qty','sales_amount'],
                f'select dt_date as start_date,local_sku,sales_qty,sales_amount from `{schema}`.seed')
            for before,after in [(old_crc,new_crc),
                    (new_hist.replace('/*+ NO_MERGE(fingerprint_rows) */ ',''),new_hist),
                    (new_raw.replace('/*+ NO_MERGE(hashed) */ ',''),new_raw)]:
                q.execute(before); expected = q.fetchall()
                q.execute(after); actual = q.fetchall()
                assert actual == expected
                assert sum(int(row.get('row_count', row.get('rows_count'))) for row in actual) == 9
                q.execute('SHOW WARNINGS')
                assert not q.fetchall()
                q.execute('EXPLAIN FORMAT=JSON '+after)
                plan = next(iter(q.fetchone().values()))
                assert 'materialized_from_subquery' in plan
        finally:
            if created:
                q.execute(f'drop database `{schema}`')
