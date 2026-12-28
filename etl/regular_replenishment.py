"""Prepare the evidence for regular replenishment in the snapshot transaction.

The legacy selection pass owns membership and recipient choice. Do not build a
second mapping from product names or send merged demand to the former store.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from itertools import islice

from etl.regular_replenishment_rules import SITES, evaluate, qualify
from etl.replenishment_advance import schema_name

RULE_VERSION = "regular_nonpeak_v1"
PERIODS = (90, 180, 365)
LINK_FIELDS = ("country_category", "seller_name_new", "seller_sku_adj")
LABEL_SOURCE_SQL = """from dws_datasync.dws_标签表汇总
where data_date={biz_date} and entity_type='sales_key'
  and label_period in ('90d','180d','365d') and label_id in (101,102,103,104)
"""
LABEL_SQL = """
select country_category, store as seller_name_new, msku as seller_sku_adj,
       label_period, label_id,
       json_unquote(json_extract(evidence_json,'$.rule_version')) as tag_version,
       json_unquote(json_extract(evidence_json,'$.metrics.period_sales_qty')) as qty,
       json_unquote(json_extract(evidence_json,'$.metrics.sales_amount')) as amount,
       json_unquote(json_extract(evidence_json,'$.metrics.tag_gross_profit')) as profit
""" + LABEL_SOURCE_SQL.format(biz_date="%s")


def _key(row):
    return tuple(row[k] for k in LINK_FIELDS)


def _index(rows, source):
    result = {}
    for row in rows:
        key = _key(row)
        if not all(key) or key in result:
            raise ValueError(f"{source}缺少链接键或存在重复链接 {key}")
        result[key] = row
    return result


def _objects(snapshot, assignments):
    """Keep the original-only fallback isolated, including in its sales history."""
    members = defaultdict(list)
    for key, assignment in assignments.items():
        if assignment["asin_merge_flag"]:
            members[key[0], assignment["max_asin"]].append(key)
    targets = defaultdict(list)
    for key, row in snapshot.items():
        if row["asin_merge_flag"]:
            group = key[0], row["max_asin"]
            member = assignments.get(key)
            if not group[1] or not member or not member["asin_merge_flag"] or member["max_asin"] != group[1]:
                raise ValueError(f"缺少本批跟卖成员映射 {key}")
            targets[group].append(key)
        else:
            targets[key].append(key)
    return {obj: (members[obj] if len(obj) == 2 else [obj], rows) for obj, rows in targets.items()}


def _read_labels(source, biz_date, keys):
    tags = defaultdict(dict)
    present = set()
    with source.cursor() as cursor:
        cursor.execute(LABEL_SQL, (biz_date,))
        for row in cursor:
            link = _key(row)
            if link not in keys:
                continue
            span = int(row["label_period"][:-1])
            if span in tags[link]:
                raise ValueError(f"{biz_date} 重复销售角色 {link} {span}天")
            present.add(span)
            values = [row[f] for f in ("qty", "amount", "profit")]
            # Single-link displays can still show recorded units without a margin.
            # Group qualification requires all three metrics for every member.
            totals = tuple(Decimal(str(v)) if v not in (None, "", "null") else None for v in values)
            tags[link][span] = (int(row["label_id"]), totals, row["tag_version"])
    missing = sorted(set(PERIODS) - present)
    if missing:
        raise ValueError(f"{biz_date} 本批销售角色源缺少周期 {missing}，停止覆盖补货批次")
    return tags


def _period_values(tags, links, merged):
    if not merged:
        return {span: record[0] for span, record in tags.get(links[0], {}).items()}
    result = {}
    for span in PERIODS:
        metrics = [tags.get(link, {}).get(span) for link in links]
        if all(entry and entry[1] is not None and None not in entry[1] for entry in metrics):
            result[span] = tuple(sum(values) for values in zip(*(entry[1] for entry in metrics)))
    return result


def _needs_history(tags):
    # Only skip a scan when single-link tags alone exclude both paths.
    # Otherwise allow group aggregation and missing-label day-based fallback.
    return not (tags.get(90) in (103, 104)
                and (tags.get(180) in (103, 104)
                     or (tags.get(180) in (101, 102) and tags.get(365) in (103, 104))))


def _batches(keys, size=100):
    pending = iter(sorted(keys))
    while batch := list(islice(pending, size)):
        yield batch


def _read_days(conn, table, start, end, keys, *, by_site=False):
    """Batch queries use the existing region/store/MSKU/date index."""
    fields = "country, max(nullif(ranking,0)) as rank_value" if by_site else """
        sum(sales_amount) as amount, sum(order_gross_profit) as profit,
        max(afn_fulfillable_quantity) as stock, min(sales_qty) as minimum_qty,
        min(afn_fulfillable_quantity) as minimum_stock"""
    extra = " and country in (" + ",".join(["%s"] * len(SITES)) + ")" if by_site else ""
    group = ",country" if by_site else ""
    with conn.cursor() as cursor:
        for batch in _batches(keys):
            placeholders = ",".join(["(%s,%s,%s)"] * len(batch))
            sql = f"""
                select country_category, seller_name_new, seller_sku_adj, dt_date,
                       sum(sales_qty) as qty, {fields}
                from {table}
                where (country_category, seller_name_new, seller_sku_adj) in ({placeholders})
                  and dt_date between %s and %s {extra}
                group by country_category, seller_name_new, seller_sku_adj, dt_date{group}
            """
            params = [v for key in batch for v in key] + [start, end]
            if by_site:
                params.extend(SITES)
            cursor.execute(sql, params)
            for row in cursor:
                if _key(row) in keys:
                    yield row


def _history(conn, table, start, end, owners):
    days = defaultdict(dict)
    for r in _read_days(conn, table, start, end, owners):
        if r["minimum_qty"] is None or r["minimum_qty"] < 0:
            continue
        stock = r["stock"]
        live = None if stock is None or r["minimum_stock"] == -9999 else stock > 0
        obj, day = owners[_key(r)], r["dt_date"]
        qty, amount, profit = r["qty"], r["amount"], r["profit"]
        prior = days[obj].get(day)
        if prior:
            qty += prior[0]
            amount += prior[1]
            profit += prior[2]
            live = True if live or prior[3] else None if None in (live, prior[3]) else False
        days[obj][day] = (qty, amount, profit, live)
    return days


def _site_history(conn, table, start, end, owners):
    sites = defaultdict(lambda: defaultdict(dict))
    for r in _read_days(conn, table, start, end, owners, by_site=True):
        group = sites[owners[_key(r)]][r["country"]]
        day = r["dt_date"]
        qty, rank = group.get(day, (0, 0))
        group[day] = (qty + r["qty"], max(rank, r["rank_value"] or 0))
    return sites


def build_regular_decisions(conn, schemas, params, *, source_conn=None):
    """Read both sources without committing. The caller owns the snapshot transaction."""
    from etl.replenishment_update import render_replenishment_work_table

    if source_conn is None:
        raise ValueError("未提供整体角色源，不能生成常规补货数据")
    schema = schema_name(schemas.target_schema)
    table = f"{schema}.dashboard_product_performance_daily"
    assignments_table = render_replenishment_work_table("tmp_asin_merge_assignments", schemas)
    end = params["biz_date"]
    start = end - timedelta(days=364)
    fields = "country_category, seller_name_new, seller_sku_adj, max_asin, asin_merge_flag"
    with conn.cursor() as cursor:
        cursor.execute(f"select {fields} from {schema}.dashboard_pur_plan_replenish_data where cur_date=%s",
                       (params["snapshot_date"],))
        snapshot = _index(cursor.fetchall(), "补货快照")
        if not snapshot:
            # The writer verifies that all input rows are in clearance or held
            # before allowing an empty result to replace the previous snapshot.
            return []
        cursor.execute(f"select {fields} from {assignments_table}")
        assignments = _index(cursor.fetchall(), "跟卖合并表")
        cursor.execute(f"select distinct dt_date from {table} where dt_date between %s and %s", (start, end))
        covered = {r["dt_date"] for r in cursor}
        absent = sorted({start + timedelta(days=i) for i in range(365)} - covered)
        if absent:
            raise ValueError(f"销售日表整日缺报 {len(absent)} 天，首个缺失日 {absent[0]}，停止替换批次")

    objects = _objects(snapshot, assignments)
    keys = {link for links, _ in objects.values() for link in links}
    labels = _read_labels(source_conn, end, keys)
    tags = {obj: _period_values(labels, links, len(obj) == 2)
            for obj, (links, _) in objects.items()}
    owners = {link: obj for obj, (links, _) in objects.items() if _needs_history(tags[obj])
              for link in links}
    days = _history(conn, table, start, end, owners)
    selected = {obj for obj in set(owners.values()) if qualify(end, days[obj], tags[obj])}
    rank_owners = {link: obj for link, obj in owners.items() if obj in selected}
    sites = _site_history(conn, table, start, end, rank_owners)

    decisions = []
    for obj, (links, output_links) in objects.items():
        single_totals = ({span: record[1] for span, record in labels.get(links[0], {}).items()}
                         if len(obj) != 2 else None)
        rule = evaluate(end, days.get(obj, {}), sites.get(obj, {}), tags[obj], label_totals=single_totals)
        details = rule["regular_detail"]
        details["member_count"] = len(links)
        details["merged"] = len(obj) == 2
        details["label_versions"] = sorted({item[2] for link in links
                                            for item in labels.get(link, {}).values() if item[2]})
        payload = json.dumps(details, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        for link in output_links:
            decisions.append(dict(zip(LINK_FIELDS, link)) | rule | {
                "regular_detail": payload, "regular_rule_version": RULE_VERSION,
            })
    return decisions
