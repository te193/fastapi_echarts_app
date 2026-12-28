"""Dated, scoped advance of ONE normal procurement batch; never places orders.

The normal-order anchor stays fixed across refreshes. Real inventory, lead time
and current sellable days are never replaced by projected values.
"""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP
import json
from pathlib import Path
import re

CONFIG_PATH = Path(__file__).resolve().parents[1] / 'config/replenishment_advance.json'
REASON = '搬厂提前补货'
ZERO = Decimal(0)


def load_campaign(path=CONFIG_PATH):
    c = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(c.get('enabled'), bool) or not re.fullmatch(r'[a-z0-9-]{1,80}', c.get('id', '')):
        raise ValueError('Invalid advance campaign')
    for key in ('start', 'end', 'normal_order_cutoff'):
        c[key] = date.fromisoformat(c[key])
    if not c['start'] <= c['end'] <= c['normal_order_cutoff']:
        raise ValueError('Invalid advance dates')
    seen = set()
    for i in c['items']:
        if any(not isinstance(i.get(k), str) or not i[k].strip() for k in ('sku','store','msku','asin','country')):
            raise ValueError('Advance identity must be complete')
        key = identity(i)
        if key in seen:
            raise ValueError('Duplicate advance identity')
        seen.add(key)
    return c


def identity(item):
    return (item['country'], item['store'].strip().casefold(), item['msku'].strip())


def active(c, day):
    return c['enabled'] and c['start'] <= day <= c['end']


def number(value):
    try:
        n = Decimal(str(value))
        return n if n.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def valid_metrics(m):
    return (all(number(m.get(k)) is not None for k in ('daily','stock','lead','months','factor','box','unit_cost'))
            and m['daily'] > 0 and m['stock'] >= 0 and m['lead'] >= 0
            and m['months'] > 0 and m['factor'] >= 0 and m['box'] >= 0 and m['unit_cost'] >= 0)


def make_anchor(day, m):
    if not valid_metrics(m):
        return None
    days = max(0, int((m['stock'] / m['daily'] - m['lead'] - 90).to_integral_value(rounding=ROUND_CEILING)))
    # Out-of-range forecasts are unusable evidence, not requests for unlimited stock.
    if days > 3650:
        return None
    return dict(normal_date=day + timedelta(days=days), normal_on_entry=m['normal_qty'] > 0)


def calculate(day, m, anchor, cutoff):
    result = dict(status='invalid_metrics', qty=ZERO, boxes=ZERO, cost=ZERO, need=ZERO)
    if not m.get('eligible'):
        return {**result, 'status':'ineligible'}
    if not valid_metrics(m) or not anchor:
        return result
    if m['normal_qty'] > 0 or anchor['normal_on_entry']:
        return {**result, 'status':'normal'}
    if m.get('purchase_pending'):
        return {**result, 'status':'purchase_pending'}
    if anchor['normal_date'] > cutoff:
        return {**result, 'status':'outside_horizon'}
    if anchor['normal_date'] < day:
        return {**result, 'status':'normal_window_reached'}
    projected_arrival = max(m['stock'] - m['daily'] * ((anchor['normal_date'] - day).days + m['lead']), ZERO)
    need = max(m['months'] * 30 * m['daily'] - projected_arrival, ZERO)
    if need <= 0:
        return {**result, 'status':'covered'}
    if m['box'] > 0:
        boxes = max((need * m['factor'] / m['box']).quantize(Decimal(1), rounding=ROUND_HALF_UP), Decimal(1))
        qty = boxes * m['box']
    else:
        boxes = ZERO
        qty = max((need * m['factor']).quantize(Decimal(1), rounding=ROUND_HALF_UP), Decimal(50))
    return dict(status='advance', qty=qty, boxes=boxes, cost=qty*m['unit_cost'], need=need)


def metrics_for(item, row, group=None):
    merged = row.get('asin_merge_flag') == 1
    same = (row.get('max_sku') == item['sku'] and row.get('max_asin') == item['asin']
            and row.get('country_category') == item['country']
            and str(row.get('seller_name_new','')).casefold() == item['store'].casefold()
            and row.get('seller_sku_adj') == item['msku'])
    if merged:
        target = f"{row.get('seller_name_new')}/{row.get('seller_sku_adj')}"
        same = same and row.get('asin_merge_target') == target and group is not None
        daily = number((group or {}).get('group_daily_avg_sales'))
        stock = number((group or {}).get('group_support_inventory_qty'))
        months = number((group or {}).get('group_replenish_comp_months'))
    else:
        daily, stock, months = number(row.get('daily_avg_sales')), number(row.get('support_inventory_qty')), Decimal(4)
    change = number(row.get('sales_change_rate_adj'))
    factor = 1 + change if change is not None and 1 + change >= 0 else Decimal(1)
    price, transport = number(row.get('max_cg_price')), number(row.get('max_cg_transport_costs'))
    return dict(daily=daily, stock=stock, lead=number(row.get('effective_purchase_lead_days')),
                months=months, factor=factor, box=number(row.get('max_cg_box_pcs') or 0),
                unit_cost=price+transport if price is not None and transport is not None else None,
                normal_qty=(number(row.get('replenish_qty')) or ZERO) or
                           (Decimal(1) if row.get('history_recovery_flag') == 1 else ZERO),
                eligible=same and row.get('replenish_block_reason') not in ('被跟卖点不补货','无可承接补货店铺'),
                purchase_pending=False)


def has_purchase(item, orders, plans, start):
    """Pause ambiguous/partial orders for review instead of inventing allocation.

    Completed receipts created within this campaign also pause it, until the
    five-day window closes, avoiding a sync lag between purchase and inventory.
    """
    for records, status_key, time_key in ((orders,'status','order_create_time'), (plans,'status_text','plan_create_time')):
        for r in records:
            if r.get('sku') != item['sku']:
                continue
            msku = str(r.get('msku') or '').strip()
            if msku:
                try:
                    keys = json.loads(msku) if msku.startswith('[') else re.split(r'[,;，]', msku)
                except (TypeError, ValueError):
                    keys = None
                if keys is not None and item['msku'] not in keys:
                    continue
            status = str(r.get(status_key) or '').strip()
            if status in ('作废','已作废','(审批流)作废','驳回','已驳回','取消','已取消'):
                continue
            created = str(r.get(time_key) or '')[:10]
            if status not in ('完成','已完成') or not created or created >= start.isoformat():
                return True
    return False


def schema_name(value):
    if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]{0,63}', value):
        raise ValueError('Invalid schema')
    return value


def ensure_tables(cursor, schema):
    schema = schema_name(schema)
    cursor.execute(f'''create table if not exists `{schema}`.dashboard_replenishment_advance_anchor (
        campaign_id varchar(80) not null, country_category varchar(64) not null,
        store varchar(128) not null, msku varchar(128) not null,
        basis_date date not null, normal_order_date date not null, normal_on_entry tinyint not null,
        basis_json json not null,
        primary key(campaign_id,country_category,store,msku)
    ) engine=InnoDB default charset=utf8mb4''')
    cursor.execute(f'''create table if not exists `{schema}`.dashboard_replenishment_advance_audit (
        campaign_id varchar(80) not null, snapshot_date date not null,
        country_category varchar(64) not null, store varchar(128) not null, msku varchar(128) not null,
        status varchar(40) not null, detail_json json not null,
        primary key(campaign_id,snapshot_date,country_category,store,msku)
    ) engine=InnoDB default charset=utf8mb4''')


def prepare_campaign(day, schemas, *, campaign=None, source_factory=None):
    c = campaign or load_campaign()
    if not active(c, day):
        return None
    if source_factory is None:
        from etl.dashboard_daily_update import connect_source
        source_factory = connect_source
    dwd = schema_name(schemas.dwd_source_schema)
    skus = sorted({i['sku'] for i in c['items']})
    placeholders = ','.join(['%s']*len(skus))
    with source_factory() as conn, conn.cursor() as q:
        q.execute(f'''select sku,supplier_id,is_primary from `{dwd}`.lx_product_local_product_info_GongYingShangBaoJia
            where sku in ({placeholders}) and is_primary='是' ''', skus)
        suppliers = q.fetchall()
        # Groups can contain other SKUs, including members not in final output.
        # Read active/recent documents once, then match complete fresh group keys.
        q.execute(f'''select sku,msku,status,order_create_time from `{dwd}`.lx_purchase_purchase_order
            where trim(coalesce(status,'')) not in ('作废','已作废','(审批流)作废','驳回','已驳回','取消','已取消')
              and (trim(coalesce(status,'')) not in ('完成','已完成') or coalesce(order_create_time,'')='' or order_create_time >= %s)''',
            (c['start'].isoformat(),))
        orders = q.fetchall()
        q.execute(f'''select sku,msku,status_text,plan_create_time from `{dwd}`.lx_purchase_purchase_plan
            where trim(coalesce(status_text,'')) not in ('作废','已作废','(审批流)作废','驳回','已驳回','取消','已取消')
              and (trim(coalesce(status_text,'')) not in ('完成','已完成') or coalesce(plan_create_time,'')='' or plan_create_time >= %s)''',
            (c['start'].isoformat(),))
        plans = q.fetchall()
    return dict(campaign=c, suppliers=suppliers, orders=orders, plans=plans)


def apply_campaign(conn, schemas, day, *, source_factory=None, prepared=None, clear_regular=True):
    """Called inside the normal result transaction, before its commit and MOQ.

    No commit or DDL here. Caller prepares source evidence before rebuilding
    results, so source failure cannot silently publish unverified advance demand.
    """
    prepared = prepared or prepare_campaign(day, schemas, source_factory=source_factory)
    if prepared is None:
        return 0
    c = prepared['campaign']
    if not active(c, day):
        return 0
    schema = schema_name(schemas.target_schema)
    from etl.replenishment_update import render_replenishment_work_table
    from etl.replenishment_manual_holds import load_holds
    held = {(h['country_category'],h['store'],h['msku']) for h in load_holds()}
    encode = lambda obj: json.dumps(obj, ensure_ascii=False, default=str)
    changed = 0
    with conn.cursor() as q:
        q.execute(f'select seller_name_new,country_category from `{schema}`.dashboard_replenishment_disabled_store_sync')
        disabled = {(r['seller_name_new'].strip().casefold(), r['country_category'].strip()) for r in q.fetchall()}
        q.execute(f'select store,msku from `{schema}`.dashboard_replenishment_clearance_sync')
        clearance = {(r['store'].strip().casefold(),r['msku'].strip()) for r in q.fetchall()}
        for item in c['items']:
            country, store, msku = identity(item)
            key = (c['id'],country,store,msku)
            q.execute(f'''select * from `{schema}`.dashboard_pur_plan_replenish_data
                where cur_date=%s and country_category=%s and seller_name_new=%s and seller_sku_adj=%s''',
                (day,country,item['store'],msku))
            rows = q.fetchall()
            result = dict(status='missing_or_duplicate',qty=ZERO)
            anchor = None
            m = {}
            if len(rows) == 1:
                row = rows[0]
                group = None
                if row['asin_merge_flag'] == 1:
                    table = render_replenishment_work_table('tmp_asin_merge_groups',schemas)
                    q.execute(f'select * from {table} where country_category=%s and max_asin=%s',(country,row['max_asin']))
                    groups = q.fetchall()
                    group = groups[0] if len(groups) == 1 else None
                m = metrics_for(item,row,group)
                supplier_ids = {str(r['supplier_id']) for r in prepared['suppliers'] if r['sku']==item['sku']}
                m['eligible'] = (m['eligible'] and supplier_ids == {str(c['supplier_id'])}
                    and (store, country) not in disabled and (country,store,msku) not in held
                    and (store,msku) not in clearance and ('全部',msku) not in clearance)
                # Include unpublished group members' purchase inputs from the
                # complete calculation table, not just the target link.
                table = render_replenishment_work_table('tmp_pur_plan_replenish_calc',schemas)
                if row['asin_merge_flag'] == 1:
                    where, args = 'country_category=%s and max_asin=%s', (country,row['max_asin'])
                else:
                    where, args = 'country_category=%s and seller_name_new=%s and seller_sku_adj=%s',(country,item['store'],msku)
                q.execute(f'''select max_sku,seller_name_new,seller_sku_adj,
                    sc_quantity_purchase_plan,sc_quantity_purchase_shipping from {table} where {where}''', args)
                pending = q.fetchall()
                purchase_members = [item] + [dict(sku=r['max_sku'],msku=r['seller_sku_adj'],store=r['seller_name_new']) for r in pending]
                m['purchase_pending'] = (any(has_purchase(member,prepared['orders'],prepared['plans'],c['start']) for member in purchase_members)
                    or any((number(r.get(k)) or ZERO)>0 for r in pending
                           for k in ('sc_quantity_purchase_plan','sc_quantity_purchase_shipping')))
                q.execute(f'''select basis_date,normal_order_date,normal_on_entry from `{schema}`.dashboard_replenishment_advance_anchor
                    where campaign_id=%s and country_category=%s and store=%s and msku=%s for update''',key)
                saved = q.fetchone()
                if saved:
                    anchor = dict(normal_date=saved['normal_order_date'],normal_on_entry=bool(saved['normal_on_entry']))
                elif m['eligible']:
                    anchor = make_anchor(day,m)
                    if anchor:
                        q.execute(f'''insert into `{schema}`.dashboard_replenishment_advance_anchor
                            (campaign_id,country_category,store,msku,basis_date,normal_order_date,normal_on_entry,basis_json)
                            values(%s,%s,%s,%s,%s,%s,%s,%s)''',
                            (*key,day,anchor['normal_date'],anchor['normal_on_entry'],encode(dict(item=item,metrics=m))))
                result = calculate(day,m,anchor,c['normal_order_cutoff'])
                if saved and saved['basis_date'] > day:
                    result = dict(status='anchor_from_future',qty=ZERO)
                if result['status'] == 'advance':
                    reset = ("regular_rule_version=null, regular_route=null, regular_reason=null, "
                             "regular_detail=null," if clear_regular else "")
                    q.execute(f'''update `{schema}`.dashboard_pur_plan_replenish_data set
                        replenish_qty=%s,replenish_box_qty=%s,replenish_cost=%s,replenish_need_qty=%s,
                        support_replenish_level='提前补货',support_replenish_level_sort=9,
                        {reset}
                        replenish_block_reason=%s,asin_merge_reason=case when asin_merge_flag=1 then %s else asin_merge_reason end
                        where cur_date=%s and country_category=%s and seller_name_new=%s and seller_sku_adj=%s''',
                        (result['qty'],result['boxes'],result['cost'],result['need'],REASON,REASON,day,country,item['store'],msku))
                    changed += q.rowcount
            q.execute(f'''insert into `{schema}`.dashboard_replenishment_advance_audit
                (campaign_id,snapshot_date,country_category,store,msku,status,detail_json)
                values(%s,%s,%s,%s,%s,%s,%s) on duplicate key update status=values(status),detail_json=values(detail_json)''',
                (c['id'],day,country,store,msku,result['status'],encode(dict(item=item,anchor=anchor,metrics=m,result=result))))
    return changed
