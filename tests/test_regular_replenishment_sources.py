"""Real source shapes and transaction guards for the regular replenishment ETL."""
import json
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from etl import regular_replenishment as reg
from etl import replenishment_test_db, replenishment_update as etl


END = date(2026, 12, 21)
OLD = ("欧洲站", "old", "item")
NEW = ("欧洲站", "new", "item")
GROUP = ("欧洲站", "ASIN1")
SCHEMAS = etl.SchemaConfig("isolated_regular", "etl_source", "dwd_source", "pricing")
PARAMS = dict(snapshot_date=END + timedelta(days=1), biz_date=END)


def link(key, merged=True, **fields):
    return dict(zip(reg.LINK_FIELDS, key), max_asin=GROUP[1], asin_merge_flag=int(merged), **fields)


def query(rows):
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.__iter__.return_value = rows
    return conn, cursor


def test_work_table_members_are_distinct_from_output_rows_and_returned_origin():
    assignments = {k: link(k) for k in (OLD, NEW)}
    assert reg._objects({NEW: link(NEW)}, assignments) == {GROUP: ([OLD, NEW], [NEW])}
    assignments[OLD] = link(OLD, merged=False)
    objects = reg._objects(assignments, assignments)
    assert objects == {OLD: ([OLD], [OLD]), GROUP: ([NEW], [NEW])}


def test_conflicting_link_or_missing_mapping_aborts_before_apply():
    with pytest.raises(ValueError, match="重复链接"):
        reg._index([link(OLD), link(OLD)], "快照")
    with pytest.raises(ValueError, match="缺少本批跟卖成员映射"):
        reg._objects({NEW: link(NEW)}, {})


def test_period_tags_for_single_link_and_merged_totals_not_member_vote():
    tags = {
        OLD: {90: (104, (34, 100, 15), "v1"), 180: (101, (200, 500, 100), "v1")},
        NEW: {90: (103, (56, 100, 15), "v1"), 180: (102, None, "v1")},
    }
    assert reg._period_values(tags, [OLD], False) == {90: 104, 180: 101}
    assert reg._period_values(tags, [OLD, NEW], True) == {90: (90, 200, 30)}


@pytest.mark.parametrize("tags,requires_history", [
    ({90: 104, 180: 104}, False), ({90: 103, 180: 101, 365: 103}, False),
    ({90: 102, 180: 103, 365: 104}, True), ({90: 104, 180: 102, 365: 101}, True),
    ({90: 103}, True), ({}, True), ({90: (91, 100, 18)}, True),
])
def test_only_skip_daily_queries_on_conclusive_exclusion(tags, requires_history):
    assert reg._needs_history(tags) == requires_history


def test_label_evidence_is_exact_and_incomplete_sources_never_replace_snapshot():
    labels = [link(OLD, label_period=f"{span}d", label_id=102, qty="120", amount="100.32",
                   profit="17.103", tag_version="v1") for span in reg.PERIODS]
    db, cursor = query(labels)
    assert reg._read_labels(db, END, {OLD})[OLD][90][1][2] == Decimal("17.103")
    assert cursor.execute.call_args.args[1] == (END,)
    with pytest.raises(ValueError, match="365"):
        reg._read_labels(query(labels[:2])[0], END, {OLD})
    with pytest.raises(ValueError, match="重复销售角色"):
        reg._read_labels(query(labels + labels)[0], END, {OLD})


def test_period_display_uses_the_same_snapshot_label_row_without_loading_daily_history():
    conn, cursor = query([dict(dt_date=END - timedelta(days=i)) for i in range(365)])
    cursor.fetchall.side_effect = [[link(NEW, False)], []]
    source, label_cursor = query([
        link(NEW, label_period=f"{span}d", label_id=104, tag_version="v1",
             qty=str(span // 2), amount="600", profit=profit)
        for span, profit in [(90, "24.3"), (180, "null"), (365, "36")]
    ])
    row, = reg.build_regular_decisions(conn, SCHEMAS, PARAMS, source_conn=source)
    periods = json.loads(row["regular_detail"])["periods"]
    assert row["regular_route"] is None
    assert set(periods) == {"90", "180"}
    assert periods["90"]["qty"] == 45 and periods["90"]["margin"] == pytest.approx(0.0405)
    assert periods["180"]["natural_daily"] == 0.5 and periods["180"]["margin"] is None
    label_cursor.execute.assert_called_once_with(reg.LABEL_SQL, (END,))
    assert cursor.execute.call_count == 3
    conn.commit.assert_not_called()
    source.commit.assert_not_called()


def test_merged_period_display_uses_summed_evidence_and_never_partially_counts_members(monkeypatch):
    conn, cursor = query([dict(dt_date=END - timedelta(days=i)) for i in range(365)])
    cursor.fetchall.side_effect = [[link(NEW)], [link(OLD), link(NEW)]]
    rows = []
    for span in reg.PERIODS:
        rows.append(link(OLD, label_period=f"{span}d", label_id=101, tag_version="v1",
                         qty="30", amount="100", profit="45"))
        rows.append(link(NEW, label_period=f"{span}d", label_id=101, tag_version="v1",
                         qty="36", amount="900", profit=None if span == 180 else "25"))
    monkeypatch.setattr(reg, "_read_days", lambda *args, **kwargs: iter(()))
    row, = reg.build_regular_decisions(conn, SCHEMAS, PARAMS, source_conn=query(rows)[0])
    periods = json.loads(row["regular_detail"])["periods"]
    assert set(periods) == {"90", "180"}
    assert periods["90"] == {"source": "组员周期合计", "passed": False,
                             "qty": 66, "natural_daily": pytest.approx(66 / 90), "margin": 0.07}
    assert periods["180"] == {"source": "日表复算", "passed": None, "observed_days": 0,
                              "qty": None, "natural_daily": None, "margin": None}


def test_group_member_sales_add_but_calendar_day_and_site_rank_count_once(monkeypatch):
    rows = [link(k, dt_date=END, qty=v, profit=2, amount=10, stock=stock,
                 minimum_qty=v, minimum_stock=stock, country="德国", rank_value=rank)
            for k, v, stock, rank in [(OLD, 1, 0, None), (NEW, 2, 1, 120)]]
    monkeypatch.setattr(reg, "_read_days", lambda *args, **kwargs: iter(rows))
    owners = {OLD: GROUP, NEW: GROUP}
    assert reg._history(None, "", END, END, owners)[GROUP] == {END: (3, 20, 4, True)}
    assert reg._site_history(None, "", END, END, owners)[GROUP]["德国"] == {END: (3, 120)}
    rows[1].update(stock=-9999, minimum_stock=-9999)
    assert reg._history(None, "", END, END, owners)[GROUP][END][3] is None


def test_missing_calendar_day_aborts_but_individual_lack_of_history_is_not_a_batch_error():
    conn, cursor = query([dict(dt_date=END-timedelta(days=i)) for i in range(364)])
    cursor.fetchall.side_effect = [[link(NEW, False)], []]
    with pytest.raises(ValueError, match="2025-12-22"):
        reg.build_regular_decisions(conn, SCHEMAS, PARAMS, source_conn=conn)
    conn.commit.assert_not_called()
    cursor.executemany.assert_not_called()
    assert replenishment_test_db.build_params(PARAMS["snapshot_date"])["product_start_date"] == END-timedelta(days=364)


def test_moq_and_rows_are_validated_before_commit():
    conn, cursor = query([])
    cursor.fetchone.return_value = dict(row_count=1, incomplete_moq_count=1)
    with pytest.raises(RuntimeError, match="起订量"):
        etl.validate_replenishment_result(conn, SCHEMAS, PARAMS)
    gate = etl.STEPS["moq_gating"].statements
    assert len(gate) == 1 and gate[0].startswith("update ")
    assert "when r.replenish_qty > 0 then r.replenish_cost" in gate[0]
    conn.commit.assert_not_called()


def test_clearance_appendix_does_not_mix_legacy_comparison_and_new_group_rates():
    sql = etl.build_clearance_audit_sql()
    assert "tmp_asin_merge_groups" not in sql
    assert "from tmp_asin_merge_group_daily_parts" in sql
    assert sql.count("join clearance_reference_groups grp") == 2
