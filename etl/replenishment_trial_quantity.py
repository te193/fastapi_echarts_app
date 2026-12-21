"""Apply the upstream 302 advice only to actual inventory demand."""

from etl.replenishment_advance import schema_name


TRIAL_ADVICE_SQL = """
select s.country_category, s.store, s.msku, a.stage_id, a.stage_name,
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


def apply_fixed_trial_quantities(conn, schemas, snapshot_date, advice):
    if not advice:
        return 0
    schema = schema_name(schemas.target_schema)
    sql = f"""
        update `{schema}`.dashboard_pur_plan_replenish_data r
        left join `{schema}`.dashboard_replenishment_disabled_store_sync disabled
          on disabled.seller_name_new = r.seller_name_new
        join (select %s as qty) a
        set r.history_recovery_flag = 0,
            r.replenish_block_reason = case
                when disabled.seller_name_new is not null then '禁补店铺'
                when a.qty = 0 then coalesce(nullif(r.replenish_block_reason, ''), %s)
                else r.replenish_block_reason end,
            r.trial_fixed_replenish_qty = case
                when r.replenish_qty > 0 and r.support_replenish_level_sort in (1, 2, 3)
                 and disabled.seller_name_new is null and a.qty > 0 then a.qty end
        where r.cur_date = %s and r.country_category = %s
          and r.seller_name_new = %s and r.seller_sku_adj = %s
    """
    # Use the saved decision in a separate update: MySQL multi-table SET order is undefined.
    apply_sql = f"""
        update `{schema}`.dashboard_pur_plan_replenish_data
        set replenish_qty = coalesce(trial_fixed_replenish_qty, 0),
            replenish_box_qty = case when max_cg_box_pcs > 0
                then ceil(coalesce(trial_fixed_replenish_qty, 0) / max_cg_box_pcs) else 0 end,
            replenish_cost = coalesce(trial_fixed_replenish_qty, 0) *
                (coalesce(max_cg_price, 0) + coalesce(max_cg_transport_costs, 0))
        where cur_date = %s and country_category = %s
          and seller_name_new = %s and seller_sku_adj = %s
    """
    decisions = []
    for row in advice:
        reason = "新品采购建议待核" if row["stage_id"] not in (1, 2, 3) else "新品期无有效采购建议"
        decisions.append((fixed_trial_quantity(row), reason, snapshot_date,
                          row["country_category"], row["store"], row["msku"]))
    with conn.cursor() as cursor:
        cursor.executemany(sql, decisions)
        cursor.executemany(apply_sql, [decision[2:] for decision in decisions])
        return cursor.rowcount
