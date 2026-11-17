import importlib
import json
import os
from datetime import date,timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from etl import dashboard_daily_update as d, shared_product_inputs as shared


class Cursor:
    def __init__(self, conn): self.conn=conn; self.rows=[]; self.rowcount=conn.count
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def execute(self, sql, args=None):
        self.conn.calls.append((sql,args))
        if '@@server_uuid' in sql:self.rows=[self.conn.semantics]
        elif 'get_lock(' in sql:self.rows=[{'acquired':self.conn.lock}]
        elif 'manifest_json' in sql:self.rows=[{'manifest_json':json.dumps({'sources':[self.conn.item]})}]
        elif sql.startswith('insert ') and self.conn.error:
            if isinstance(self.conn.error,Exception):raise self.conn.error
            raise RuntimeError('insert failed')
        else:self.rows=[]
    def fetchall(self): return self.rows
    def fetchone(self): return self.rows[0] if self.rows else None


class Connection:
    def __init__(self,item):
        self.item=item;self.calls=[];self.lock=1;self.error=False;self.count=7;self.autocommit=False
        self.semantics=dict(server_uuid='same-server',sql_mode='strict',collation_connection='utf8mb4_0900_ai_ci',time_zone='SYSTEM',
                            div_precision_increment=4,default_week_format=0,sql_select_limit=2**64-1)
    def cursor(self): return Cursor(self)
    def get_autocommit(self):return self.autocommit


def fixture(monkeypatch):
    monkeypatch.setenv(shared.RUN_ENV,'bulk_test')
    item={'local_name':shared.LOCAL_TABLE,'columns':list(shared.PRODUCT_COLUMNS),'sha256':'a'*64,
          'shared_acquisition':{'run_id':'bulk_test','version':shared.CONTRACT_VERSION}}
    target=Connection(item)
    raw=Connection(item);raw.semantics={**raw.semantics,'time_zone':'+08:00'}
    source=shared.LocalProductConnection(raw,'dwd_datasync','owned_inputs')
    source.shared_product_item=item
    cfg=d.SchemaConfig('owned_inputs','etl_datasync','dwd_datasync','temporary_dwd')
    original=d.STEPS['product_performance_daily']
    step=d.SourceLoadStep(original.name,original.delete_statement,original.source_select_statement,
                          'owned_result.daily',original.target_columns)
    return target,source,cfg,step,d.render_sql(step.source_select_statement,cfg),{'product_full_load':0}


def call(args):
    return importlib.import_module('etl.shared_product_bulk').try_insert_shared_product_rows(*args)


def test_same_generation_uses_native_insert_with_identical_columns_and_no_commit(monkeypatch):
    args=fixture(monkeypatch)
    assert call(args)==7
    statements=[sql for sql,_ in args[0].calls]
    insert=next(sql for sql in statements if sql.startswith('insert '))
    assert 'owned_result.daily (' in insert
    assert 'owned_inputs.dashboard_label_source_performance' in insert
    assert 'dwd_datasync.lx_statistics_product_performance' not in insert
    assert ' values (' not in insert
    assert statements[-1].startswith('select release_lock(')
    zones=[values for sql,values in args[0].calls if sql.startswith('set session time_zone')]
    assert zones==[('+08:00',),('SYSTEM',)]


@pytest.mark.parametrize('scenario',['generation','lock','server','mode','precision','select_limit'])
def test_unsafe_native_copy_falls_back_without_inserting(monkeypatch,scenario):
    args=fixture(monkeypatch);target=args[0]
    if scenario=='generation':target.item={**target.item,'sha256':'b'*64}
    elif scenario=='lock':target.lock=0
    elif scenario=='server':target.semantics={**target.semantics,'server_uuid':'other-server'}
    elif scenario=='mode':target.semantics={**target.semantics,'sql_mode':'other-mode'}
    elif scenario=='precision':target.semantics={**target.semantics,'div_precision_increment':8}
    else:
        target.semantics['sql_select_limit']=7
        args[1].raw.semantics['sql_select_limit']=7
    assert call(args) is None
    assert not any(sql.startswith('insert ') for sql,_ in target.calls)
    if scenario=='generation':assert target.calls[-1][0].startswith('select release_lock(')


def test_native_insert_failure_restores_timezone_and_releases_lock(monkeypatch):
    args=fixture(monkeypatch);args[0].error=True
    with pytest.raises(RuntimeError,match='insert failed'):call(args)
    assert ('set session time_zone=%s',('SYSTEM',)) in args[0].calls
    assert args[0].calls[-1][0].startswith('select release_lock(')


def test_zero_rows_is_a_successful_native_copy_not_a_fallback(monkeypatch):
    args=fixture(monkeypatch);args[0].count=0
    assert call(args)==0


def test_select_conversion_warning_keeps_legacy_behavior_via_savepoint_fallback(monkeypatch):
    import pymysql
    args=fixture(monkeypatch);args[0].error=pymysql.err.DataError(1292,'invalid source numeric text')
    assert call(args) is None
    statements=[sql for sql,_ in args[0].calls]
    assert any(s.startswith('rollback to savepoint ') for s in statements)
    assert any(s.startswith('release savepoint ') for s in statements)
    assert ('set session time_zone=%s',('SYSTEM',)) in args[0].calls


def test_autocommit_target_cannot_enter_native_transaction_path(monkeypatch):
    args=fixture(monkeypatch);args[0].autocommit=True
    assert call(args) is None
    assert not any(sql.startswith('insert ') for sql,_ in args[0].calls)


@pytest.fixture
def mysql_bulk(monkeypatch):
    if os.getenv('DASHBOARD_ETL_PERF_MYSQL')!='1':pytest.skip('isolated MySQL opt-in')
    from etl.daily_update_runner import load_dashboard_environment
    load_dashboard_environment(Path.cwd())
    schema='test_etl_shared_bulkguard_'+uuid4().hex[:10]
    prod=d.build_schema_config().target_schema
    marker={'local_name':shared.LOCAL_TABLE,'columns':list(shared.PRODUCT_COLUMNS),'sha256':'a'*64,
            'shared_acquisition':{'run_id':'bulk_guard_mysql','version':shared.CONTRACT_VERSION}}
    monkeypatch.setenv(shared.RUN_ENV,'bulk_guard_mysql')
    admin=d.connect_target();target=d.connect_target();reader=d.connect_target()
    created=False
    try:
        with admin.cursor() as q:
            q.execute(f'create database `{schema}`');created=True
            q.execute(f'create table `{schema}`.{shared.LOCAL_TABLE} like `{prod}`.{shared.LOCAL_TABLE}')
            q.execute(f'insert into `{schema}`.{shared.LOCAL_TABLE} select * from `{prod}`.{shared.LOCAL_TABLE} limit 3')
            q.execute(f'create table `{schema}`.facts like `{prod}`.dashboard_product_performance_daily')
            q.execute(f'create table `{schema}`.dashboard_label_local_input (singleton int primary key,manifest_json json)')
            q.execute(f'insert into `{schema}`.dashboard_label_local_input values (1,%s)',(json.dumps({'sources':[marker]}),))
            q.execute(f'select min(start_date) as lo,max(start_date) as hi from `{schema}`.{shared.LOCAL_TABLE}')
            bounds=q.fetchone()
        admin.commit()
        lo,hi=(date.fromisoformat(str(bounds[x])[:10]) for x in ('lo','hi'))
        with reader.cursor() as q:
            q.execute("set session time_zone='+08:00'")
            q.execute('start transaction with consistent snapshot, read only')
        from pymysql.cursors import SSDictCursor
        reader.cursorclass=SSDictCursor
        source=shared.LocalProductConnection(reader,'dwd_datasync',schema);source.shared_product_item=marker
        cfg=d.SchemaConfig(schema,'etl_datasync','dwd_datasync','temporary_dwd')
        original=d.STEPS['product_performance_daily']
        step=d.SourceLoadStep(original.name,f'delete from `{schema}`.facts where dt_date between %(product_start_date)s and %(product_end_date)s',
                             original.source_select_statement,schema+'.facts',original.target_columns)
        params={'product_full_load':0,'product_start_date':lo,'product_end_date':hi,'next_product_end_date':hi+timedelta(days=1)}
        args=(target,source,cfg,step,d.render_sql(step.source_select_statement,cfg),params)
        yield args,admin,schema
    finally:
        target.close();reader.close();admin.close()
        if created:
            with d.connect_target() as conn,conn.cursor() as q:q.execute(f'drop database `{schema}`')


def test_mysql_incremental_loader_uses_native_insert_and_keeps_transaction_atomic(mysql_bulk):
    args,admin,schema=mysql_bulk
    target,source,cfg,step,sql,params=args
    insert=d.build_target_insert_sql(step.target_table,step.target_columns,cfg)
    count,days=d._execute_incremental_product_source_load(target,source,cfg,step,sql,insert,params,1)
    assert count>0 and days
    with admin.cursor() as q:
        q.execute(f'select count(*) as n from `{schema}`.facts');assert q.fetchone()['n']==0
    target.rollback();admin.rollback()
    with admin.cursor() as q:
        q.execute(f'select count(*) as n from `{schema}`.facts');assert q.fetchone()['n']==0


@pytest.mark.parametrize('reason',['generation','lock'])
def test_mysql_stale_generation_and_busy_publisher_fall_back_without_writes(mysql_bulk,reason):
    args,admin,schema=mysql_bulk
    lock='label_local_generation:'+schema
    try:
        with admin.cursor() as q:
            if reason=='generation':
                marker={**args[1].shared_product_item,'sha256':'b'*64}
                q.execute(f'update `{schema}`.dashboard_label_local_input set manifest_json=%s',(json.dumps({'sources':[marker]}),))
                admin.commit()
            else:
                q.execute('select get_lock(%s,0) as acquired',(lock,));assert q.fetchone()['acquired']==1
        assert call(args) is None
        with args[0].cursor() as q:
            q.execute(f'select count(*) as n from `{schema}`.facts');assert q.fetchone()['n']==0
    finally:
        args[0].rollback()
        with admin.cursor() as q:q.execute('select release_lock(%s)',(lock,))


def test_mysql_insert_failure_restores_zone_releases_lock_and_can_be_rolled_back(mysql_bulk):
    import pymysql
    args,admin,schema=mysql_bulk
    target=args[0]
    with target.cursor() as q:
        q.execute('select @@session.time_zone as value');zone=q.fetchone()['value']
    assert call(args)>0
    with target.cursor() as q:
        q.execute(f'update `{schema}`.facts set sales_qty=123')
    target.commit()
    with target.cursor() as q:
        q.execute(f'select * from `{schema}`.facts order by dt_date,item_key');original=q.fetchall()
        q.execute(f'delete from `{schema}`.facts')
    assert call(args)>0
    with pytest.raises(pymysql.err.IntegrityError):call(args)
    with target.cursor() as q:
        q.execute('select @@session.time_zone as value');assert q.fetchone()['value']==zone
        q.execute('select is_used_lock(%s) as owner',('label_local_generation:'+schema,));assert q.fetchone()['owner'] is None
    target.rollback();admin.rollback()
    with admin.cursor() as q:
        q.execute(f'select * from `{schema}`.facts order by dt_date,item_key');assert q.fetchall()==original


def test_mysql_source_numeric_warning_falls_back_to_original_select_semantics(mysql_bulk):
    args,admin,schema=mysql_bulk
    target,source,cfg,step,sql,params=args
    text=step.source_select_statement.replace('sum(volume)',"sum(volume + 'not-numeric')",1)
    bad_step=d.SourceLoadStep(step.name,step.delete_statement,text,step.target_table,step.target_columns)
    bad_sql=d.render_sql(text,cfg)
    assert call((target,source,cfg,bad_step,bad_sql,params)) is None
    # The original SELECT remains executable and its converted rows can still
    # be inserted, preserving legacy behavior for malformed source values.
    with source.cursor() as q:
        q.execute(bad_sql,params);rows=q.fetchall();assert rows
    with target.cursor() as q:
        q.executemany(d.build_target_insert_sql(step.target_table,step.target_columns,cfg),rows)
    target.rollback()
