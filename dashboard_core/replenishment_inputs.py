"""Shared live purchase checks and dated trial evidence."""

SELECT_DISABLED_STORE_SYNC_SQL = """
select distinct lower(trim(`店铺名`)) as seller_name_new, trim(`国家类别`) as country_category
from opt_db.store_brand_relation
where trim(coalesce(`是否补货`, '')) = '否'
  and trim(coalesce(`店铺名`, '')) <> ''
  and trim(coalesce(`国家类别`, '')) <> ''
"""

SELECT_CLEARANCE_SYNC_SQL = """
select distinct trim(msku) as msku, lower(trim(store)) as store
from dws_datasync.dws_product_clearance_list
where trim(coalesce(msku, '')) <> ''
  and trim(coalesce(store, '')) <> ''
"""

TRIAL_ADVICE_SQL = """
select s.country_category, s.store, s.msku, a.stage_id, a.stage_name, a.first_sellable_date,
       a.prerequisite_met, a.recommended_purchase_qty, a.purchase_status, a.reason,
       (a.data_date is not null) as advice_matched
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


def load_trial_advice(source_conn, biz_date, *, require_coverage=False):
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
    missing = 0
    for row in rows:
        key = tuple(str(row[k] or "").strip().casefold() for k in ("country_category", "store", "msku"))
        if not all(key) or key in seen:
            raise ValueError(f"{biz_date} 新品采购建议的销售链接缺失或重复")
        seen.add(key)
        # A valid advice row can have no quantity. Check the join, not its recommendation.
        if not row.pop("advice_matched", None):
            missing += 1
    if require_coverage and missing:
        raise ValueError(f"{biz_date} 共有 {len(rows)} 条 302 销售链接，缺少 {missing} 条新品采购建议，停止发布")
    return rows
