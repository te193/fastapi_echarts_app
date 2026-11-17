from datetime import date, timedelta
from decimal import Decimal

import pytest

from etl import replenishment_advance as advance


DAY = date(2026, 12, 1)


def inputs(**changes):
    # At 10/day and 110 support days, normal procurement starts in ten days.
    row = dict(daily=Decimal(10), stock=Decimal(1100), lead=Decimal(10),
               months=Decimal(4), factor=Decimal(1), box=Decimal(50),
               unit_cost=Decimal(2), normal_qty=Decimal(0),
               purchase_pending=False, eligible=True)
    row.update(changes)
    return row


def test_campaign_has_exactly_eight_confirmed_identities_and_date_boundaries():
    c = advance.load_campaign()
    assert len(c['items']) == 8
    assert not any(i['sku'] == 'GQ0830b' for i in c['items'])
    assert not any(i['sku'] == 'GQ0422b' and i['store'] == 'QINGLEE' for i in c['items'])
    assert not any(i['sku'] == 'GQ0396f' for i in c['items'])
    assert not advance.active(c, date(2026, 11, 30))
    assert advance.active(c, DAY)
    assert advance.active(c, date(2026, 12, 5))
    assert not advance.active(c, date(2026, 12, 6))
    assert not advance.active(c, date(2027, 12, 1))


def test_next_normal_batch_is_projected_without_changing_actual_lead_or_stock():
    row = inputs()
    anchor = advance.make_anchor(DAY, row)
    assert anchor['normal_date'] == date(2026, 12, 11)
    result = advance.calculate(DAY, row, anchor, date(2027, 2, 19))
    assert result['qty'] == 300 and result['boxes'] == 6 and result['cost'] == 600
    assert row['stock'] == 1100 and row['lead'] == 10


def test_anchor_does_not_roll_forward_after_purchase_arrives_or_daily_rerun():
    anchor = advance.make_anchor(DAY, inputs())
    assert advance.calculate(DAY, inputs(), anchor, date(2027, 2, 19))['qty'] == 300
    # One day of sales followed by receipt of the first advance batch.
    delivered = inputs(stock=Decimal(1390))
    result = advance.calculate(DAY + timedelta(days=1), delivered, anchor, date(2027, 2, 19))
    assert result['qty'] == 0
    assert anchor['normal_date'] == date(2026, 12, 11)


def test_latest_sales_and_partial_receipt_reduce_remaining_need():
    anchor = advance.make_anchor(DAY, inputs())
    assert advance.calculate(DAY, inputs(stock=Decimal(1250)), anchor, date(2027, 2, 19))['qty'] == 150
    assert advance.calculate(DAY, inputs(daily=Decimal(9)), anchor, date(2027, 2, 19))['qty'] == 150


@pytest.mark.parametrize('changes,status', [
    ({'normal_qty': Decimal(50)}, 'normal'),
    ({'purchase_pending': True}, 'purchase_pending'),
    ({'eligible': False}, 'ineligible'),
    ({'daily': Decimal(0)}, 'invalid_metrics'),
    ({'stock': None}, 'invalid_metrics'),
])
def test_existing_procurement_and_exclusions_win(changes, status):
    anchor = advance.make_anchor(DAY, inputs())
    result = advance.calculate(DAY, inputs(**changes), anchor, date(2027, 2, 19))
    assert result['qty'] == 0 and result['status'] == status


def test_normal_batch_on_first_active_day_is_never_advanced_again():
    anchor = advance.make_anchor(DAY, inputs(normal_qty=Decimal(50)))
    assert advance.calculate(DAY + timedelta(days=1), inputs(), anchor, date(2027, 2, 19))['status'] == 'normal'


def test_recovery_boundary_is_observation_only_and_missing_anchor_is_not_invented():
    anchor = {'normal_date': date(2027, 2, 20), 'normal_on_entry': False}
    assert advance.calculate(DAY, inputs(), anchor, date(2027, 2, 19))['status'] == 'outside_horizon'
    assert advance.make_anchor(DAY, inputs(daily=Decimal(0))) is None


@pytest.mark.parametrize('box,factor,quantity,boxes', [(50,1,300,6),(52,1,312,6),(0,1,300,0),(50,'1.1',350,7)])
def test_box_rounding_and_adjustment_match_normal_procurement(box, factor, quantity, boxes):
    row = inputs(box=Decimal(box), factor=Decimal(str(factor)))
    result = advance.calculate(DAY, row, advance.make_anchor(DAY,row), date(2027,2,19))
    assert (result['qty'], result['boxes']) == (quantity, boxes)


def test_group_uses_full_group_inputs_and_requires_current_target_and_identity():
    item = dict(sku='SKU',store='QICE',msku='M',asin='A',country='欧洲站')
    row = dict(max_sku='SKU',seller_name_new='QICE',seller_sku_adj='M',max_asin='A',
               country_category='欧洲站',asin_merge_flag=1,asin_merge_target='QICE/M',
               daily_avg_sales=999,support_inventory_qty=0,group_daily_avg_sales=10,
               effective_purchase_lead_days=10,max_cg_box_pcs=50,max_cg_price=2,
               max_cg_transport_costs=0,replenish_qty=0,sales_change_rate_adj=0)
    group = dict(group_daily_avg_sales=10,group_support_inventory_qty=1100,group_replenish_comp_months=4)
    result = advance.metrics_for(item,row,group)
    assert result['daily'] == 10 and result['stock'] == 1100 and result['eligible']
    assert not advance.metrics_for(item,{**row,'asin_merge_target':'OTHER/X'},group)['eligible']
    assert not advance.metrics_for(item,{**row,'max_asin':'CHANGED'},group)['eligible']
    assert not advance.metrics_for(item,row,None)['eligible']


def test_inactive_campaign_does_not_touch_database_or_source():
    def forbidden(*a, **kw):
        raise AssertionError('inactive activity must not load anything')
    assert advance.apply_campaign(None, None, date(2026,11,17), source_factory=forbidden) == 0


def test_document_gate_ignores_voids_but_handles_partial_unknown_and_recent_receipts():
    item = dict(sku='S',msku='M',store='QICE')
    def order(**kw):
        return dict(sku='S',msku='M',status='待到货',order_create_time='2026-11-20',**kw)
    assert advance.has_purchase(item,[order()],[],DAY)
    assert not advance.has_purchase(item,[{**order(),'status':'作废'}],[],DAY)
    assert not advance.has_purchase(item,[{**order(),'status':'完成'}],[],DAY)
    assert advance.has_purchase(item,[{**order(),'status':'未完成'}],[],DAY)
    assert advance.has_purchase(item,[{**order(),'status':'完成','order_create_time':'2026-12-01'}],[],DAY)
    assert advance.has_purchase(item,[{**order(),'msku':''}],[],DAY)
    assert not advance.has_purchase(item,[{**order(),'msku':'OTHER'}],[],DAY)
    assert advance.has_purchase(item,[],[dict(sku='S',msku='M',status_text='待审核',plan_create_time='2026-11-20')],DAY)


def test_display_keeps_advance_separate_from_actual_sellable_days_and_moq_wins():
    from test_replenishment_layer_trial import evaluate
    r = dict(replenish_block_reason=advance.REASON,replenish_qty=300,
             executable_replenish_qty=300,calculated_replenish_qty=300,
             afn_fulfillable_quantity=1500,daily_avg_sales=10)
    assert evaluate(**r) == '提前补货'
    assert evaluate(**r,asin_merge_flag=1,group_fulfillable_quantity=1500,group_daily_avg_sales=10) == '提前补货'
    assert evaluate(**r,moq_status='below_minimum') == '低于最小起订量'


def test_advance_is_in_calculation_pool_and_both_tracking_paths():
    import sqlite3
    from app.services.replenishment_data import ReplenishmentDataService, REPLENISHMENT_ACTIVE_LEVELS
    from etl import replenishment_tracking_summary_update, replenishment_tracking_update
    assert '提前补货' in REPLENISHMENT_ACTIVE_LEVELS
    expr=ReplenishmentDataService()._calc_pool_condition('r.')
    with sqlite3.connect(':memory:') as conn:
        assert conn.execute('select '+expr+" from (select 9 support_replenish_level_sort,'met' moq_status,1 asin_merge_flag,100 replenish_qty) r").fetchone()[0]==1
        assert conn.execute('select '+expr+" from (select 9 support_replenish_level_sort,'below_minimum' moq_status,1 asin_merge_flag,100 replenish_qty) r").fetchone()[0]==0
    for module in (replenishment_tracking_summary_update,replenishment_tracking_update):
        sql='\n'.join(v for k,v in vars(module).items() if k.endswith('_SQL') and isinstance(v,str))
        assert 'support_replenish_level_sort in (1, 2, 3, 9)' in sql
        assert 'support_replenish_level_sort in (1, 2, 3)' not in sql


def test_old_tracking_api_accepts_advance_rows_in_its_real_filter():
    import re
    import sqlite3
    from app.services.replenishment_tracking_data import ReplenishmentTrackingService
    service=ReplenishmentTrackingService()
    where,params=service._build_where(DAY,30,'提前补货','all','all','','all')
    where=re.sub(r'%\((\w+)\)s',r':\1',where)
    with sqlite3.connect(':memory:') as c:
        c.execute('create table s(snapshot_date text,tracking_window_days int,replenishment_level_sort int,replenishment_level text)')
        c.execute('insert into s values(?,?,?,?)',(str(DAY),30,9,'提前补货'))
        assert c.execute('select count(*) from s where '+where,{**params,'snapshot_date':str(DAY)}).fetchone()[0]==1
