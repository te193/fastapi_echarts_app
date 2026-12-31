"""Sparse transfer for the shared raw product input.

The producer snapshot and the publication lock are owned by the caller. Only
temporary tables are populated before the existing publication transaction.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date

from etl.label_local_sql import quote
from etl.shared_product_inputs import LOCAL_TABLE

KEY = ("id", "start_date")


def row_hash_sql(names):
    fields = ", ".join(quote(name) for name in names)
    return f"sha2(cast(json_array({fields}) as char character set utf8mb4),256)"


def _key_indexes(indexes):
    # An upsert must never resolve to a different unique identity.
    unique = {k: v for k, v in indexes.items() if v and v[0][0] == 0}
    primary = [(0, name, None) for name in KEY]
    by_day = any(v and v[0][1:] == ("start_date", None) for v in indexes.values())
    return unique == {"primary": primary} and by_day


def supports_product_delta(spec, columns, keys, remote_indexes, local_indexes):
    if spec.local_name != LOCAL_TABLE or not keys:
        return False
    kinds = {c["column_name"]: c["column_type"].lower().split("(")[0]
             for c in columns if c["is_nullable"] == "NO"}
    if kinds.get("id") not in ("bigint", "int") or kinds.get("start_date") != "varchar":
        return False
    if not _key_indexes(remote_indexes) or not _key_indexes(local_indexes):
        return False
    try:
        return all(date.fromisoformat(day).isoformat() == day for day in keys)
    except ValueError:
        return False


@dataclass
class ProductDelta:
    upserts: str
    deleted: str
    inserted_rows: int = 0
    updated_rows: int = 0
    deleted_rows: int = 0
    # Old cardinality per ISO date. The new rows share the normal staging table.
    rekeyed: dict[str, int] = field(default_factory=dict)
    rekeyed_rows: int = 0

    @property
    def transferred_rows(self):
        return self.inserted_rows + self.updated_rows

    def drop(self, target):
        with target.cursor() as q:
            q.execute(f"drop temporary table if exists {self.upserts}, {self.deleted}")

    def prepare(self, target, live):
        if target.get_autocommit():
            raise RuntimeError("product delta requires a transactional target")
        self.drop(target)
        with target.cursor() as q:
            for table, fields in ((self.upserts, "*"), (self.deleted, "id,start_date")):
                q.execute(f"create temporary table {table} (primary key(id,start_date)) "
                          f"engine=innodb as select {fields} from {live} where 0")

    def apply(self, cursor, live, names):
        # The caller holds the publication lock. Keep replacement and read-back
        # in the same transaction as the sparse patch, ledger and manifest.
        for day, expected in self.rekeyed.items():
            cursor.execute(f"delete from {live} where {_DAY}", (day, day))
            if cursor.rowcount != expected:
                raise RuntimeError("product date changed during publication")
        sparse_deletes = self.deleted_rows - sum(self.rekeyed.values())
        if sparse_deletes:
            cursor.execute(
                f"delete l from {self.deleted} d straight_join {live} l "
                "on l.id=d.id and l.start_date=d.start_date"
            )
            if cursor.rowcount != sparse_deletes:
                raise RuntimeError("product removal set changed during publication")
        if self.transferred_rows:
            fields = ", ".join(quote(n) for n in names)
            updates = ", ".join(f"{quote(n)}=s.{quote(n)}" for n in names if n not in KEY)
            on_update = f" on duplicate key update {updates}" if self.updated_rows else ""
            cursor.execute(
                f"insert into {live} ({fields}) select {fields} from {self.upserts} s{on_update}"
            )


# The indexed equality is only a coarse filter. The binary predicate proves
# that each returned row belongs to exactly this ISO day, even on ai_ci columns.
_DAY = "start_date=%s and cast(start_date as binary)=cast(%s as binary)"


def _id_range(conn, table, day):
    # The date index covers the InnoDB primary key. Count only *exact* dates:
    # DATE(start_date) in the partition fingerprint can also match other text.
    with conn.cursor() as q:
        q.execute(f"select count(*) as n, min(id) as lo, max(id) as hi from {table} where {_DAY}",
                  (day, day))
        return q.fetchone()


def _all_keys_replaced(pool, source, target, table, live, day, before, after):
    if not before or not after:
        return False
    pending = pool.submit(_id_range, source, table, day)
    old = _id_range(target, live, day)
    new = pending.result()
    # Disjoint ranges prove no common (id, start_date). Overlap, including
    # touching endpoints, always goes through the full per-key comparison.
    return (old["n"] == before and new["n"] == after
            and (old["hi"] < new["lo"] or new["hi"] < old["lo"]))


def _signatures(conn, table, expression, day):
    with conn.cursor() as q:
        q.execute(f"select id, unhex({expression}) as sig from {table} where {_DAY}", (day, day))
        return {r["id"]: r["sig"] for r in q}


def _copy(source, target, spec, columns, table, day, ids, batch, progress):
    fields = ",".join(quote(n) for n in columns)
    insert = f"insert into {batch.upserts} ({fields}) values ({','.join(['%s'] * len(columns))})"
    sql = f"select {fields} from {table} where {_DAY}"
    args = (day, day)
    if ids is not None:
        sql += " and id in %s"
        args += (ids,)
    copied = 0
    with source.cursor() as reader:
        reader.execute(sql, args)
        while rows := reader.fetchmany(5000):
            with target.cursor() as q:
                q.executemany(insert, [tuple(r[n] for n in columns) for r in rows])
            target.commit()
            copied += len(rows)
            progress({"stage": "source_delta_copy", "source": spec.reference,
                      "rows": batch.transferred_rows + copied})
    return copied


def stage_product_delta(source, target, schema, spec, names, keys, remote, local, progress):
    """Bound memory to one day. Non-ISO partitions fall back before live writes."""
    live = f"{quote(schema)}.{quote(spec.local_name)}"
    table = f"{quote(spec.schema)}.{quote(spec.table)}"
    batch = ProductDelta(
        f"{quote(schema)}.{quote(spec.local_name + '__upserts')}",
        f"{quote(schema)}.{quote(spec.local_name + '__deletes')}",
    )
    batch.prepare(target, live)
    signature = row_hash_sql(names)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="product-key") as pool:
        for done, day in enumerate(keys, 1):
            before = local.get(day, {}).get("rows", 0)
            after = remote.get(day, {}).get("rows", 0)
            if not before or _all_keys_replaced(pool, source, target, table, live, day, before, after):
                # Same source snapshot used for the fingerprint and range check.
                # A fully rekeyed day needs every row, but no per-key signatures.
                copied = _copy(source, target, spec, names, table, day, None, batch, progress)
                if copied != after:
                    batch.drop(target)
                    return None
                batch.inserted_rows += copied
                if before:
                    batch.rekeyed[day] = before
                    batch.rekeyed_rows += copied
                    batch.deleted_rows += before
            else:
                pending = pool.submit(_signatures, source, table, signature, day) if after else None
                old = _signatures(target, live, signature if after else "NULL", day)
                new = pending.result() if pending else {}
                # A canonical subset must cover every row counted by DATE(start_date).
                if len(old) != before or len(new) != after:
                    batch.drop(target)
                    return None
                removed = old.keys() - new.keys()
                if removed:
                    with target.cursor() as q:
                        q.executemany(f"insert into {batch.deleted} (id,start_date) values (%s,%s)",
                                      [(i, day) for i in sorted(removed)])
                    target.commit()
                    batch.deleted_rows += len(removed)
                changed = sorted(i for i, sig in new.items() if old.get(i) != sig)
                # A completely rewritten day already needs all rows. Stream it in
                # one query instead of sending thousands of primary keys back.
                if changed and len(changed) == after:
                    groups = (None,)
                else:
                    groups = (tuple(changed[i:i+1000]) for i in range(0, len(changed), 1000))
                for ids in groups:
                    copied = _copy(source, target, spec, names, table, day, ids, batch, progress)
                    if copied != (after if ids is None else len(ids)):
                        raise RuntimeError("incomplete product row transfer")
                    updated = sum(i in old for i in (changed if ids is None else ids))
                    batch.updated_rows += updated
                    batch.inserted_rows += copied - updated
            progress({"stage": "source_partition_reconciled", "local_name": spec.local_name,
                      "date": day, "done": done, "total": len(keys)})
    return batch
