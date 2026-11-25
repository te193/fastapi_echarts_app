import sqlite3
import pytest
from unittest.mock import MagicMock
from etl.replenishment_manual_holds import load_holds, manual_hold_condition
from etl import replenishment_update as update


def test_hold_is_exact_store_sku_country_and_survives_empty_remote_list():
    condition = manual_hold_condition('r', [
        {'country_category': '北美站', 'store': 'test-store', 'msku': 'HOLD-1'},
    ])
    with sqlite3.connect(':memory:') as c:
        c.execute('create table candidates(country_category text,seller_name_new text,seller_sku_adj text)')
        c.executemany('insert into candidates values(?,?,?)',[
            ('北美站', ' test-store ', 'HOLD-1'), ('欧洲站', 'test-store', 'HOLD-1'),
            ('北美站', 'other', 'HOLD-1'), ('北美站', 'test-store', 'HOLD-2')])
        assert c.execute(f'select count(*) from candidates r where {condition}').fetchone()[0] == 1
        assert c.execute(f'select count(*) from candidates r where not {condition}').fetchone()[0] == 3


def test_hold_blocks_final_output_and_asin_target_even_without_clearance():
    sql=update.REPLENISHMENT_RESULT_SQL
    target=next(s for s in update.split_sql_statements(sql) if s.startswith('create temporary table tmp_asin_merge_targets'))
    final=next(s for s in update.split_sql_statements(sql) if s.startswith('insert into etl_datasync_test.dashboard_pur_plan_replenish_data'))
    assert manual_hold_condition('calc') in target
    assert manual_hold_condition('merged') in final
    assert manual_hold_condition('calc') in update.clearance_reference_targets_sql()


def test_invalid_or_disabled_config(tmp_path):
    p=tmp_path/'holds.json';p.write_text('[{"enabled":false}]',encoding='utf-8')
    assert load_holds(p)==[]
    assert manual_hold_condition('r',[])=='(0=1)'
    p.write_text('[{"enabled":true,"store":"全部","msku":"X","country_category":"北美站"}]',encoding='utf-8')
    with pytest.raises(ValueError):load_holds(p)


def test_production_final_predicate_blocks_hold_with_empty_remote_clearance():
    held_rows = [(hold['country_category'], hold['store'], hold['msku']) for hold in load_holds()]
    allowed_rows = [('北美站', 'test-store', 'UNRESTRICTED-FIXTURE')]
    with sqlite3.connect(':memory:') as c:
        c.execute("attach database ':memory:' as etl_datasync_test")
        c.execute('create table etl_datasync_test.dashboard_replenishment_clearance_sync(msku text,store text)')
        c.execute('create table candidates(country_category text,seller_name_new text,seller_sku_adj text)')
        c.executemany('insert into candidates values(?,?,?)', held_rows + allowed_rows)
        sql=next(s for s in update.split_sql_statements(update.REPLENISHMENT_RESULT_SQL)
                 if s.startswith('insert into etl_datasync_test.dashboard_pur_plan_replenish_data'))
        tail=sql.rsplit(') merged',1)[1].strip().rstrip(';')
        assert c.execute('select * from candidates merged ' + tail).fetchall() == allowed_rows


def test_validation_also_checks_manual_holds():
    conn=MagicMock();cur=conn.cursor.return_value.__enter__.return_value
    cur.fetchone.return_value={'row_count':5,'clearance_count':0}
    schemas=update.SchemaConfig(target_schema='etl_datasync_test',etl_source_schema='etl_datasync',
        dwd_source_schema='dwd_datasync',pricing_source_schema='temporary_dwd')
    update.validate_replenishment_result(conn,schemas,{'snapshot_date':'2026-11-12'})
    sql=cur.execute.call_args.args[0]
    assert manual_hold_condition('r') in sql
    assert '{manual_hold_condition' not in sql
