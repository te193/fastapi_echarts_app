"""Read dated replenishment results inside the same consistent transaction as the list."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
import json
import pymysql


class StaleReplenishment(Exception):
    """The caller still has the previous list in the browser."""


@dataclass(frozen=True)
class Publication:
    day: date
    marker: dict
    previous: str = ""

    @property
    def token(self) -> str:
        # A flow chart also depends on the previous day's version.
        return f"{self.day:%Y%m%d}-{self.marker.get('batch_id', 'legacy')}-{self.previous or 'legacy'}"

    @property
    def business_date(self):
        return self.marker.get("biz_date") or self.day - timedelta(days=1)

    def advice(self, conn):
        count = self.marker.get("trial_count")
        if count is None:
            return None  # pre-migration result; the old dated fallback is still required
        with conn.cursor() as q:
            q.execute("""select evidence from dashboard_replenishment_trial_evidence
                         where snapshot_date=%s order by position_in_batch""", (self.day,))
            records = q.fetchall()
        if len(records) != count:
            raise ValueError("本批新品采购依据缺失，请核对发布批次")
        index = {}
        for record in records:
            row = json.loads(record["evidence"])
            for field in ("recommended_purchase_qty", "prerequisite_met", "stage_id"):
                if row.get(field) is not None and isinstance(row[field], str):
                    row[field] = Decimal(row[field])
            key = tuple(str(row[k]).strip().casefold() for k in ("country_category", "store", "msku"))
            if not all(key) or key in index:
                raise ValueError("本批新品采购依据键异常")
            index[key] = row
        return index


def _optional_rows(conn, query, args=()):
    try:
        with conn.cursor() as cursor:
            cursor.execute(query, args)
            return cursor.fetchall()
    except pymysql.err.ProgrammingError as exc:
        if not exc.args or exc.args[0] != 1146:
            raise
        return ()  # old installation: no marker table before the first ETL


def read_publication(conn, day, expected=""):
    rows = _optional_rows(conn, """select snapshot_date, biz_date, batch_id, trial_count, published_at
        from dashboard_replenishment_publication where snapshot_date<=%s
        order by snapshot_date desc limit 2""", (day,))
    by_day = {r["snapshot_date"]: r for r in rows if r.get("batch_id")}
    current = by_day.pop(day, {})
    previous = next((r["batch_id"] for r in by_day.values()), "")
    publication = Publication(day, current, previous)
    if expected and expected != publication.token:
        raise StaleReplenishment("这一天的补货数据已重新发布，请刷新列表后再查看或导出。")
    return publication


def empty_dates(conn):
    # A successful batch with every candidate excluded has no entry in the detail table.
    return [r["snapshot_date"] for r in _optional_rows(conn, """
        select snapshot_date from dashboard_replenishment_publication
        where result_rows=0 order by snapshot_date desc""") if r.get("snapshot_date")]
