import sqlite3

import pytest

from app.services.replenishment_data import ReplenishmentDataService
from app.services.replenishment_layer_trial import ReplenishmentLayerTrialService


@pytest.mark.parametrize('qty,daily,merged,expected', [
    (35,1,0,'紧急补货'), (35.001,1,0,'建议补货'), (65,1,0,'建议补货'),
    (65.001,1,0,'计划补货'), (90,1,0,'计划补货'), (90.001,1,0,'库存充足'),
    (0,1,0,'紧急补货'), (2,.681818,0,'紧急补货'), (10,0,0,'日销为0'),
    (10,None,0,'日销为0'), (None,1,0,'无法计算'), (10,1,1,'无法计算'),
])
def test_sql_layer_uses_fulfillable_not_total_inventory(qty,daily,merged,expected):
    service=ReplenishmentLayerTrialService()
    conn=sqlite3.connect(':memory:')
    value=conn.execute(f'''select {service._display_level_expr('r')} from
        (select ? afn_fulfillable_quantity, ? daily_avg_sales, ? asin_merge_flag,
        10000 available_total, 10000 stock_up_num, 10000 local_quantity,
        60 effective_purchase_lead_days, 'below_minimum' moq_status) r''', (qty,daily,merged)).fetchone()[0]
    assert value == expected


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
