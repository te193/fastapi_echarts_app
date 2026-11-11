import re
import sqlite3
import pytest
from app.services.replenishment_data import ReplenishmentDataService
from app.services.replenishment_layer_trial import ReplenishmentLayerTrialService

TIGHT='可售紧张，暂不新增补货'

def evaluate(**changes):
    fields=dict(afn_fulfillable_quantity=2,daily_avg_sales=1,asin_merge_flag=0,
        moq_status='met',executable_replenish_qty=0,calculated_replenish_qty=0,
        replenish_qty=0,support_replenish_level_sort=4,support_replenish_level='库存充足',
        history_recovery_flag=0,replenish_block_reason='',max_cg_box_pcs=50)
    fields.update(changes)
    s=ReplenishmentLayerTrialService()
    sql='select '+s._display_level_expr('r')+' from (select '+', '.join(':'+k+' as '+k for k in fields)+') r'
    sql=re.sub(r'%\((\w+)\)s',r':\1',sql)
    with sqlite3.connect(':memory:') as c:
        return c.execute(sql,{**s._with_display_level_params({}),**fields}).fetchone()[0]

@pytest.mark.parametrize('qty,daily,expected',[(0,1,TIGHT),(35,1,TIGHT),(35.0001,1,'库存充足'),
    (100,1,'库存充足'),(2,.681818,TIGHT),(2,0,'库存充足'),(2,None,'库存充足'),(None,1,'库存充足')])
def test_only_original_sufficient_zero_demand_and_tight_stock_is_split(qty,daily,expected):
    assert evaluate(afn_fulfillable_quantity=qty,daily_avg_sales=daily)==expected

@pytest.mark.parametrize('sort,label',[(1,'紧急补货'),(2,'建议补货'),(3,'计划补货'),(5,'日销为0')])
def test_original_levels_remain_unchanged(sort,label):
    assert evaluate(support_replenish_level_sort=sort,support_replenish_level=label)==label

def test_special_and_unknown_group_data_do_not_get_reclassified():
    assert evaluate(moq_status='below_minimum')=='低于最小起订量'
    assert evaluate(history_recovery_flag=1,moq_status=None)=='历史兜底'
    assert evaluate(asin_merge_flag=1)=='库存充足'
    assert evaluate(executable_replenish_qty=10)=='库存充足'
    assert evaluate(calculated_replenish_qty=10)=='库存充足'
    assert evaluate(replenish_block_reason='被跟卖点不补货')=='库存充足'

def test_every_procurement_expression_is_inherited_unchanged():
    original=ReplenishmentDataService(); trial=ReplenishmentLayerTrialService()
    for name in ('_display_replenish_qty_expr','_calculated_replenish_qty_expr',
        '_display_replenish_box_qty_expr','_display_replenish_cost_expr',
        '_history_recovery_display_condition','_calc_pool_condition'):
        assert getattr(trial,name)('r')==getattr(original,name)('r')

def test_new_category_has_same_passive_flow_semantics_as_sufficient():
    from app.services.replenishment_data import FLOW_EXIT, FLOW_NEW
    s=ReplenishmentLayerTrialService()
    assert s._classify_flow_type({'prev_level':'紧急补货','cur_level':TIGHT})==FLOW_EXIT
    assert s._classify_flow_type({'prev_level':TIGHT,'cur_level':'紧急补货'})==FLOW_NEW
