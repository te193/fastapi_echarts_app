"""Zero days require the complete dated group's stock and positive-demand evidence."""
import re
import sqlite3
from contextlib import contextmanager

import pytest

from app.services import replenishment_level_preview as preview
from app.services.replenishment_layer_trial import ReplenishmentLayerTrialService


@contextmanager
def snapshot_cursor():
    with sqlite3.connect(':memory:') as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript('''
            create table dashboard_pur_plan_replenish_data (
                cur_date text, country_category text, seller_name_new text,
                seller_sku_adj text, max_asin text, asin_merge_flag integer,
                afn_fulfillable_quantity real, inventory_support_days real);
            create table dashboard_inventory_daily_snapshot (
                snapshot_date text, country_category text, seller_name_new text,
                seller_sku_adj text, afn_fulfillable_quantity real);
            insert into dashboard_pur_plan_replenish_data values
                ('2026-11-16','欧洲站','A','M1','ASIN',1,0,95.87),
                ('2026-11-16','欧洲站','B','M2','ASIN',1,0,95.87),
                ('2026-11-15','欧洲站','B','M2','ASIN',1,100,95.87),
                ('2026-11-16','英国站','B','M2','ASIN',0,100,10);
            insert into dashboard_inventory_daily_snapshot values
                ('2026-11-16','欧洲站','A','M1',0),
                ('2026-11-16','欧洲站','B','M2',0),
                ('2026-11-15','欧洲站','B','M2',100),
                ('2026-11-16','英国站','B','M2',100);
        ''')

        class Cursor:
            def execute(self, sql, params):
                self.result = conn.execute(re.sub(r'%\((\w+)\)s', r':\1', sql), params)

            def fetchall(self):
                return [dict(row) for row in self.result.fetchall()]

        yield conn, Cursor()


def page_row(**changes):
    row = dict(cur_date='2026-11-16', country_category='欧洲站',
               seller_name_new='A', seller_sku_adj='M1', max_asin='ASIN',
               asin_merge_flag=1, afn_fulfillable_quantity=0, daily_avg_sales=6.34)
    row.update(changes)
    return row


def calculate(cursor):
    rows = [page_row()]
    evidence = preview.load_zero_stock_group_evidence(cursor, rows)
    return preview.build_preview_rows(rows, evidence)[0]


def test_verified_zero_stock_and_positive_demand_are_sufficient_for_zero_days():
    evidence = {('欧洲站', 'ASIN'): dict(snapshot_date='2026-11-16', complete=True,
                fulfillable_qty=0, daily_sales_positive=True, source='dated_zero_stock_group')}
    item = preview.build_preview_rows([page_row()], evidence)[0]
    assert item['preview_support_days'] == 0
    assert item['preview_daily_sales'] is None


def test_complete_zero_stock_group_displays_zero_without_inventing_group_daily_sales():
    with snapshot_cursor() as (_, cursor):
        item = calculate(cursor)
    assert item['preview_support_days'] == 0
    assert item['preview_fulfillable_qty'] == 0
    assert item['preview_daily_sales'] is None
    assert item['new_level'] == '紧急补货'
    assert item['calculation_reason'] == ''


@pytest.mark.parametrize('change', [
    # A hidden store's stock must be included even when only A is on the page.
    "update dashboard_inventory_daily_snapshot set afn_fulfillable_quantity=10 where snapshot_date='2026-11-16' and seller_name_new='B'",
    "delete from dashboard_inventory_daily_snapshot where seller_name_new='B'",
    "update dashboard_inventory_daily_snapshot set afn_fulfillable_quantity=null where seller_name_new='B'",
    "update dashboard_inventory_daily_snapshot set afn_fulfillable_quantity=-1 where seller_name_new='B'",
    "update dashboard_pur_plan_replenish_data set afn_fulfillable_quantity=10 where seller_name_new='B'",
    "update dashboard_pur_plan_replenish_data set inventory_support_days=null",
    "update dashboard_pur_plan_replenish_data set inventory_support_days=-1",
    "update dashboard_pur_plan_replenish_data set asin_merge_flag=0 where seller_name_new='B'",
    "delete from dashboard_pur_plan_replenish_data where seller_name_new='B'",
])
def test_missing_or_conflicting_group_evidence_stays_unknown(change):
    with snapshot_cursor() as (conn, cursor):
        conn.execute(change)
        item = calculate(cursor)
    assert item['preview_support_days'] is None
    assert item['calculation_reason'] == preview.GROUP_UNAVAILABLE


def test_zero_total_support_days_still_proves_positive_group_demand():
    with snapshot_cursor() as (conn, cursor):
        conn.execute('update dashboard_pur_plan_replenish_data set inventory_support_days=0')
        assert calculate(cursor)['preview_support_days'] == 0


def test_zero_demand_and_missing_inventory_are_not_misreported_as_zero_days():
    for row in [page_row(asin_merge_flag=0, daily_avg_sales=0),
                page_row(asin_merge_flag=0, afn_fulfillable_quantity=None)]:
        assert preview.build_preview_rows([row])[0]['preview_support_days'] is None


def test_zero_stock_evidence_cannot_be_reused_on_another_date():
    with snapshot_cursor() as (_, cursor):
        evidence = preview.load_zero_stock_group_evidence(cursor, [page_row()])
    item = preview.build_preview_rows([page_row(cur_date='2026-11-15')], evidence)[0]
    assert item['preview_support_days'] is None


def layer_fixture(conn):
    conn.create_function('concat', -1, lambda *args: ''.join(str(x) for x in args))
    defaults = {'daily_avg_sales': 6.34, 'moq_status': 'met',
                'executable_replenish_qty': 0, 'calculated_replenish_qty': 0,
                'replenish_qty': 0, 'support_replenish_level_sort': 3,
                'support_replenish_level': '计划补货', 'history_recovery_flag': 0,
                'replenish_block_reason': '', 'max_cg_box_pcs': 50,
                'group_fulfillable_quantity': None, 'group_daily_avg_sales': None}
    for field, value in defaults.items():
        conn.execute(f'alter table dashboard_pur_plan_replenish_data add column {field}')
        conn.execute(f'update dashboard_pur_plan_replenish_data set {field}=?', (value,))
    conn.execute("update dashboard_pur_plan_replenish_data set daily_avg_sales=0, "
                 "support_replenish_level='日销为0',support_replenish_level_sort=5 where country_category='英国站'")


def layer_rows(conn, level=None, store=None):
    service = ReplenishmentLayerTrialService()
    params = service._with_display_level_params({'snapshot_date': '2026-11-16'})
    expression = service._display_level_expr('r')
    order = service._display_level_sort_expr('r')
    where = ['r.cur_date=:snapshot_date']
    if level:
        where.append(f'({expression})=:level')
        params['level'] = level
    if store:
        where.append('r.seller_name_new=:store')
        params['store'] = store
    sql = f'''select r.seller_sku_adj, {expression} level, {order} level_sort,
              r.replenish_qty from dashboard_pur_plan_replenish_data r
              where {' and '.join(where)} order by level_sort'''
    return conn.execute(re.sub(r'%\((\w+)\)s', r':\1', sql), params).fetchall()


def test_zero_group_preview_does_not_override_saved_level_filter_or_sort():
    with snapshot_cursor() as (conn, cursor):
        layer_fixture(conn)
        assert calculate(cursor)['preview_support_days'] == 0
        planned = layer_rows(conn, level='计划补货')
        assert len(planned) == 2
        assert all(r['level_sort'] == 3 and r['replenish_qty'] == 0 for r in planned)
        assert not layer_rows(conn, level='紧急补货')
        assert len(layer_rows(conn, level='计划补货', store='A')) == 1
        assert len(layer_rows(conn, level='日销为0')) == 1
        assert layer_rows(conn)[0]['level'] == '计划补货'


@pytest.mark.parametrize('change', [
    "update dashboard_inventory_daily_snapshot set afn_fulfillable_quantity=10 where seller_name_new='B'",
    "delete from dashboard_inventory_daily_snapshot where seller_name_new='B'",
    "update dashboard_pur_plan_replenish_data set inventory_support_days=null",
    "update dashboard_pur_plan_replenish_data set moq_status='below_minimum'",
])
def test_group_layer_does_not_override_unknown_stock_or_special_levels(change):
    with snapshot_cursor() as (conn, _):
        layer_fixture(conn)
        conn.execute(change)
        assert not layer_rows(conn, level='紧急补货')
