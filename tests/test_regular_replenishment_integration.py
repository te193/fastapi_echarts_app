"""Offline contracts for the regular path. No database credentials are required."""
import json
import sqlite3
import sys
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from etl import replenishment_advance as advance
from etl import replenishment_update as update


DAY = date(2026, 12, 22)
PARAMS = {"snapshot_date": DAY, "biz_date": date(2026, 12, 21)}
SCHEMAS = update.SchemaConfig(target_schema="isolated_regular", etl_source_schema="etl_source",
                              dwd_source_schema="dwd_source", pricing_source_schema="pricing")


def _row(**overrides):
    row = dict(country_category="欧洲站", seller_name_new="Quankezhan", seller_sku_adj="QP0112a",
               max_asin="B08S3S9NCF", followed_flag=0, asin_merge_flag=1,
               asin_merge_target="Quankezhan/QP0112a", stock=277, effective_purchase_lead_days=10,
               max_cg_price=Decimal("12.90"), max_cg_transport_costs=Decimal("3.4454"),
               max_cg_box_pcs=60, disabled=0, asin_merge_reason="同ASIN库存充足不补货",
               history_recovery_flag=1, sales_adj_factor=8, replenish_qty=0)
    return dict(row, **overrides)


def _decision(row, **overrides):
    result = {key: row[key] for key in ("country_category", "seller_name_new", "seller_sku_adj")}
    result.update(regular_route="B", regular_rule_version="regular_nonpeak_v1",
                  regular_reason="历史取小", regular_detail='{"smooth_live_days":89}',
                  daily_sales=Decimal(342) / 89)
    return dict(result, **overrides)


def _snapshot(row, **overrides):
    return update._regular_stage_row(row, _decision(row, **overrides), DAY)


def test_group_uses_new_rate_even_when_old_assignment_said_fully_stocked():
    result = _snapshot(_row())
    assert result["qty"] == 240 and result["boxes"] == 4
    assert result["merge_reason"] == "产品组补货目标链接"
    assert result["arrival_days"] == Decimal(277) / (Decimal(342) / 89) - 10
    sql = update._REGULAR_INPUT_SQL
    assert "if(r.asin_merge_flag=1, g.group_support_inventory_qty, r.support_inventory_qty)" in sql
    assert "r.asin_merge_target" in sql


@pytest.mark.parametrize("changes,reason", [
    (dict(seller_name_new="other", followed_flag=1), "同ASIN已合并至主链接"),
    (dict(seller_name_new="another"), "同ASIN已合并至主链接"),
    (dict(asin_merge_target=None), "无可承接补货店铺"),
])
def test_non_recipients_never_receive_box_or_units(changes, reason):
    result = _snapshot(_row(**changes))
    assert result["daily_sales"] > 0 and result["need_qty"] > 0
    assert result["qty"] == result["boxes"] == 0
    assert result["merge_reason"] == reason
    assert result["level_sort"] == (13 if changes.get("asin_merge_target", "") is None else 11)


def test_returned_origin_uses_own_stock_but_other_origins_and_disabled_stores_cannot_order():
    returned = _row(asin_merge_flag=0, followed_flag=1, stock=0)
    assert _snapshot(returned, daily_sales=Decimal(1))["qty"] == 120
    assert _snapshot(dict(returned, asin_merge_target=None))["qty"] == 0
    disabled = _snapshot(_row(asin_merge_flag=0, disabled=1, asin_merge_target=None))
    assert disabled["qty"] == 0 and "禁补店铺" in disabled["regular_reason"]
    assert disabled["level_sort"] == 12


@pytest.mark.parametrize("stock,level,qty", [
    (45, 1, 85), (46, 2, 84), (75, 2, 55), (76, 3, 54), (100, 3, 50), (101, 4, 0),
])
def test_grade_thresholds_and_positive_unboxed_minimum(stock, level, qty):
    result = _snapshot(_row(stock=stock, max_cg_box_pcs=None), daily_sales=Decimal(1))
    assert (result["level_sort"], result["qty"], result["boxes"]) == (level, qty, 0)


def test_unrounded_rate_half_box_stockout_and_cost():
    # At a true 90 days the order triggers. A rate just below 1 must not round up to 1 first.
    assert _snapshot(_row(stock=100), daily_sales=Decimal("0.99999999"))["qty"] == 0
    result = _snapshot(_row(stock=0, max_cg_box_pcs=80), daily_sales=Decimal(1))
    assert (result["lead_qty"], result["arrival_qty"], result["need_qty"]) == (10, 0, 120)
    assert (result["lost_qty"], result["short_days"]) == (10, 10)
    assert (result["qty"], result["boxes"]) == (160, 2)
    assert "s.qty*(r.max_cg_price+r.max_cg_transport_costs)" in update._REGULAR_UPDATE


@pytest.mark.parametrize("route,rate", [("B", None), (None, None), (None, Decimal(8))])
def test_unqualified_objects_are_not_mislabeled_as_zero_sales_or_recovered(route, rate):
    result = _snapshot(_row(stock=0), regular_route=route, daily_sales=rate)
    assert result["qty"] == result["boxes"] == 0
    assert result["daily_sales"] is None and result["arrival_days"] is None
    assert result["level_sort"] == 10
    assert "r.history_recovery_flag=0" in update._REGULAR_UPDATE
    assert "r.sales_change_rate_adj=null, r.sales_adj_factor=1" in update._REGULAR_UPDATE


@pytest.mark.parametrize("route,detail,expected", [
    (None, {"periods": {"90": {"passed": False}, "180": {"passed": None}}}, 10),
    (None, {"periods": {"90": {"passed": False}, "180": {"passed": False}}}, 14),
    (None, {"periods": {"180": {"passed": True}, "365": {"passed": False}}}, 14),
    ("B", {"main_site": "德国", "qualified_months": 1}, 15),
    ("C", {"main_site": "英国", "qualified_months": 0}, 15),
    ("B", {"main_site": None, "qualified_months": 0}, 10),
])
def test_no_daily_level_uses_decision_evidence_and_keeps_restrictions(route, detail, expected):
    args = dict(regular_route=route, daily_sales=None, regular_detail=json.dumps(detail))
    row = _snapshot(_row(), **args)
    assert row["level_sort"] == expected and row["qty"] == 0 and row["daily_sales"] is None
    assert _snapshot(_row(disabled=1), **args)["level_sort"] == 12
    assert _snapshot(_row(asin_merge_target="other/M"), **args)["level_sort"] == 11


def test_daily_candidate_sql_drops_only_empty_and_placeholder_mskus():
    sql = update.REPLENISHMENT_RESULT_SQL.split("create temporary table tmp_pur_plan_candidate_keys as")[1].split(";")[0]
    sql = sql.replace("etl_datasync_test.dashboard_product_performance_daily", "daily")
    sql = sql.replace(" separator ','", "")  # SQLite defaults to the same comma separator.
    sql = sql.replace("%(candidate_start_date)s", "1").replace("%(biz_date)s", "1")
    with sqlite3.connect(":memory:") as db:
        db.execute("create table daily(dt_date, country_category, seller_name_new, seller_sku_adj, local_sku, seller_name)")
        db.executemany("insert into daily values(1, 'UK', 'shop', ?, '', 'shop')",
                       [(value,) for value in (None, "", " ", "-", " - ", "ABC-123", "-UK")])
        assert {r[2] for r in db.execute(sql)} == {"ABC-123", "-UK"}
    assert "trim(listing.seller_sku) not in ('', '-')" in update.REPLENISHMENT_RESULT_SQL
    assert "trim(seller_sku_adj) not in ('', '-')" in update.INSERT_SALABLE_DAYS_SQL


def test_invalid_msku_cannot_pass_publish_check():
    conn, cursor = _connection([])
    cursor.fetchone.return_value = {"row_count": 1, "invalid_msku_count": 1}
    with pytest.raises(RuntimeError, match="占位 MSKU"):
        update.validate_replenishment_result(conn, SCHEMAS, PARAMS)


def test_real_samples_use_inventory_and_moq_separately():
    assert _snapshot(_row(stock=391), daily_sales=Decimal("3.6"))["qty"] == 0
    suspended = _snapshot(_row(stock=1007, max_cg_box_pcs=40, sales_status="停售中"),
                          daily_sales=Decimal("14.251759"), regular_route="C")
    assert suspended["qty"] == 840 and "承接停售" in suspended["regular_reason"]
    result = _snapshot(_row(stock=140, max_cg_box_pcs=38), daily_sales=Decimal("1.4052"))
    assert result["qty"] == 38
    assert "when g.moq_status = 'below_minimum' then 0 else g.calculated_replenish_qty" in update.MOQ_GATING_SQL


def test_zero_rate_and_unknown_cost_are_separate_from_missing_history():
    zero = _snapshot(_row(), daily_sales=Decimal(0))
    assert zero["level_sort"] == 5 and zero["daily_sales"] == 0 and zero["qty"] == 0
    unpriced = _snapshot(_row(max_cg_price=None, max_cg_transport_costs=None))
    assert unpriced["qty"] == 240
    assert "缺采购价" in unpriced["regular_reason"] and "缺头程费" in unpriced["regular_reason"]


def _connection(rows):
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = rows
    cursor.rowcount = len(rows)
    return conn, cursor


def test_all_rows_are_staged_in_configured_schema_without_intermediate_commits():
    rows = [_row(), _row(seller_name_new="other")]
    conn, cursor = _connection(rows)
    assert update.apply_regular_decisions(conn, SCHEMAS, PARAMS, [_decision(r) for r in rows]) == 2
    sql = "\n".join(c.args[0] for c in cursor.execute.call_args_list)
    assert "etl_datasync_test." not in sql
    assert "isolated_regular.dashboard_replenishment_work_asin_merge_groups_v3" in sql
    assert "set g.group_daily_avg_sales=" in sql
    assert "set a.group_daily_avg_sales=g.group_daily_avg_sales" in sql
    assert "where a.asin_merge_flag=1" in sql
    assert "r.regular_reason=s.regular_reason" in sql
    assert "create table" not in sql and "drop table" not in sql
    insert, data = cursor.executemany.call_args.args
    assert "isolated_regular.dashboard_replenishment_regular_stage" in insert
    assert [r["qty"] for r in data] == [240, 0]
    for record in data:
        assert json.loads(record["regular_detail"]) == {"smooth_live_days": 89, "decision_stock_qty": 277}
    assert all(set(update._REGULAR_STAGE_FIELDS) <= r.keys() for r in data)
    conn.commit.assert_not_called()


@pytest.mark.parametrize("fault", ["missing", "duplicate", "extra", "mismatch", "two_targets", "missing_stock"])
def test_invalid_inputs_fail_before_updates(fault):
    rows = [_row(), _row(seller_name_new="another")]
    values = [_decision(r) for r in rows]
    if fault == "missing":
        values.pop()
    elif fault == "duplicate":
        values.append(values[0])
    elif fault == "extra":
        values.append(_decision(_row(seller_name_new="other")))
    elif fault == "mismatch":
        values[1]["daily_sales"] = Decimal(7)
    elif fault == "two_targets":
        rows[1]["asin_merge_target"] = "another/QP0112a"
    else:
        rows[0]["stock"] = None
    conn, cursor = _connection(rows)
    with pytest.raises(ValueError):
        update.apply_regular_decisions(conn, SCHEMAS, PARAMS, values)
    cursor.executemany.assert_not_called()


def test_delete_is_adjacent_to_insert_after_work_ddl():
    statements = update.build_replenishment_result_statements(SCHEMAS)
    assert statements[-2].startswith("delete from isolated_regular.dashboard_pur_plan_replenish_data")
    assert statements[-1].startswith("insert into isolated_regular.dashboard_pur_plan_replenish_data")
    assert "dashboard_replenishment_regular_stage" in "\n".join(update.DDL_STATEMENTS)


@pytest.mark.parametrize("scheduled", [False, True])
@pytest.mark.parametrize("flag,expected", [([], False), (["--legacy-regular"], True)])
def test_cli_passes_source_and_preserves_trial_inputs_in_both_modes(monkeypatch, flag, expected, scheduled):
    if scheduled:
        monkeypatch.setenv("DASHBOARD_RUN_STAMP", "20261222_083002")
    else:
        monkeypatch.delenv("DASHBOARD_RUN_STAMP", raising=False)
    target, source = MagicMock(), MagicMock()
    execute = MagicMock()
    monkeypatch.setattr(sys, "argv", ["replenishment_update", "--steps", "replenishment_result",
                                     "--skip-ddl", "--biz-date", "2026-12-21",
                                     "--snapshot-date", "2026-12-22", *flag])
    monkeypatch.setattr(update, "apply_database_ini_env", lambda: None)
    monkeypatch.setattr(update, "build_schema_config", lambda: SCHEMAS)
    monkeypatch.setattr(update, "connect_target", lambda: target)
    monkeypatch.setattr(update, "connect_source", lambda: source)
    monkeypatch.setattr(update, "execute_source_load_step", lambda *a: None)
    monkeypatch.setattr(update, "sync_oversea_inventory", lambda *a: None)
    load = MagicMock(return_value=["302"])
    monkeypatch.setattr(update, "load_trial_advice", load)
    monkeypatch.setattr(update, "execute_sql_step", execute)
    update.main()
    load.assert_called_once_with(source, date(2026, 12, 21), require_coverage=scheduled)
    execute.assert_called_once()
    assert execute.call_args.kwargs == {
        "trial_advice": ["302"], "regular_source": source, "legacy_regular": expected,
    }
    target.close.assert_called_once()
    source.close.assert_called_once()


@pytest.mark.parametrize("eligibility,allowed", [
    ({"candidate_count": 0, "allowed_count": 0}, False),
    ({"candidate_count": 1, "allowed_count": 1}, False),
    ({"candidate_count": 1, "allowed_count": 0}, True),
])
def test_empty_snapshot_validation_confirms_every_candidate_was_excluded(eligibility, allowed):
    conn, cursor = _connection([])
    cursor.fetchone.side_effect = [{"row_count": 0, "clearance_count": 0}, eligibility]
    if allowed:
        assert update.apply_regular_decisions(conn, SCHEMAS, PARAMS, []) == 0
    else:
        with pytest.raises(RuntimeError, match="has 0 rows"):
            update.apply_regular_decisions(conn, SCHEMAS, PARAMS, [])
    conn.commit.assert_not_called()
    cursor.executemany.assert_not_called()


def test_incomplete_write_is_fatal():
    conn, cursor = _connection([_row()])
    cursor.rowcount = 0
    with pytest.raises(RuntimeError, match="回写数量不一致"):
        update.apply_regular_decisions(conn, SCHEMAS, PARAMS, [_decision(_row())])
    conn.commit.assert_not_called()


@pytest.mark.parametrize("legacy,fail", [(False, ""), (True, ""), (False, "missing"), (False, "empty"),
                                         (False, "audit"), (False, "metrics"), (False, "publication")])
def test_order_and_rollback(monkeypatch, legacy, fail):
    events = []
    conn, cursor = _connection([] if fail == "empty" else [_row()])
    cursor.fetchone.return_value = None  # no unscoped legacy rows
    source = object()

    def build(connection, schemas, params, *, source_conn):
        assert source_conn is source and connection is conn and schemas is SCHEMAS
        events.append("regular")
        return [] if fail in ("missing", "empty") else [_decision(_row())]

    monkeypatch.setitem(sys.modules, "etl.regular_replenishment", SimpleNamespace(build_regular_decisions=build))
    monkeypatch.setattr(update, "build_replenishment_result_statements", lambda _: ["insert into base"])
    monkeypatch.setattr(advance, "prepare_campaign", lambda *a: {"active": True})
    monkeypatch.setattr(advance, "apply_campaign", lambda *a, **kw: events.append("advance"))
    monkeypatch.setattr(update, "apply_fixed_trial_quantities", lambda *a, **kw: events.append("trial"))
    monkeypatch.setattr(update, "refresh_replenishment_sales_spike_flags", lambda *a, **kw: 0)
    if fail == "empty":
        cursor.fetchone.side_effect = [None, {"row_count": 0}, {"candidate_count": 0, "allowed_count": 0}]
    else:
        monkeypatch.setattr(update, "validate_replenishment_result", lambda *a: 1)
    def stage(name):
        def perform(*args, **kwargs):
            events.append(name)
            if name == fail:
                raise ValueError("fault injection")
            return 1
        return perform
    monkeypatch.setattr(update, "refresh_clearance_audit", stage("audit"))
    monkeypatch.setattr(update, "_country_metrics_in_transaction", stage("metrics"))
    monkeypatch.setattr(update, "record_publication", stage("publication"))
    monkeypatch.setattr(update, "log_task", lambda *a, **kw: None)
    conn.commit.side_effect = lambda: events.append("commit")

    def run():
        update.execute_sql_step(conn, SCHEMAS, update.STEPS["replenishment_result"], PARAMS,
                                trial_advice=[{}], regular_source=source, legacy_regular=legacy)
    expected = ["advance", "trial", "audit", "metrics", "publication", "commit"]
    if fail:
        with pytest.raises(RuntimeError if fail == "empty" else ValueError):
            run()
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()
        assert events == ["regular"] + (expected[:expected.index(fail)+1] if fail in expected else [])
    else:
        run()
        assert events == (expected if legacy else ["regular", *expected])
        assert cursor.executemany.called == (not legacy)
