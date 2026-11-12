from copy import deepcopy
from datetime import date
from decimal import Decimal

import pytest

from app.services import replenishment_level_preview as preview


def row(**changes):
    value = dict(cur_date=date(2026, 11, 11), country_category='欧洲站',
                 seller_name_new='shop', seller_sku_adj='M1', max_sku='S1', max_asin='A1',
                 afn_fulfillable_quantity=10, daily_avg_sales=1,
                 support_replenish_level='库存充足', original_level='库存充足',
                 original_replenish_qty=0, replenish_qty=0, inventory_support_days=500,
                 asin_merge_flag=0, effective_purchase_lead_days=20)
    value.update(changes)
    return value


@pytest.mark.parametrize('days,level', [
    ('0', '紧急补货'), ('35', '紧急补货'), ('35.000001', '建议补货'),
    ('65', '建议补货'), ('65.000001', '计划补货'),
    ('90', '计划补货'), ('90.000001', '库存充足'),
])
def test_thresholds_use_unrounded_days_and_ignore_lead_time(days, level):
    item = preview.build_preview_rows([row(afn_fulfillable_quantity=Decimal(days))])[0]
    assert item['new_level'] == level
    assert item['original_replenish_qty'] == 0


@pytest.mark.parametrize('daily', [None, 0, -1])
def test_zero_daily_sales_has_no_support_days(daily):
    item = preview.build_preview_rows([row(daily_avg_sales=daily)])[0]
    assert item['new_level'] == '日销为0'
    assert item['preview_support_days'] is None


def test_missing_inventory_is_unknown_not_zero():
    item = preview.build_preview_rows([row(afn_fulfillable_quantity=None)])[0]
    assert item['new_level'] == '无法计算'
    assert item['calculation_reason']
    assert item['level_changed'] is None
    assert not preview.build_payload([item], dates=[], snapshot_date='')['group_notice']


def test_jkm_historical_case_keeps_procurement_unchanged():
    source = [row(seller_sku_adj='JKM-012a', afn_fulfillable_quantity=2,
                  daily_avg_sales=Decimal('0.681818'), stock_up_num=7205,
                  local_quantity=1556, inventory_support_days=12861.199997)]
    before = deepcopy(source)
    item = preview.build_preview_rows(source)[0]
    assert item['new_level'] == '紧急补货'
    assert item['preview_support_days'] == 2.93
    assert item['urgent_zero_qty'] is True
    assert source == before


def test_special_states_do_not_override_new_level():
    item = preview.build_preview_rows([row(original_level='低于最小起订量',
             moq_status='below_minimum', history_recovery_flag=1)])[0]
    assert item['new_level'] == '紧急补货'
    assert '低于最小起订量' in item['special_states']
    assert '历史兜底标记' in item['special_states']


def test_merged_rows_do_not_sum_inherited_sales_or_invent_group_metrics():
    rows = [row(asin_merge_flag=1, daily_avg_sales=10),
            row(asin_merge_flag=1, seller_sku_adj='M2', daily_avg_sales=10)]
    items = preview.build_preview_rows(rows)
    assert all(i['new_level'] == '无法计算' for i in items)
    assert all(i['calculation_scope'] == '同ASIN产品组' for i in items)
    assert all(i['preview_daily_sales'] is None for i in items)


def test_trusted_dated_group_metrics_are_shared_not_filtered_by_store():
    rows = [row(asin_merge_flag=1), row(asin_merge_flag=1, seller_name_new='shop2')]
    evidence = {('欧洲站', 'A1'): dict(snapshot_date='2026-11-11', complete=True,
                fulfillable_qty=400, daily_sales=10, source='dated_group_snapshot')}
    items = preview.build_preview_rows(rows, evidence)
    assert all(i['new_level'] == '建议补货' for i in items)
    assert all(i['preview_support_days'] == 40 for i in items)
    result = preview.build_payload(items, snapshot_date='2026-11-11', dates=['2026-11-11'], store='shop2')
    assert result['items'][0]['preview_support_days'] == 40
    evidence[('欧洲站', 'A1')]['snapshot_date'] = '2026-11-10'
    assert preview.build_preview_rows(rows, evidence)[0]['new_level'] == '无法计算'


def test_filter_summary_and_pagination_use_complete_results():
    items = preview.build_preview_rows([
        row(seller_sku_adj='X1', afn_fulfillable_quantity=1),
        row(seller_sku_adj='X2', afn_fulfillable_quantity=40),
        row(seller_sku_adj='X3', afn_fulfillable_quantity=50),
        row(seller_sku_adj='X4', afn_fulfillable_quantity=100),
        row(seller_sku_adj='X5', asin_merge_flag=1),
    ])
    result = preview.build_payload(items, snapshot_date='2026-11-11', dates=['2026-11-11'],
                                   new_level='建议补货', page_size=1, page=2)
    assert result['total'] == 2
    assert len(result['items']) == 1
    assert result['summary']['total'] == 5
    assert result['summary']['changed'] == 3
    assert result['summary']['urgent_zero_qty'] == 1
    assert result['summary']['levels']['无法计算'] == 1
    changed = preview.build_payload(items, snapshot_date='2026-11-11', dates=[], changed_only=True)
    assert changed['total'] == 3  # unknown is not a confirmed change
    urgent = preview.build_payload(items, snapshot_date='2026-11-11', dates=[], urgent_zero_only=True)
    assert urgent['total'] == 1


def test_keyword_is_literal_and_matches_msku_or_sku():
    items = preview.build_preview_rows([row(max_sku='MATCH%_')])
    assert preview.build_payload(items, dates=[], snapshot_date='', keyword='match%_')['total'] == 1
    assert preview.build_payload(items, dates=[], snapshot_date='', keyword='absent')['total'] == 0


def test_reader_uses_read_only_transaction_and_rolls_back():
    from unittest.mock import Mock
    from app.services.replenishment_data import ReplenishmentDataService

    queries = []
    class Cursor:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def execute(self, sql, params=None):
            queries.append((sql, params))
        def fetchall(self):
            return [{'cur_date': date(2026, 11, 11)}] if len(queries) == 2 else [row()]
    class Connection:
        rollback = Mock()
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def cursor(self): return Cursor()
    conn = Connection()
    source = ReplenishmentDataService()
    source.connect = lambda: conn
    data = preview.ReplenishmentLevelPreviewService(source).get_payload()
    assert queries[0][0] == 'START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY'
    assert all(sql.lstrip().lower().startswith('select') for sql, _ in queries[1:])
    assert queries[-1][1]['snapshot_date'] == date(2026, 11, 11)
    assert data['items'][0]['original_replenish_qty'] == 0
    conn.rollback.assert_called_once()
    queries.clear()
    with pytest.raises(ValueError, match='没有补货快照'):
        preview.ReplenishmentLevelPreviewService(source).get_payload(snapshot_date='2000-01-01')
    assert conn.rollback.call_count == 2
