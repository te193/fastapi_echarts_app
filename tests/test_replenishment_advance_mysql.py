"""Explicit opt-in: uses a fresh isolated schema, never alters source snapshots."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
import os
import re
from uuid import uuid4

import pytest

from etl import replenishment_advance as a
from etl import replenishment_update as u

pytestmark = pytest.mark.skipif(os.getenv('REPLENISHMENT_ADVANCE_MYSQL_TEST') != '1', reason='isolated MySQL opt-in')


@pytest.fixture
def db():
    conn = u.connect_target()
    schema = 'advance_validation_' + uuid4().hex[:12]
    assert re.fullmatch(r'advance_validation_[0-9a-f]{12}',schema)
    schemas = u.SchemaConfig(schema,'etl_datasync','dwd_datasync','temporary_dwd')
    c = a.load_campaign()
    c['items'] = c['items'][:2]  # one merged group and one standalone link
    day = date(2026,12,1)
    try:
        with conn.cursor() as q:
            q.execute(f'create database `{schema}` character set utf8mb4 collate utf8mb4_0900_ai_ci')
            for table in ('dashboard_pur_plan_replenish_data','dashboard_replenishment_disabled_store_sync',
                          'dashboard_replenishment_clearance_sync','dashboard_replenishment_supplier_moq_sync'):
                q.execute(f'create table `{schema}`.`{table}` like etl_datasync_test.`{table}`')
            a.ensure_tables(q,schema)
            group_table = u.render_replenishment_work_table('tmp_asin_merge_groups',schemas)
            calc_table = u.render_replenishment_work_table('tmp_pur_plan_replenish_calc',schemas)
            q.execute(f'''create table {group_table} (country_category varchar(64), max_asin varchar(64),
                group_daily_avg_sales decimal(30,14), group_support_inventory_qty decimal(24,4),group_replenish_comp_months int)''')
            q.execute(f'''create table {calc_table} (country_category varchar(64), max_asin varchar(64),
                seller_name_new varchar(128),seller_sku_adj varchar(128),max_sku varchar(128),
                sc_quantity_purchase_plan decimal(18,4),sc_quantity_purchase_shipping decimal(18,4))''')
            seeds=[]
            for n,item in enumerate(c['items']):
                q.execute('''select * from etl_datasync_test.dashboard_pur_plan_replenish_data
                    where cur_date='2026-11-17' and country_category=%s and seller_name_new=%s and seller_sku_adj=%s''',
                    (item['country'],item['store'],item['msku']))
                r=q.fetchone()
                assert r and r['max_asin']==item['asin']
                r.update(cur_date=day,daily_avg_sales=Decimal(10),support_inventory_qty=Decimal(1100),
                         effective_purchase_lead_days=Decimal(10),max_cg_box_pcs=Decimal(50),max_cg_price=Decimal(2),
                         max_cg_transport_costs=Decimal(0),replenish_qty=Decimal(0),replenish_box_qty=Decimal(0),
                         replenish_cost=Decimal(0),sales_change_rate_adj=Decimal(0),history_recovery_flag=0,
                         support_replenish_level='库存充足',support_replenish_level_sort=4,replenish_block_reason='',
                         asin_merge_flag=1 if n==0 else 0,asin_merge_target=f"{item['store']}/{item['msku']}")
                q.execute(f'''insert into `{schema}`.dashboard_pur_plan_replenish_data
                    ({','.join('`'+k+'`' for k in r)}) values ({','.join(['%s']*len(r))})''',tuple(r.values()))
                q.execute(f'insert into {group_table} values(%s,%s,10,1100,4)',(item['country'],item['asin']))
                q.execute(f'insert into {calc_table} values(%s,%s,%s,%s,%s,0,0)',
                          (item['country'],item['asin'],item['store'],item['msku'],item['sku']))
                seeds.append(r)
        conn.commit()
        prepared=dict(campaign=c,suppliers=[dict(sku=i['sku'],supplier_id=5562) for i in c['items']],orders=[],plans=[])
        yield conn,schemas,day,prepared,seeds
    finally:
        conn.rollback()
        with conn.cursor() as q:
            q.execute(f'drop database if exists `{schema}`')
        conn.close()


def counts(conn, schema):
    with conn.cursor() as q:
        q.execute(f'select replenish_qty,support_replenish_level,inventory_support_days,effective_purchase_lead_days from `{schema}`.dashboard_pur_plan_replenish_data order by max_sku')
        return q.fetchall()


def test_publish_rolls_back_together_and_moq_still_blocks(db):
    conn,s,day,p,seeds=db
    before=counts(conn,s.target_schema)
    assert a.apply_campaign(conn,s,day,prepared=p)==2
    assert [r['replenish_qty'] for r in counts(conn,s.target_schema)]==[300,300]
    conn.rollback()
    assert counts(conn,s.target_schema)==before
    with conn.cursor() as q:
        for table in ('dashboard_replenishment_advance_anchor','dashboard_replenishment_advance_audit'):
            q.execute(f'select count(*) n from `{s.target_schema}`.{table}')
            assert q.fetchone()['n']==0
    assert a.apply_campaign(conn,s,day,prepared=p)==2
    after=counts(conn,s.target_schema)
    for x,y in zip(before,after):
        assert y['support_replenish_level']=='提前补货'
        assert y['inventory_support_days']==x['inventory_support_days']
        assert y['effective_purchase_lead_days']==x['effective_purchase_lead_days']
    with conn.cursor() as q:
        q.execute(f'insert into `{s.target_schema}`.dashboard_replenishment_supplier_moq_sync(snapshot_date,sku,supplier_moq) values(%s,%s,500)',(day,p['campaign']['items'][0]['sku']))
        for statement in u.STEPS['moq_gating'].statements:
            q.execute(u.render_replenishment_sql(statement,s),{'snapshot_date':day})
        q.execute(f'''select moq_status,calculated_replenish_qty,executable_replenish_qty from `{s.target_schema}`.dashboard_pur_plan_replenish_data where max_sku=%s''',(p['campaign']['items'][0]['sku'],))
        assert q.fetchone()==dict(moq_status='below_minimum',calculated_replenish_qty=Decimal(300),executable_replenish_qty=Decimal(0))


def test_rerun_and_next_day_arrival_do_not_roll_to_second_batch(db):
    conn,s,day,p,seeds=db
    assert a.apply_campaign(conn,s,day,prepared=p)==2
    conn.commit()
    with conn.cursor() as q:
        q.execute(f"update `{s.target_schema}`.dashboard_pur_plan_replenish_data set replenish_qty=0,support_replenish_level='库存充足',support_replenish_level_sort=4,replenish_block_reason='' ")
    assert a.apply_campaign(conn,s,day,prepared=p)==2
    conn.commit()
    with conn.cursor() as q:
        q.execute(f"update `{s.target_schema}`.dashboard_pur_plan_replenish_data set cur_date='2026-12-02',replenish_qty=0,support_inventory_qty=1390,support_replenish_level='库存充足',support_replenish_level_sort=4,replenish_block_reason='' ")
        q.execute(f"update {u.render_replenishment_work_table('tmp_asin_merge_groups',s)} set group_support_inventory_qty=1390")
    assert a.apply_campaign(conn,s,date(2026,12,2),prepared=p)==0
    assert all(r['replenish_qty']==0 for r in counts(conn,s.target_schema))


@pytest.mark.parametrize('gate',['supplier','disabled','clearance','target','purchase','group_purchase','fresh_group_order'])
def test_exclusions_skip_only_affected_item_and_keep_audit(db,gate):
    conn,s,day,p,seeds=db
    item=p['campaign']['items'][0]
    with conn.cursor() as q:
        if gate=='supplier':p['suppliers'][0]['supplier_id']=999
        if gate=='disabled':q.execute(f'insert into `{s.target_schema}`.dashboard_replenishment_disabled_store_sync(seller_name_new,country_category) values(%s,%s)',(item['store'].lower(),item['country']))
        if gate=='clearance':q.execute(f'insert into `{s.target_schema}`.dashboard_replenishment_clearance_sync(store,msku) values(%s,%s)',('全部',item['msku']))
        if gate=='target':q.execute(f"update `{s.target_schema}`.dashboard_pur_plan_replenish_data set asin_merge_target='other/link' where max_sku=%s",(item['sku'],))
        if gate=='purchase':p['orders']=[dict(sku=item['sku'],msku=item['msku'],status='待到货')]
        if gate=='group_purchase':q.execute(f'insert into {u.render_replenishment_work_table("tmp_pur_plan_replenish_calc",s)} values(%s,%s,%s,%s,%s,100,0)',(item['country'],item['asin'],'unpublished','other','other-sku'))
        if gate=='fresh_group_order':
            q.execute(f'insert into {u.render_replenishment_work_table("tmp_pur_plan_replenish_calc",s)} values(%s,%s,%s,%s,%s,0,0)',(item['country'],item['asin'],'unpublished','other','other-sku'))
            p['orders']=[dict(sku='other-sku',msku='other',status='待到货',order_create_time='2026-12-01')]
    assert a.apply_campaign(conn,s,day,prepared=p)==1
    with conn.cursor() as q:
        q.execute(f'select status from `{s.target_schema}`.dashboard_replenishment_advance_audit where msku=%s',(item['msku'],))
        assert q.fetchone()['status'] in ('purchase_pending','ineligible')


def test_source_failure_precedes_result_rebuild(monkeypatch):
    from unittest.mock import MagicMock
    conn=MagicMock()
    monkeypatch.setattr(a,'prepare_campaign',lambda *args: (_ for _ in ()).throw(RuntimeError('unavailable')))
    monkeypatch.setattr(u,'log_task',lambda *args: None)
    with pytest.raises(RuntimeError,match='unavailable'):
        u.execute_sql_step(conn,u.SchemaConfig('test','etl','dwd','pricing'),u.STEPS['replenishment_result'],{'snapshot_date':date(2026,12,1)})
    conn.cursor.assert_not_called()
