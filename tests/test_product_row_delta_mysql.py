"""Opt-in MySQL checks. Both the producer and its local copy live in the test schema."""
import json
from uuid import uuid4

import pytest
from pymysql.cursors import SSDictCursor

from etl import label_incremental_sources as incremental
from etl import label_local_sources as sources
from etl.dashboard_daily_update import connect_target
from test_label_incremental_sources_mysql import inputs, read_marker
from test_label_local_store_mysql import local_store


@pytest.fixture
def product(inputs, monkeypatch):
    source, target, schema, specs = inputs
    spec = specs[0]
    source.cursorclass = SSDictCursor
    monkeypatch.setattr(incremental, "project_columns", lambda ref, columns, indexes: columns)
    with target.cursor() as q:
        for name in (spec.table, spec.local_name):
            table = f"`{schema}`.`{name}`"
            q.execute(f"delete from {table}")
            q.execute(f"""alter table {table} drop primary key, modify start_date varchar(100) not null,
                add column tag_name varchar(100), add primary key(id,start_date),
                add key by_day(start_date,create_time)""")
            q.execute(f"""insert into {table} values
                (1,'2026-12-21',10,'2026-12-22','不变'),
                (2,'2026-12-21',20,'2026-12-22','Ab'),
                (1,'2026-12-22',30,null,'A'),
                (3,'2026-12-22',null,null,'同一天'),
                (4,'2026-12-23',40,'2026-12-24','整日删除')""")
        marker = read_marker(target, schema)
        marker["sources"][0]["columns"].append("tag_name")
        marker["sources"][0]["rows"] = 5
        marker["input_hash"] = incremental.manifest_hash(marker["sources"])
        q.execute(f"update `{schema}`.dashboard_label_local_input set manifest_json=%s",
                  (json.dumps(marker),))
    target.commit()

    def sync(progress=lambda _: None):
        return sources.sync_sources(source, target, schema, str(uuid4()), progress=progress)

    sync()
    return target, schema, f"`{schema}`.`{spec.table}`", f"`{schema}`.`{spec.local_name}`", sync


def rows(conn, table):
    with conn.cursor() as q:
        q.execute(f"select * from {table} order by id, start_date")
        return q.fetchall()


def test_sparse_change_moves_deletes_and_only_transfers_changed_rows(product):
    target, schema, remote, live, sync = product
    with target.cursor() as q:
        q.execute(f"update {remote} set tag_name='aB ' where id=2")
        q.execute(f"update {remote} set volume=0 where id=3")
        q.execute(f"update {remote} set start_date='2026-12-24' where id=1 and start_date='2026-12-22'")
        q.execute(f"delete from {remote} where id=4")
        q.execute(f"insert into {remote} values (5,'2026-12-21',50,null,null)")
    target.commit()
    events = []
    result = sync(events.append)
    assert result["transferred_rows"] == 4
    assert rows(target, remote) == rows(target, live)
    assert read_marker(target, schema) == result
    finished = [e for e in events if e["stage"] == "source_partition_reconciled"]
    assert [e["done"] for e in finished] == [1, 2, 3, 4]
    assert finished[-1]["total"] == 4
    complete = next(e for e in events if e["stage"] == "source_incremental_complete")
    assert complete["inserted_rows"] == 2 and complete["updated_rows"] == 2
    assert complete["deleted_rows"] == 2 and complete["retained_rows"] == 1
    assert sync() == result


def test_only_deletions_need_no_full_row_transfer(product):
    target, _, remote, live, sync = product
    with target.cursor() as q:
        q.execute(f"delete from {remote} where id in (2,4)")
    target.commit()
    assert sync()["transferred_rows"] == 0
    assert rows(target, remote) == rows(target, live)


def test_row_repair_reuses_remote_snapshot_and_catches_local_damage(product):
    target, _, remote, live, sync = product
    with target.cursor() as q:
        q.execute(f"update {live} set tag_name='damage' where id=2")
    target.commit()
    with connect_target() as writer:
        def change(event):
            if event["stage"] == "source_partition_plan" and event["changed_partitions"]:
                with writer.cursor() as q:
                    q.execute(f"update {remote} set volume=100 where id=2")
                writer.commit()
        assert sync(change)["transferred_rows"] == 1
    record = next(r for r in rows(target, live) if r["id"] == 2)
    assert record["tag_name"] == "Ab" and record["volume"] == 20
    assert sync()["transferred_rows"] == 1
    assert rows(target, remote) == rows(target, live)


@pytest.mark.parametrize("bad_date", ["2026/12/21", "2026-12-21 02:04:05"])
@pytest.mark.parametrize("side", ["source", "target"])
def test_non_iso_input_on_either_side_preserves_whole_partition_reconciliation(product, bad_date, side):
    target, _, remote, live, sync = product
    with target.cursor() as q:
        table = remote if side == "source" else live
        q.execute(f"update {table} set start_date=%s where id=2", (bad_date,))
    target.commit()
    events = []
    assert sync(events.append)["transferred_rows"] == 2
    assert rows(target, remote) == rows(target, live)
    assert any(e["stage"] == "source_row_fallback" for e in events)


def test_rollback_includes_changes_deletions_and_publication_metadata(product, monkeypatch):
    target, schema, remote, live, sync = product
    previous, original = read_marker(target, schema), rows(target, live)
    with target.cursor() as q:
        q.execute(f"delete from {remote} where id=2")
        q.execute(f"update {remote} set volume=17 where id=3")
        q.execute(f"insert into {remote} values(7,'2026-12-25',12,null,'插入')")
        q.execute(f"select count(*) as n from `{schema}`.dashboard_label_local_source_batch")
        count = q.fetchone()
    target.commit()
    original_validate = incremental.validate_delta
    def reject(expected, actual, keys):
        original_validate(expected, actual, keys)
        assert rows(target, live) == rows(target, remote)
        raise RuntimeError("post-write mismatch")

    with monkeypatch.context() as m:
        m.setattr(incremental, "validate_delta", reject)
        with pytest.raises(RuntimeError, match="post-write mismatch"):
            sync()
    assert rows(target, live) == original
    assert previous == read_marker(target, schema)
    with target.cursor() as q:
        q.execute(f"select count(*) as n from `{schema}`.dashboard_label_local_source_batch")
        assert count == q.fetchone()
    assert sync()["transferred_rows"] == 2
    assert rows(target, live) == rows(target, remote)


@pytest.mark.parametrize("dense", [False, True])
def test_multi_batch_changes_count_only_modified_rows(product, dense):
    target, _, remote, live, sync = product
    with target.cursor() as q:
        q.executemany(f"insert into {remote} values (%s,'2026-12-26',1,null,'甲')",
                      [(i,) for i in range(10, 6020)])
    target.commit()
    assert sync()["transferred_rows"] == 6010
    with target.cursor() as q:
        predicate = "" if dense else " and mod(id,2)=0"
        q.execute(f"update {remote} set volume=22 where start_date='2026-12-26'{predicate}")
    target.commit()
    events = []
    result = sync(events.append)
    n = 6010 if dense else 3005
    assert result["transferred_rows"] == n
    assert rows(target, live) == rows(target, remote)
    plan = next(e for e in events if e["stage"] == "source_partition_plan")
    assert plan["candidate_rows"] == 6010 and "planned_transfer_rows" not in plan
    copies = [e["rows"] for e in events if e["stage"] == "source_delta_copy"]
    assert copies == ([5000, 6010] if dense else [1000, 2000, 3000, 3005])


def test_extra_unique_key_cannot_redirect_an_upsert(product):
    target, _, remote, live, sync = product
    with target.cursor() as q:
        q.execute(f"alter table {live} add unique key by_tag(tag_name)")
        q.execute(f"update {remote} set volume=81 where id=2")
    target.commit()
    events = []
    assert sync(events.append)["transferred_rows"] == 2
    assert not any(e["stage"] == "source_partition_reconciled" for e in events)
    assert rows(target, live) == rows(target, remote)


def test_real_post_write_check_rejects_a_tampered_payload(product, monkeypatch):
    from etl.product_row_delta import ProductDelta

    target, schema, remote, live, sync = product
    before = read_marker(target, schema)
    previous = rows(target, live)
    with target.cursor() as q:
        q.execute(f"update {remote} set tag_name='新值' where id=2")
    target.commit()
    apply = ProductDelta.apply

    def alter_payload(self, cursor, table, names):
        cursor.execute(f"update {self.upserts} set tag_name='错误' where id=2")
        apply(self, cursor, table, names)

    monkeypatch.setattr(ProductDelta, "apply", alter_payload)
    with pytest.raises(RuntimeError, match="fingerprint mismatch"):
        sync()
    assert rows(target, live) == previous
    assert read_marker(target, schema) == before


def test_whole_day_rekey_skips_signatures_but_preserves_day_patch_and_sparse_edits(product, monkeypatch):
    from etl import product_row_delta as delta

    target, schema, remote, live, sync = product
    with target.cursor() as q:
        q.execute(f"update {remote} set id=id+500 where start_date='2026-12-21'")
        q.execute(f"update {remote} set volume=19 where start_date='2026-12-22' and id=1")
    target.commit()

    calls = []
    read = delta._signatures

    def capture(conn, table, expr, day):
        calls.append(day)
        return read(conn, table, expr, day)

    monkeypatch.setattr(delta, "_signatures", capture)
    events = []
    assert sync(events.append)["transferred_rows"] == 3
    assert sorted(calls) == ["2026-12-22", "2026-12-22"]
    complete = next(e for e in events if e["stage"] == "source_incremental_complete")
    assert complete["rekeyed_days"] == 1 and complete["rekeyed_rows"] == 2
    assert (complete["deleted_rows"], complete["updated_rows"], complete["inserted_rows"]) == (2, 1, 2)
    assert rows(target, remote) == rows(target, live)


def test_interleaved_ids_are_not_proof_of_a_day_rewrite(product):
    target, _, remote, live, sync = product
    with target.cursor() as q:
        # On the 21st, the ranges [1,2] and [2,9] share their boundary.
        q.execute(f"update {remote} set id=9 where start_date='2026-12-21' and id=1")
    target.commit()
    events = []
    assert sync(events.append)["transferred_rows"] == 1
    complete = next(e for e in events if e["stage"] == "source_incremental_complete")
    assert complete["rekeyed_days"] == 0
    assert rows(target, remote) == rows(target, live)


def test_day_replacement_rolls_back_if_written_rows_differ(product, monkeypatch):
    from etl.product_row_delta import ProductDelta

    target, schema, remote, live, sync = product
    before, old = read_marker(target, schema), rows(target, live)
    with target.cursor() as q:
        q.execute(f"update {remote} set id=id+500 where start_date='2026-12-21'")
    target.commit()
    apply = ProductDelta.apply

    def break_stage(self, cursor, table, names):
        assert self.rekeyed == {"2026-12-21": 2}
        cursor.execute(f"update {self.upserts} set volume=812")
        apply(self, cursor, table, names)

    monkeypatch.setattr(ProductDelta, "apply", break_stage)
    with pytest.raises(RuntimeError, match="fingerprint mismatch"):
        sync()
    assert rows(target, live) == old and read_marker(target, schema) == before


def test_rekey_refuses_changed_delete_count_and_rolls_back(product, monkeypatch):
    from etl.product_row_delta import ProductDelta

    target, schema, remote, live, sync = product
    old, marker = rows(target, live), read_marker(target, schema)
    with target.cursor() as q:
        q.execute(f"update {remote} set id=id-50 where start_date='2026-12-21'")
    target.commit()
    apply = ProductDelta.apply

    def remove_before_apply(self, cursor, table, names):
        assert self.rekeyed == {"2026-12-21": 2}
        cursor.execute(f"delete from {table} where id=1 and start_date='2026-12-21'")
        apply(self, cursor, table, names)

    monkeypatch.setattr(ProductDelta, "apply", remove_before_apply)
    with pytest.raises(RuntimeError, match="date changed during publication"):
        sync()
    assert rows(target, live) == old and read_marker(target, schema) == marker


def test_rekey_can_share_a_publication_with_disappearing_days_and_sparse_deletes(product):
    target, _, remote, live, sync = product
    with target.cursor() as q:
        q.execute(f"update {remote} set id=id+100 where start_date='2026-12-21'")
        q.execute(f"delete from {remote} where id=3 or start_date='2026-12-23'")
        # Key 1 on the 22nd must survive the replacement of the 21st.
        q.execute(f"insert into {remote} values (1,'2026-12-24',14,null,'新日期')")
    target.commit()
    events = []
    result = sync(events.append)
    complete = next(e for e in events if e["stage"] == "source_incremental_complete")
    assert complete["rekeyed_days"] == 1
    assert (complete["inserted_rows"], complete["deleted_rows"], complete["updated_rows"]) == (3, 4, 0)
    assert rows(target, remote) == rows(target, live)
    again = []
    assert sync(again.append) == result  # The manifest describes its original publication.
    assert not any(e["stage"] == "source_delta_copy" for e in again)
    assert any(e["stage"] == "inputs_reused" and e["transferred_rows"] == 0 for e in again)
