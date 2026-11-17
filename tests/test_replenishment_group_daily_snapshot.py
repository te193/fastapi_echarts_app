from decimal import Decimal
import pytest

from test_replenishment_layer_trial import evaluate
from test_replenishment_level_preview import row
from app.services.replenishment_level_preview import build_preview_rows


@pytest.mark.parametrize('qty,daily,days', [
    (264,'8.2609523800000',31.96),
    (195,'8.5095238088000',22.92),
    (0,'63.5619909491916',0),
])
def test_preview_reuses_exact_group_denominator_from_its_dated_result(qty,daily,days):
    r=row(asin_merge_flag=1,afn_fulfillable_quantity=0,daily_avg_sales=999,
          group_fulfillable_quantity=qty,group_daily_avg_sales=Decimal(daily))
    item=build_preview_rows([r])[0]
    assert item['preview_support_days']==days
    assert item['preview_fulfillable_qty']==qty
    assert item['preview_daily_sales']==round(float(daily),6)
    assert item['new_level']=='紧急补货'


@pytest.mark.parametrize('qty,daily,expected', [
    (264,8.26095238,'紧急补货'),(350,10.0,'紧急补货'),
    (351,10.0,'建议补货'),(650,10.0,'建议补货'),
    (651,10.0,'计划补货'),(900,10.0,'计划补货'),(901,10.0,'库存充足'),
])
def test_merged_layer_uses_group_rate_even_on_zero_quantity_follower(qty,daily,expected):
    assert evaluate(asin_merge_flag=1,afn_fulfillable_quantity=0,daily_avg_sales=0,
        group_fulfillable_quantity=qty,group_daily_avg_sales=daily,
        support_replenish_level='计划补货',support_replenish_level_sort=3)==expected


def test_zero_group_demand_does_not_create_fake_days():
    item=build_preview_rows([row(asin_merge_flag=1,group_fulfillable_quantity=100,
                                group_daily_avg_sales=0)])[0]
    assert item['preview_support_days'] is None
    assert item['new_level']=='日销为0'


def test_merged_sufficient_pool_with_tight_fba_has_no_new_purchase_label():
    assert evaluate(asin_merge_flag=1,group_fulfillable_quantity=0,
                    group_daily_avg_sales=3,replenish_block_reason='被跟卖点不补货')=='可售紧张，暂不新增补货'


def test_merged_moq_and_returned_origin_keep_their_rules():
    assert evaluate(asin_merge_flag=1,group_fulfillable_quantity=0,
                    group_daily_avg_sales=3,moq_status='below_minimum')=='低于最小起订量'
    item=build_preview_rows([row(asin_merge_flag=0,afn_fulfillable_quantity=50,daily_avg_sales=1,
                                group_fulfillable_quantity=0,group_daily_avg_sales=99)])[0]
    assert item['preview_support_days']==50
