"""Read-only ERP overseas inventory, stored separately from FBA and local pools."""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json

TABLE = 'etl_datasync_test.dashboard_replenishment_oversea_snapshot'
CREATE_SQL = f"""create table if not exists {TABLE} (
    snapshot_date date not null,
    country_category varchar(64) not null,
    seller_name_new varchar(128) not null,
    seller_sku_adj varchar(128) not null,
    oversea_valid_quantity decimal(18,4) not null,
    oversea_shipping_quantity decimal(18,4) not null,
    source_time datetime not null,
    updated_at datetime not null default current_timestamp on update current_timestamp,
    primary key(snapshot_date,country_category,seller_name_new,seller_sku_adj)
) engine=InnoDB default charset=utf8mb4"""

# Parent nodes carry SCM pools; child rows and repeated FNSKUs must not be summed.
# Force the existing date index: a full-table scan of historical JSON is expensive.
SOURCE_SQL = """select id,create_time,
    json_object('sid',json_extract(basic_info,'$.sid'),
                'msku_fnsku_list',json_extract(basic_info,'$.msku_fnsku_list')) basic_info,
    scm_quantity_info
    from ods_datasync.lx_replenishment_suggest_restocking force index(idx_etl_job)
    where delete_flag=b'0' and parent_id=0
      and create_time>=%(snapshot_date)s and create_time<%(next_snapshot_date)s"""
SELLER_SQL = 'select sid,name,country from dwd_datasync.lx_basic_seller'
TASK_LOG_SQL = """select id,task_status,`count` from ods_datasync.ods_task_log
    where task_name='lx_replenishment_suggest_restocking' and delete_flag=b'0'
      and create_time>=%(snapshot_date)s and create_time<%(next_snapshot_date)s
    order by id desc limit 1"""
BATCH_COUNT_SQL = """select
    coalesce(sum(id < %(task_log_id)s),0) rows_n,
    coalesce(sum(id >= %(task_log_id)s),0) newer_n
    from ods_datasync.lx_replenishment_suggest_restocking force index(primary)
    where id >= %(first_parent_id)s and delete_flag=b'0'
      and create_time>=%(snapshot_date)s and create_time<%(next_snapshot_date)s"""


def validate_source_batch(task_log, stats):
    if not task_log or task_log.get('task_status')!='success' or int(task_log.get('count') or 0)<=0:
        raise RuntimeError('公司补货源当日采集未成功完成，停止补货生成')
    if int(stats.get('rows_n') or 0)!=int(task_log['count']) or int(stats.get('newer_n') or 0):
        raise RuntimeError('公司补货原始记录数与成功采集批次不符，停止补货生成')


def adjusted_msku(value):
    first=value.split(',',1)[0]
    if len(first.encode('utf-8'))>16:
        return first.split('-',1)[0].replace('amzn.gr.','')
    return first



def _quantity(value):
    try:
        number=Decimal(str(value))
    except (InvalidOperation,ValueError,TypeError) as exc:
        raise ValueError('海外仓数量缺失或无效') from exc
    if not number.is_finite() or number<0:
        raise ValueError('海外仓数量必须为非负数')
    return number


def aggregate_oversea_rows(raw_rows, sellers, snapshot_date):
    day=date.fromisoformat(str(snapshot_date)[:10])
    mapping={}
    for seller in sellers:
        sid=str(seller['sid']); identity=(str(seller['name'] or '').split('-')[0].strip(),seller['country'])
        if sid in mapping and mapping[sid]!=identity:
            raise ValueError('店铺sid存在冲突')
        mapping[sid]=identity
    latest={}
    for row in raw_rows:
        created=row['create_time']
        created=datetime.fromisoformat(str(created))
        if created.date()!=day:raise ValueError('海外仓来源日期与补货快照不一致')
        basic=json.loads(row['basic_info']);scm=json.loads(row['scm_quantity_info'])
        available=_quantity(scm.get('sc_quantity_oversea_valid'))
        transit=_quantity(scm.get('sc_quantity_oversea_shipping'))
        mskus={str(v.get('msku') or '').strip() for v in basic.get('msku_fnsku_list',[]) if v.get('msku')}
        if len(mskus)!=1:
            if available+transit:raise ValueError('非零海外仓父节点无法唯一归属MSKU')
            continue
        sid=str(basic.get('sid') or '')
        if sid not in mapping or not mapping[sid][0]:
            if available+transit:raise ValueError('海外仓来源店铺sid无法匹配')
            continue
        store,country=mapping[sid]
        if country=='英国':region='英国站'
        elif country in ('美国','加拿大','墨西哥','巴西'):region='北美站'
        else:region='欧洲站'  # Same country-category convention as the existing listing ETL.
        raw_msku=next(iter(mskus));msku=adjusted_msku(raw_msku);k=(sid,raw_msku)
        rank=(created,int(row['id']))
        item=dict(snapshot_date=day,country_category=region,seller_name_new=store,
                  seller_sku_adj=msku,oversea_valid_quantity=available,
                  oversea_shipping_quantity=transit,source_time=created)
        if k not in latest or rank>latest[k][0]:latest[k]=(rank,item)
    pools={}
    for rank,item in latest.values():
        key=(item['country_category'],item['seller_name_new'].casefold(),item['seller_sku_adj'])
        # Regional country views share the SCM pool. Choose one complete view;
        # MAX of each component could double-count an in-transit/received transition.
        candidate=(item['oversea_valid_quantity']+item['oversea_shipping_quantity'],rank)
        if key not in pools or candidate>pools[key][0]:pools[key]=(candidate,item)
    return [v[1] for k,v in sorted(pools.items())]


def sync_oversea_inventory(target, source, schemas, params):
    from etl.dashboard_daily_update import render_sql
    with source.cursor() as cursor:
        cursor.execute(TASK_LOG_SQL,params)
        task_rows=cursor.fetchall()
        task_log=task_rows[0] if task_rows else None
        if not task_log or task_log.get('task_status')!='success':
            raise RuntimeError('公司补货源当日采集未成功完成，停止补货生成')
        cursor.execute(render_sql(SOURCE_SQL,schemas),params)
        raw_rows=cursor.fetchall()
        if not raw_rows:raise RuntimeError('缺少同日海外仓来源批次，停止补货生成')
        batch_params={**params,'task_log_id':task_log['id'],'first_parent_id':min(int(r['id']) for r in raw_rows)}
        cursor.execute(BATCH_COUNT_SQL,batch_params)
        counts=cursor.fetchall()
        validate_source_batch(task_log,counts[0] if counts else {})
        cursor.execute(TASK_LOG_SQL,params)
        latest_logs=cursor.fetchall()
        if (latest_logs[0] if latest_logs else None)!=task_log:
            raise RuntimeError('公司补货来源批次在读取期间发生变化，停止补货生成')
        cursor.execute(render_sql(SELLER_SQL,schemas))
        sellers=cursor.fetchall()
    rows=aggregate_oversea_rows(raw_rows,sellers,params['snapshot_date'])
    if not rows:raise RuntimeError('海外仓来源没有可解析的商品，停止补货生成')
    positive=[r for r in rows if r['oversea_valid_quantity']+r['oversea_shipping_quantity']>0]
    table=render_sql(TABLE,schemas)
    fields=('snapshot_date','country_category','seller_name_new','seller_sku_adj',
            'oversea_valid_quantity','oversea_shipping_quantity','source_time')
    try:
        with target.cursor() as cursor:
            cursor.execute(f'delete from {table} where snapshot_date=%(snapshot_date)s',params)
            if positive:
                cursor.executemany(f"insert into {table} ({','.join(fields)}) values ({','.join(['%s']*len(fields))})",
                                   [tuple(r[f] for f in fields) for r in positive])
        target.commit()
    except Exception:
        target.rollback();raise
    print(f"[success] oversea_inventory_sync: source_parents={len(raw_rows)} objects={len(rows)} positive_pools={len(positive)}",flush=True)
    return len(positive)
