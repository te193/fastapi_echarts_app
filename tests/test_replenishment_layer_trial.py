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
        history_recovery_flag=0,replenish_block_reason='',max_cg_box_pcs=50,
        cur_date='2026-11-16',country_category='EU',max_asin='ASIN',
        group_fulfillable_quantity=None,group_daily_avg_sales=None)
    fields.update(changes)
    s=ReplenishmentLayerTrialService()
    sql='select '+s._display_level_expr('r')+' from (select '+', '.join(':'+k+' as '+k for k in fields)+') r'
    sql=re.sub(r'%\((\w+)\)s',r':\1',sql)
    with sqlite3.connect(':memory:') as c:
        c.create_function('concat', -1, lambda *args: ''.join(str(x) for x in args))
        c.executescript('''create table dashboard_pur_plan_replenish_data (
            cur_date text, country_category text, max_asin text, seller_name_new text,
            seller_sku_adj text, asin_merge_flag integer, afn_fulfillable_quantity real,
            inventory_support_days real);
            create table dashboard_inventory_daily_snapshot (
            snapshot_date text, country_category text, seller_name_new text,
            seller_sku_adj text, afn_fulfillable_quantity real);''')
        return c.execute(sql,{**s._with_display_level_params({}),**fields}).fetchone()[0]

@pytest.mark.parametrize('qty,daily,expected',[(0,1,TIGHT),(35,1,TIGHT),(35.0001,1,'库存充足'),
    (100,1,'库存充足'),(2,.681818,TIGHT),(2,0,'库存充足'),(2,None,'库存充足'),(None,1,'库存充足')])
def test_only_original_sufficient_zero_demand_and_tight_stock_is_split(qty,daily,expected):
    assert evaluate(afn_fulfillable_quantity=qty,daily_avg_sales=daily)==expected

@pytest.mark.parametrize('sort,label',[(1,'紧急补货'),(2,'建议补货'),(3,'计划补货'),(5,'日销为0')])
def test_original_levels_remain_unchanged(sort,label):
    assert evaluate(support_replenish_level_sort=sort,support_replenish_level=label)==label

@pytest.mark.parametrize('qty,expected',[(2,'紧急补货'),(35,'紧急补货'),(35.001,'建议补货'),(65.001,'计划补货')])
def test_positive_demand_uses_fulfillable_days_not_original_total_tier(qty,expected):
    assert evaluate(afn_fulfillable_quantity=qty,support_replenish_level_sort=3,
        support_replenish_level='计划补货',executable_replenish_qty=50,calculated_replenish_qty=50)==expected

def test_linear_flow_pairing_keeps_new_missing_and_category_transition_rows():
    from datetime import date
    s=ReplenishmentLayerTrialService()
    rows=[dict(cur_date=date(2026,11,10),country_category='EU',seller_name_new='A',seller_sku_adj='M',
               max_sku='S',flow_level='库存充足',flow_sort=4,role_category='瘦狗产品',replenish_qty=0),
          dict(cur_date=date(2026,11,11),country_category='EU',seller_name_new='A',seller_sku_adj='M',
               max_sku='',flow_level=TIGHT,flow_sort=8,role_category='潜力产品',replenish_qty=0),
          dict(cur_date=date(2026,11,10),country_category='EU',seller_name_new='A',seller_sku_adj='gone',flow_level='紧急补货',flow_sort=1),
          dict(cur_date=date(2026,11,11),country_category='EU',seller_name_new='A',seller_sku_adj='new',flow_level='计划补货',flow_sort=3)]
    paired=s._pair_flow_rows(rows,date(2026,11,11),date(2026,11,10),'all')
    assert len(paired)==3
    result={r['seller_sku_adj']:r for r in paired}
    assert result['M']['prev_level']=='库存充足' and result['M']['cur_level']==TIGHT
    assert result['M']['max_sku']==''  # same COALESCE behavior as the original SQL
    assert result['gone']['cur_level'] is None
    assert result['new']['prev_level'] is None
    assert len(s._pair_flow_rows(rows,date(2026,11,11),date(2026,11,10),'瘦狗产品'))==1
    rows[0]['max_sku']='old-code'
    rows[1]['max_sku']='new-code'
    matched=s._pair_flow_rows(rows,date(2026,11,11),date(2026,11,10),'all','new%')
    assert len(matched)==2  # SKU match plus the actually new MSKU
    match=next(r for r in matched if r['seller_sku_adj']=='M')
    assert match['prev_level']=='库存充足'
    assert not s._pair_flow_rows(rows,date(2026,11,11),date(2026,11,10),'all','old-code')
    rows[0]['seller_sku_adj']='m'
    rows[0]['seller_name_new']='a'
    case_insensitive=s._pair_flow_rows(rows,date(2026,11,11),date(2026,11,10),'all','new-code')
    assert len(case_insensitive)==1 and case_insensitive[0]['prev_level']=='库存充足'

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
