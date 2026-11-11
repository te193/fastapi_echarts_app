import sqlite3
import re

import pytest

from app.services.replenishment_data import ReplenishmentDataService
from app.services.replenishment_layer_trial import ReplenishmentLayerTrialService


@pytest.mark.parametrize('qty,daily,merged,expected', [
    (35,1,0,'紧急补货'), (35.001,1,0,'建议补货'), (65,1,0,'建议补货'),
    (65.001,1,0,'计划补货'), (90,1,0,'计划补货'), (90.001,1,0,'计划补货'),
    (0,1,0,'紧急补货'), (2,.681818,0,'紧急补货'), (10,0,0,'日销为0'),
    (10,None,0,'日销为0'), (None,1,0,'无法计算'), (10,1,1,'无法计算'),
])
def test_sql_layer_uses_fulfillable_not_total_inventory(qty,daily,merged,expected):
    value=evaluate(afn_fulfillable_quantity=qty,daily_avg_sales=daily,asin_merge_flag=merged)
    assert value == expected


def evaluate(stage=False, **changes):
    fields=dict(afn_fulfillable_quantity=2,daily_avg_sales=1,asin_merge_flag=0,
                stock_up_num=0,local_quantity=0,sc_quantity_local_valid=0,
                moq_status='met',executable_replenish_qty=10,calculated_replenish_qty=10,
                replenish_qty=10,support_replenish_level_sort=1,history_recovery_flag=0,
                replenish_block_reason='',max_cg_box_pcs=50)
    fields.update(changes)
    service=ReplenishmentLayerTrialService()
    expr=service._fulfillment_stage_label_expr('r') if stage else service._display_level_expr('r')
    sql='select '+expr+' from (select '+', '.join(':'+k+' as '+k for k in fields)+') r'
    sql=re.sub(r'%\((\w+)\)s',r':\1',sql)
    with sqlite3.connect(':memory:') as conn:
        return conn.execute(sql,{**service._with_display_level_params({}),**fields}).fetchone()[0]


@pytest.mark.parametrize('changes,expected',[
    ({'stock_up_num':500},'暂不补货'),
    ({'sc_quantity_local_valid':500,'local_quantity':500},'暂不补货'),
    ({'local_quantity':500},'暂不补货'),
    ({'afn_fulfillable_quantity':1000,'stock_up_num':500},'库存充足'),
    ({},'暂不补货'),
    ({'moq_status':'below_minimum','calculated_replenish_qty':20,'stock_up_num':500},'低于最小起订量'),
    ({'calculated_replenish_qty':20,'stock_up_num':500},'暂不补货'),
    ({'replenish_block_reason':'被跟卖点不补货','stock_up_num':500},'暂不补货'),
    ({'asin_merge_flag':1,'stock_up_num':500},'无法计算'),
])
def test_zero_qty_is_never_urgent_and_does_not_imply_supply_is_sufficient(changes,expected):
    assert evaluate(**{**dict(executable_replenish_qty=0,calculated_replenish_qty=0,
                           replenish_qty=0,support_replenish_level_sort=4),**changes})==expected


@pytest.mark.parametrize('changes,state',[
    ({'stock_up_num':500},'已补货待到货'),
    ({'sc_quantity_local_valid':500},'待发货'),
    ({'local_quantity':500},'采购待处理'),
])
def test_supply_progress_is_detail_only(changes,state):
    values=dict(executable_replenish_qty=0,calculated_replenish_qty=0,
                replenish_qty=0,support_replenish_level_sort=4,**changes)
    assert evaluate(**values)=='暂不补货'
    assert evaluate(stage=True,**values)==state


def test_every_procurement_expression_is_inherited_unchanged():
    original=ReplenishmentDataService()
    trial=ReplenishmentLayerTrialService()
    for name in ('_display_replenish_qty_expr','_calculated_replenish_qty_expr',
                 '_display_replenish_box_qty_expr','_display_replenish_cost_expr',
                 '_history_recovery_display_condition','_calc_pool_condition'):
        assert getattr(trial,name)('r' if name != '_calc_pool_condition' else 'r.') == getattr(original,name)('r' if name != '_calc_pool_condition' else 'r.')


def test_original_template_and_script_are_used_and_old_preview_redirects():
    from fastapi.testclient import TestClient
    from app.main import app
    client=TestClient(app)
    html=client.get('/replenishment').text
    assert "js/replenishment.js" in html
    assert 'dailyViewBtn' in html and 'summaryViewBtn' in html
    assert '仅调整补货层级' in html
    assert 'replenishment_level_preview.css' not in html
    response=client.get('/replenishment-level-preview?snapshot_date=2026-10-28&keyword=JKM-012a',follow_redirects=False)
    assert response.status_code == 307
    assert response.headers['location'].startswith('/replenishment?')
