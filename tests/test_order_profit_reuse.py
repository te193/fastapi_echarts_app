from etl import replenishment_update as r
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest


def test_both_rankings_reuse_order_base_without_changing_order_or_thresholds():
    sql=r.SELECT_ORDER_PROFIT_SOURCE_SYNC_SQL
    assert sql.count('NO_MERGE(order_base)') == 2
    assert sql.count('order by create_time desc, amazon_order_id desc') == 1
    assert 'order by order_base.create_time desc, order_base.amazon_order_id desc' in sql
    assert 'where rn_5 <= 5' in sql and 'where rn_20 <= 20' in sql
    assert 'having count(*) = 5' in sql


@pytest.mark.skipif(os.getenv('DASHBOARD_ETL_PERF_MYSQL')!='1',reason='isolated MySQL opt-in')
def test_mysql_country_selection_tied_orders_duplicates_and_date_boundaries():
    from etl.daily_update_runner import load_dashboard_environment
    from etl.dashboard_daily_update import connect_target
    load_dashboard_environment(Path.cwd())
    schema='order_reuse_validation_'+uuid4().hex[:12]
    created=False
    with connect_target() as c,c.cursor() as q:
        try:
            q.execute(f'create database `{schema}` character set utf8mb4 collate utf8mb4_0900_ai_ci');created=True
            q.execute(f'''create table `{schema}`.orders (id bigint primary key auto_increment,
                create_time datetime,country varchar(64),amazon_order_id varchar(128),
                seller_name varchar(128),seller_sku varchar(128),sales_price_amount decimal(18,4),profit decimal(18,4))''')
            records=[]
            for country in ('德国','法国','英国'):
                for i in range(30):
                    records.append(('2026-11-08 12:00:00',country,'same-order','shop-DE','SKU',10,i%7-2))
                records.extend([('2026-08-10 00:00:00',country,'old','shop-DE','SKU',1000,999),
                                ('2026-11-10 00:00:00',country,'future','shop-DE','SKU',1000,999)])
            records.extend([('2026-11-08', '德国',str(i),'shop-DE','ZERO',0,10) for i in range(5)])
            records.extend([('2026-11-08', '德国',str(i),'shop-DE','SHORT',10,10) for i in range(4)])
            q.executemany(f'insert into `{schema}`.orders (create_time,country,amazon_order_id,seller_name,seller_sku,sales_price_amount,profit) values (%s,%s,%s,%s,%s,%s,%s)',records)
            after=r.SELECT_ORDER_PROFIT_SOURCE_SYNC_SQL.replace('dwd_datasync.lx_sales_mws_orders_detail',f'`{schema}`.orders')
            before=after.replace(' /*+ NO_MERGE(order_base) */','')
            results=[]
            for sql in (before,after):
                q.execute(sql,{'biz_date':'2026-11-09'})
                results.append(sorted(json.dumps(row,sort_keys=True,default=str) for row in q.fetchall()))
            assert results[0]==results[1]
            assert len(results[1])==2  # Europe and UK; zero/insufficient countries excluded.
        finally:
            if created:q.execute(f'drop database `{schema}`')
