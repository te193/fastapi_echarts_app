"""Inventory trigger for 302 links. The upstream advice owns the fixed order size."""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from etl.replenishment_advance import schema_name


TRIAL_ADVICE_SQL = """
select s.country_category, s.store, s.msku, a.stage_id, a.stage_name, a.first_sellable_date,
       a.prerequisite_met, a.recommended_purchase_qty, a.purchase_status, a.reason
from dws_datasync.dws_product_operation_status_daily s
left join dws_datasync.dws_product_new_product_purchase_advice a
  on a.data_date = s.data_date and a.country_category = s.country_category
 and a.store = s.store and a.msku = s.msku
where s.data_date = %s and s.entity_type = 'sales_key' and s.status_id = 302
"""


def fixed_trial_quantity(row):
    expected = {1: 100, 2: 200}.get(row["stage_id"])
    if (expected and row["prerequisite_met"] == 1
            and row["purchase_status"] == "not_ordered"
            and row["recommended_purchase_qty"] == expected):
        return expected
    return 0


def load_trial_advice(source_conn, biz_date):
    """Keep 302 rows without advice so ordinary demand cannot leak through."""
    with source_conn.cursor() as cursor:
        cursor.execute(TRIAL_ADVICE_SQL, (biz_date,))
        rows = cursor.fetchall()
        if not rows:
            cursor.execute("""select 1 from dws_datasync.dws_product_operation_status_daily
                              where data_date = %s and entity_type = 'sales_key' limit 1""", (biz_date,))
            if not cursor.fetchall():
                raise ValueError(f"{biz_date} 运营状态快照缺失，无法确认新品采购资格")
    seen = set()
    for row in rows:
        key = tuple(str(row[k] or "").strip().casefold() for k in ("country_category", "store", "msku"))
        if not all(key) or key in seen:
            raise ValueError(f"{biz_date} 新品采购建议的销售链接缺失或重复")
        seen.add(key)
    return rows


def _key(*values):
    return tuple(str(v).strip().casefold() for v in values)


def trial_daily_sales(first_day, biz_date, days):
    """One record per regional day. Short launch windows are not stockouts."""
    if not first_day or first_day > biz_date:
        return None, "缺少有效首次可售日"
    span = min(30, (biz_date - first_day).days + 1)
    total, available = Decimal(0), 0
    for offset in range(span):
        day = biz_date - timedelta(days=offset)
        item = days.get(day)
        if not item or item["invalid"]:
            return None, f"{day}销量或库存记录缺失或无效"
        if item["in_stock"]:
            available += 1
            total += item["qty"]
    if not available:
        return None, "新品观察期无有货日"
    # Same half-window floor as 45/90, scaled to actual elapsed selling days.
    return total / max(available, (span + 1) // 2), None


def _trial_inputs(cursor, schemas, snapshot_date, biz_date, advice):
    """Use the existing assignment, never re-rank a group or transfer its advice."""
    from etl.replenishment_update import render_replenishment_work_table

    schema = schema_name(schemas.target_schema)
    groups = render_replenishment_work_table("tmp_asin_merge_groups", schemas)
    links = render_replenishment_work_table("tmp_asin_merge_assignments", schemas)
    keys = [(r["country_category"], r["store"], r["msku"]) for r in advice]
    cursor.execute(f"""
        select r.country_category, r.seller_name_new, r.seller_sku_adj, r.asin_merge_flag,
               r.followed_flag, r.asin_merge_target, r.replenish_block_reason,
               r.effective_purchase_lead_days as lead_days,
               case when r.asin_merge_flag=1 then g.group_support_inventory_qty
                    else r.support_inventory_qty end as stock,
               disabled.seller_name_new is not null as disabled
        from `{schema}`.dashboard_pur_plan_replenish_data r
        left join {groups} g on r.asin_merge_flag=1 and g.country_category=r.country_category
                            and g.max_asin=r.max_asin
        left join `{schema}`.dashboard_replenishment_disabled_store_sync disabled
            on disabled.seller_name_new=lower(trim(r.seller_name_new))
           and disabled.country_category=trim(r.country_category)
        where r.cur_date=%s and (r.country_category,r.seller_name_new,r.seller_sku_adj) in %s
    """, (snapshot_date, keys))
    snapshots = {_key(r["country_category"], r["seller_name_new"], r["seller_sku_adj"]): r
                 for r in cursor.fetchall()}
    if not snapshots:
        return snapshots, {}
    # Aggregate countries and group members before counting a day as available.
    cursor.execute(f"""
        select r.country_category, r.seller_name_new, r.seller_sku_adj, p.dt_date,
               sum(p.sales_qty) as qty, max(p.afn_fulfillable_quantity>0) as in_stock,
               max(p.sales_qty is null or p.sales_qty<0 or p.afn_fulfillable_quantity is null) as invalid
        from `{schema}`.dashboard_pur_plan_replenish_data r
        left join {links} m on r.asin_merge_flag=1 and m.country_category=r.country_category
                           and m.max_asin=r.max_asin
        join `{schema}`.dashboard_product_performance_daily p
          on p.country_category=r.country_category
         and p.seller_name_new=if(r.asin_merge_flag=1,m.seller_name_new,r.seller_name_new)
         and p.seller_sku_adj=if(r.asin_merge_flag=1,m.seller_sku_adj,r.seller_sku_adj)
         and p.dt_date between %s and %s
        where r.cur_date=%s and (r.country_category,r.seller_name_new,r.seller_sku_adj) in %s
        group by r.country_category,r.seller_name_new,r.seller_sku_adj,p.dt_date
    """, (biz_date - timedelta(days=29), biz_date, snapshot_date, keys))
    daily = defaultdict(dict)
    for r in cursor.fetchall():
        daily[_key(r["country_category"], r["seller_name_new"], r["seller_sku_adj"])][r["dt_date"]] = r
    return snapshots, daily


def trial_decision(row, snapshot, days, biz_date):
    daily, error = trial_daily_sales(row["first_sellable_date"], biz_date, days)
    stock, lead = snapshot["stock"], snapshot["lead_days"]
    if stock is None or stock < 0 or lead is None or lead < 0:
        error = "新品综合库存或交期无效"
    if error:
        daily = None
    sales = daily or Decimal(0)
    inventory = stock or 0
    lead_qty = sales * (lead or 0)
    arrival = max(inventory - lead_qty, 0)
    cover = inventory / sales if sales else None
    arrival_days = cover - lead if sales else None
    # Match snapshot precision after division, including repeating rates at the boundary.
    arrival_for_level = round(arrival_days, 6) if sales else None
    level = 5 if not sales else next((i for i, limit in enumerate((35, 65, 90), 1)
                                     if arrival_for_level <= limit), 4)
    level_name = ("紧急补货", "建议补货", "计划补货", "库存充足", "日销为0")[level - 1]
    need = max(120 * sales - arrival, 0)
    qty = fixed_trial_quantity(row)
    target = f"{row['store']}/{row['msku']}"
    reason = None
    if snapshot["disabled"]:
        reason = "禁补店铺"
    elif snapshot["followed_flag"]:
        reason = "被跟卖点不补货"
    elif snapshot["asin_merge_flag"] and _key(snapshot["asin_merge_target"]) != _key(target):
        reason = snapshot["replenish_block_reason"] or "非跟卖承接链接"
    elif not qty:
        reason = "新品期无有效采购建议"
    elif error or not sales:
        reason = error or "新品有货日销量为0"
    elif level > 3:
        reason = "新品到货后库存超过90天"
    if reason:
        qty = 0
    return dict(daily=daily, level=level, level_name=error or level_name,
                stock=inventory if daily is not None else None,
                cover=cover, arrival_days=arrival_days, arrival=arrival if daily is not None else None,
                lead_qty=lead_qty, base=max(120 * sales - inventory, 0), need=need,
                shortage=max(lead_qty - inventory, 0), short_days=max(-arrival_days, 0) if sales else 0,
                qty=qty, post_days=(arrival + qty) / sales if qty else None,
                reason=reason or ("产品组补货目标链接" if snapshot["asin_merge_flag"] else None))


def apply_fixed_trial_quantities(conn, schemas, snapshot_date, advice, *, biz_date, clear_regular=True):
    if not advice:
        return 0
    schema = schema_name(schemas.target_schema)
    reset = ("regular_rule_version=null, regular_route=null, regular_reason=null, "
             "regular_detail=null," if clear_regular else "")
    sql = f"""
        update `{schema}`.dashboard_pur_plan_replenish_data
        set history_recovery_flag=0, replenish_block_reason=%(reason)s,
            {reset}
            daily_avg_sales=%(daily)s, pre_daily_avg_sales=%(daily)s,
            pre_normal_replenish_need_qty=120*%(daily)s-%(stock)s,
            sales_change_rate_adj=null, sales_adj_factor=1,
            salable_days=fba_local_quantity/nullif(%(daily)s,0),
            `60d_stocko_qty`=60*%(daily)s-fba_local_quantity,
            `90d_stocko_qty`=90*%(daily)s-fba_local_quantity,
            `180d_stocko_qty`=180*%(daily)s-fba_local_quantity,
            stockout_status=case
                when %(daily)s is null then null
                when %(cover)s>60 then '不会缺货'
                when stock_up_num=0 and local_quantity=0 and oversea_valid_quantity=0
                 and oversea_shipping_quantity=0 then '缺货未补货'
                else '缺货已补货' end,
            group_daily_avg_sales=if(asin_merge_flag=1,%(daily)s,null),
            inventory_support_days=%(cover)s, arrival_inventory_support_days=%(arrival_days)s,
            arrival_inventory_qty=%(arrival)s, lead_time_demand_qty=%(lead_qty)s,
            base_replenish_need_qty=%(base)s, lead_adjusted_replenish_need_qty=%(need)s,
            lead_time_stockout_flag=(%(shortage)s>0), lead_time_stockout_days=%(short_days)s,
            lead_time_lost_sales_qty=%(shortage)s,
            support_replenish_level_sort=%(level)s, support_replenish_level=%(level_name)s,
            replenish_dur_calc_stocko_qty=%(need)s,
            replenish_need_qty=if(%(level)s<=3,%(need)s,0),
            trial_fixed_replenish_qty=nullif(%(qty)s,0), trial_post_support_days=%(post_days)s,
            replenish_qty=%(qty)s,
            replenish_box_qty=if(max_cg_box_pcs>0,ceil(%(qty)s/max_cg_box_pcs),0),
            replenish_cost=%(qty)s*(coalesce(max_cg_price,0)+coalesce(max_cg_transport_costs,0))
        where cur_date=%(snapshot)s and country_category=%(area)s
          and seller_name_new=%(store)s and seller_sku_adj=%(msku)s
    """
    with conn.cursor() as cursor:
        snapshots, daily = _trial_inputs(cursor, schemas, snapshot_date, biz_date, advice)
        decisions = []
        for row in advice:
            area, store, msku = row["country_category"], row["store"], row["msku"]
            key = _key(area, store, msku)
            if key not in snapshots:
                continue  # Excluded by clearance, manual hold or outside the candidate set.
            result = trial_decision(row, snapshots[key], daily.get(key, {}), biz_date)
            decisions.append(dict(result, snapshot=snapshot_date, area=area, store=store, msku=msku))
        if not decisions:
            return 0
        cursor.executemany(sql, decisions)
        return cursor.rowcount
