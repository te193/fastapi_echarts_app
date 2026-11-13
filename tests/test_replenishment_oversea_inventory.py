import json
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from etl import replenishment_oversea_inventory as overseas
from etl import replenishment_update as update

DAY = date(2026, 11, 13)
SELLERS = [dict(sid=1, name="Shop-DE", country="德国"), dict(sid=2, name="Shop-FR", country="法国"), dict(sid=3, name="Other-DE", country="德国")]


def raw(sid=1, mskus=("SKU",), available=0, transit=1416, ident=1):
    return dict(id=ident, create_time=datetime(2026, 11, 13, 6),
        basic_info=json.dumps(dict(sid=sid, msku_fnsku_list=[dict(msku=m,fnsku="F") for m in mskus])),
        scm_quantity_info=json.dumps(dict(sc_quantity_oversea_valid=available,sc_quantity_oversea_shipping=transit)))


def test_shared_countries_and_repeated_msku_do_not_multiply_inventory():
    rows=overseas.aggregate_oversea_rows([raw(mskus=("SKU","SKU")),raw(sid=2,ident=2),raw(sid=3,ident=3)],SELLERS,DAY)
    assert len(rows)==2
    assert [r['oversea_shipping_quantity'] for r in rows]==[Decimal(1416),Decimal(1416)]
    assert {r['seller_name_new'] for r in rows}=={'Shop','Other'}


def test_arrival_moves_transit_to_available_without_changing_pool():
    before=overseas.aggregate_oversea_rows([raw()],SELLERS,DAY)[0]
    after=overseas.aggregate_oversea_rows([raw(available=1416,transit=0)],SELLERS,DAY)[0]
    assert before['oversea_valid_quantity']+before['oversea_shipping_quantity']==after['oversea_valid_quantity']+after['oversea_shipping_quantity']==1416


@pytest.mark.parametrize('record',[raw(sid=999),raw(mskus=("A","B")),raw(transit=-1),dict(raw(),create_time=datetime(2026,11,12))])
def test_unreliable_identity_quantity_or_date_cannot_be_published(record):
    with pytest.raises(ValueError):overseas.aggregate_oversea_rows([record],SELLERS,DAY)


def test_zero_same_day_source_is_valid_and_source_failure_never_deletes_target():
    assert overseas.aggregate_oversea_rows([raw(available=0,transit=0)],SELLERS,DAY)[0]['oversea_shipping_quantity']==0
    target=MagicMock();source=MagicMock()
    source.cursor.return_value.__enter__.return_value.execute.side_effect=RuntimeError('unavailable')
    with pytest.raises(RuntimeError,match='unavailable'):
        overseas.sync_oversea_inventory(target,source,update.SchemaConfig('etl_datasync_test','etl_datasync','dwd_datasync','temporary_dwd'),{'snapshot_date':DAY,'next_snapshot_date':date(2026,11,14)})
    target.cursor.assert_not_called()


def test_partial_result_generation_always_refreshes_oversea_before_result():
    steps=update.parse_steps('replenishment_result')
    assert steps.index('clearance_list_sync')<steps.index('oversea_inventory_sync')<steps.index('replenishment_result')
    assert steps.count('oversea_inventory_sync')==1


def test_actual_inventory_projection_and_history_demand_include_oversea_fields():
    sql=update.REPLENISHMENT_RESULT_SQL
    assert 'coalesce(ov.oversea_valid_quantity, 0) + coalesce(ov.oversea_shipping_quantity, 0) as support_inventory_qty' in sql
    assert '- oversea_valid_quantity - oversea_shipping_quantity as history_recovery_need_qty' in sql
    assert '- oversea_valid_quantity - oversea_shipping_quantity as pre_normal_replenish_need_qty' in sql
    assert 'sum(coalesce(support_inventory_qty, 0)) as group_support_inventory_qty' in sql
    assert 'afn_fulfillable_quantity' in sql


def test_inventory_projection_counts_each_segment_once():
    import sqlite3
    expr=next(line.strip() for line in update.REPLENISHMENT_RESULT_SQL.splitlines() if ' as support_inventory_qty' in line and 'ov.' in line)
    with sqlite3.connect(':memory:') as c:
        c.execute('create table f(available_total real,stock_up_num real)')
        c.execute('create table r(local_quantity real)')
        c.execute('create table ov(oversea_valid_quantity real,oversea_shipping_quantity real)')
        c.execute('insert into f values(304,2221)');c.execute('insert into r values(0)');c.execute('insert into ov values(0,1416)')
        assert c.execute('select '+expr+' from f,r,ov').fetchone()[0]==3941
        c.execute('update ov set oversea_valid_quantity=1416,oversea_shipping_quantity=0')
        assert c.execute('select '+expr+' from f,r,ov').fetchone()[0]==3941


def test_shared_region_does_not_sum_mixed_transit_and_received_views():
    rows=overseas.aggregate_oversea_rows([raw(available=1416,transit=0),raw(sid=2,available=0,transit=1416,ident=2)],SELLERS,DAY)
    assert len(rows)==1
    assert rows[0]['oversea_valid_quantity']+rows[0]['oversea_shipping_quantity']==1416


def test_later_zero_snapshot_supersedes_earlier_positive_same_sid():
    later=raw(available=0,transit=0,ident=2)
    later['create_time']=datetime(2026,11,13,7)
    rows=overseas.aggregate_oversea_rows([raw(),later],SELLERS,DAY)
    assert rows[0]['oversea_shipping_quantity']==0


def test_long_aliases_use_existing_adjusted_key_without_multiplying_shared_pool():
    rows=overseas.aggregate_oversea_rows([raw(mskus=("amzn.gr.SKU-abcdefghijklmnop",),ident=1),raw(ident=2)],SELLERS,DAY)
    assert len(rows)==1
    assert rows[0]['seller_sku_adj']=='SKU'
    assert rows[0]['oversea_shipping_quantity']==1416


@pytest.mark.parametrize('log,stats',[
    (None,dict(rows_n=1,newer_n=0)),
    (dict(id=99,task_status='running',count=44869),dict(rows_n=44869,newer_n=0)),
    (dict(id=99,task_status='success',count=44869),dict(rows_n=1,newer_n=0)),
    (dict(id=99,task_status='success',count=44869),dict(rows_n=44869,newer_n=1)),
])
def test_unfinished_partial_or_replaced_upstream_batch_is_rejected(log,stats):
    with pytest.raises(RuntimeError):overseas.validate_source_batch(log,stats)


def test_source_batch_count_matches_authoritative_success_log():
    overseas.validate_source_batch(dict(id=99,task_status='success',count=44869),dict(rows_n=44869,newer_n=0))


def test_partial_batch_and_changed_success_log_stop_before_any_target_write():
    params={'snapshot_date':DAY,'next_snapshot_date':date(2026,11,14)}
    schemas=update.SchemaConfig('etl_datasync_test','etl_datasync','dwd_datasync','temporary_dwd')
    log=dict(id=99,task_status='success',count=44869)
    for responses in ([ [log],[raw()], [dict(rows_n=1,newer_n=0)] ],
                      [ [log],[raw()], [dict(rows_n=44869,newer_n=0)], [dict(log,id=100)] ]):
        source=MagicMock();target=MagicMock()
        source.cursor.return_value.__enter__.return_value.fetchall.side_effect=responses
        with pytest.raises(RuntimeError):overseas.sync_oversea_inventory(target,source,schemas,params)
        target.cursor.assert_not_called()


def test_historical_item_does_not_present_uncollected_overseas_stock_as_zero():
    from app.services.replenishment_data import ReplenishmentDataService
    row=ReplenishmentDataService.__new__(ReplenishmentDataService)._serialize_item({})
    assert row['oversea_valid_quantity'] is None
    assert row['oversea_shipping_quantity'] is None
