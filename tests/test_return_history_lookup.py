import importlib
import pytest

from etl import dashboard_daily_update as daily

EXPECTED=('country_category','seller_name_new','seller_sku_adj','snapshot_date','afn_fulfillable_quantity')


class Cursor:
    def __init__(self, columns=()):
        self.rows=[{'column_name':c,'non_unique':1,'direction':'A'} for c in columns];self.calls=[]
    def execute(self,sql,args=None):self.calls.append((sql,args))
    def fetchall(self):return self.rows


def api():return importlib.import_module('etl.return_history_lookup')


def test_inventory_table_declares_nonunique_covering_history_index():
    assert 'key idx_return_strategy_history (country_category, seller_name_new, seller_sku_adj, snapshot_date, afn_fulfillable_quantity)' in daily.CREATE_INVENTORY_SQL


def test_missing_index_is_added_to_requested_schema_and_existing_is_kept():
    missing=Cursor()
    api().ensure_index(missing,'owned_history')
    ddl=missing.calls[-1][0]
    assert '`owned_history`.`dashboard_inventory_daily_snapshot`' in ddl
    assert 'add key' in ddl and 'unique' not in ddl
    assert tuple(c.strip(' `') for c in ddl.rsplit('(',1)[1].rstrip(')').split(','))==EXPECTED
    existing=Cursor(EXPECTED);api().ensure_index(existing,'owned_history')
    assert len(existing.calls)==1


def test_reader_uses_covering_index_only_when_exact_columns_are_present():
    assert api().read_index(Cursor(EXPECTED))=='idx_return_strategy_history'
    assert api().read_index(Cursor())=='idx_sku'
    assert api().read_index(Cursor(('seller_sku_adj',)))=='idx_sku'


def test_descending_or_prefix_index_is_not_silently_treated_as_the_required_index():
    for field,value in [('direction','D'),('sub_part',16)]:
        cursor=Cursor(EXPECTED);cursor.rows[0][field]=value
        assert api().read_index(cursor)=='idx_sku'
        with pytest.raises(RuntimeError,match='definition changed'):
            api().ensure_index(cursor,'owned_history')
