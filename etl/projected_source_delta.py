"""Refresh a small keyed projection without replacing identical target rows.

There is no trustworthy last-modified cursor on the upstream history. The SELECT
must still cover the whole input window, including backfills and rows that aged
out. Compare after MySQL has applied the exact destination types and precision.
"""
from __future__ import annotations

import json


def sync_projection(source, target, *, query, params, table, columns, keys, batch_size):
    """Stage, reconcile and validate in the caller's transaction. No implicit commit."""
    if not keys or not set(keys).issubset(columns) or batch_size < 1:
        raise ValueError("Invalid source projection key or batch size")
    stage = "tmp_dashboard_source_projection"
    drop = f"drop temporary table if exists {stage}"
    join = " and ".join(f"t.{k} = s.{k}" for k in keys)
    # Compare keys too. A change of spelling can compare equal under the PK
    # collation, while consumers may still rely on the exact bytes.
    same = " and ".join(f"(binary t.{k} <=> binary s.{k})" for k in columns)
    fields = ", ".join(columns)
    values = ", ".join(f"%({k})s" for k in columns)
    target.execute(drop)
    target.execute(f"create temporary table {stage} like {table}")
    try:
        source.execute(query, params)
        total = 0
        while rows := source.fetchmany(batch_size):
            target.executemany(f"insert into {stage} ({fields}) values ({values})", rows)
            total += len(rows)

        target.execute(f"""
            delete t from {table} t left join {stage} s on {join}
            where s.{keys[0]} is null or not ({same})
        """)
        removed = target.rowcount
        target.execute(f"""
            insert into {table} ({fields})
            select {", ".join("s." + k for k in columns)}
            from {stage} s left join {table} t on {join}
            where t.{keys[0]} is null
        """)
        written = target.rowcount
        target.execute(f"select count(*) as n from {table}")
        if target.fetchone()["n"] != total:
            raise RuntimeError("同步后的本地记录数与上游投影不一致")
        # Keep the task log's existing source-row semantics even on a no-op.
        print(json.dumps(dict(stage="projection_delta", rows=total, removed=removed, written=written,
                              unchanged=total - written, step=table.rsplit(".", 1)[-1])), flush=True)
        return total
    finally:
        target.execute(drop)
