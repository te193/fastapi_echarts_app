import sqlite3
import pytest
from etl.replenishment_roles import replenishment_source_sql, role_case


@pytest.mark.parametrize('merged,sales,daily,period,want', [
    (1, 0, 0, 30, '问题产品'),
    (0, 0, 0, 30, None),
    (1, None, 0, 30, None),
    (1, 10, 0, 30, None),
    (1, 0, 2, 30, None),
    (1, 0, 0, 7, None),
])
def test_missing_merged_zero_sales_role(merged, sales, daily, period, want):
    with sqlite3.connect(':memory:') as c:
        c.create_collation('utf8mb4_unicode_ci', lambda a,b: (a>b)-(a<b))
        c.execute('create table dashboard_pur_plan_replenish_data (cur_date text,country_category text,seller_name_new text,seller_sku_adj text,asin_merge_flag int,final_sales_30d real,daily_avg_sales real)')
        c.execute('create table dashboard_replenishment_country_metrics (snapshot_date text,country_category text,seller_name_new text,seller_sku_adj text,period_days int,sales_qty real,sales_amount real,order_gross_profit real)')
        c.execute("insert into dashboard_pur_plan_replenish_data values ('2026-11-13','欧洲站','shop','link',?,?,?)", (merged,sales,daily))
        expression=role_case(f'role_daily_sales_{period}d',f'role_margin_rate_{period}d')
        result=c.execute(f'select {expression} from {replenishment_source_sql(period)} r').fetchone()[0]
        assert result==want


def test_flow_uses_same_missing_merged_role_without_overriding_present_unknown():
    from datetime import date
    from unittest.mock import MagicMock
    from app.services.replenishment_layer_trial import ReplenishmentLayerTrialService
    service=ReplenishmentLayerTrialService()
    rows=[dict(cur_date=date(2026,11,13),country_category='欧洲站',seller_name_new='shop',
               seller_sku_adj=name,asin_merge_flag=1,final_sales_30d=0,daily_avg_sales=0)
          for name in ['missing','present-unknown']]
    conn=MagicMock()
    conn.cursor.return_value.__enter__.return_value.fetchall.side_effect=[rows,[dict(
        snapshot_date=date(2026,11,13),country_category='欧洲站',seller_name_new='shop',
        seller_sku_adj='present-unknown',role_category=None)]]
    service._pair_flow_rows=lambda rows,*args: rows
    result=service._level_flow_rows(conn,date(2026,11,13),date(2026,11,12),'all','all','all','',
                                   role_case('role_daily_sales_30d','role_margin_rate_30d'),'all','all')
    assert result[0]['role_category']=='问题产品'
    assert result[1]['role_category'] is None
