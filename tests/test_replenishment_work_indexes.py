import os
import re
from uuid import uuid4

import pytest

from etl import replenishment_update as update


EXPECTED = {
    'tmp_pur_plan_replenish_calc': [
        ('country_category', 'seller_name_new', 'seller_sku_adj'),
        ('country_category', 'max_asin'),
    ],
    'tmp_asin_merge_groups': [('country_category', 'max_asin')],
    'tmp_asin_merge_latest_performance': [('country_category', 'seller_name_new', 'seller_sku_adj')],
    'tmp_asin_merge_purchase_fields': [('country_category', 'max_asin')],
}


def schemas(name):
    return update.SchemaConfig(name, 'etl_datasync', 'dwd_datasync', 'temporary_dwd')


def creation_block(statements, table):
    position = next(i for i, sql in enumerate(statements) if sql.startswith(f'create table {table} as'))
    indexes = []
    for sql in statements[position+1:]:
        if not sql.lower().startswith('create index '):
            break
        indexes.append(sql)
    return statements[position], indexes


@pytest.mark.parametrize('schema', ['etl_datasync_test', 'isolated_index_check'])
def test_every_rebuild_creates_nonunique_indexes_in_the_selected_schema(schema):
    config = schemas(schema)
    statements = update.build_replenishment_result_statements(config)
    total = 0
    for logical_name, expected in EXPECTED.items():
        physical = update.render_replenishment_work_table(logical_name, config)
        _, indexes = creation_block(statements, physical)
        assert len(indexes) == len(expected), f'Indexes missing after rebuilding {physical}'
        actual = []
        for sql in indexes:
            assert f' on {physical} ' in sql
            assert 'unique' not in sql.lower()
            assert 'collate' not in sql.lower()
            actual.append(tuple(c.strip(' `') for c in sql.rsplit('(', 1)[1].rstrip(')').split(',')))
        assert actual == expected
        total += len(indexes)
    assert total == 5
    assert sum(sql.lower().startswith('create index ') for sql in statements) == 5


@pytest.mark.skipif(os.getenv('REPLENISHMENT_INDEX_MYSQL_TEST') != '1', reason='isolated MySQL opt-in')
def test_mysql_rebuild_twice_preserves_duplicate_null_case_and_space_keys():
    from pathlib import Path
    from etl.daily_update_runner import load_dashboard_environment
    from etl.dashboard_daily_update import connect_target
    load_dashboard_environment(Path.cwd())
    schema = 'replenishment_index_validation_' + uuid4().hex[:12]
    assert re.fullmatch(r'replenishment_index_validation_[0-9a-f]{12}', schema)
    conn = connect_target()
    try:
        with conn.cursor() as cursor:
            cursor.execute(f'create database `{schema}` character set utf8mb4 collate utf8mb4_0900_ai_ci')
            cursor.execute(f'''create table `{schema}`.seed (
                country_category varchar(64), seller_name_new varchar(128),
                seller_sku_adj varchar(128), max_asin varchar(64), quantity decimal(18,4))''')
            records = [('EU', 'shop', 'SKU', 'A', 10), ('EU', 'shop', 'SKU', 'A', 10),
                       ('EU', 'SHOP', 'sku', 'A', 20), ('EU', 'shop', 'SKU ', 'A', 30),
                       ('EU', None, None, None, 40)]
            cursor.executemany(f'insert into `{schema}`.seed values (%s,%s,%s,%s,%s)', records)
            cursor.execute(f'''select count(*) as n,sum(quantity) as qty from `{schema}`.seed
                where seller_name_new='shop' and seller_sku_adj='sku' ''')
            expected_match = cursor.fetchone()
            config = schemas(schema)
            statements = update.build_replenishment_result_statements(config)
            for _ in range(2):
                for logical_name, expected in EXPECTED.items():
                    physical = update.render_replenishment_work_table(logical_name, config)
                    create, indexes = creation_block(statements, physical)
                    assert len(indexes) == len(expected)
                    cursor.execute(f'drop table if exists {physical}')
                    cursor.execute(create.split(' as\n', 1)[0] + f' as select * from `{schema}`.seed')
                    for sql in indexes:
                        cursor.execute(sql)
                    cursor.execute(f'show index from {physical}')
                    observed = {}
                    for row in cursor.fetchall():
                        assert row['Non_unique'] == 1
                        observed.setdefault(row['Key_name'], []).append((row['Seq_in_index'], row['Column_name']))
                    assert sorted(tuple(c for _, c in sorted(v)) for v in observed.values()) == sorted(expected)
                    cursor.execute(f'select count(*) as n,sum(quantity) as qty from {physical}')
                    assert cursor.fetchone() == {'n': 5, 'qty': 110}
                    cursor.execute(f'''select count(*) as n,sum(quantity) as qty from {physical}
                        where seller_name_new='shop' and seller_sku_adj='sku' ''')
                    assert cursor.fetchone() == expected_match
    finally:
        with conn.cursor() as cursor:
            cursor.execute(f'drop database if exists `{schema}`')
        conn.close()
