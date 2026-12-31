
insert into etl_datasync_test.pur_plan_prod_perf_salable_days_stat (
    sta_dt,
    country_category,
    seller_name_new,
    seller_sku_adj,
    r_180d_salable_days,
    r_90d_salable_days,
    r_30d_salable_days,
    r_14d_salable_days,
    r_7d_salable_days,
    r_3d_salable_days,
    sales_30,
    available_total,
    available_daily_sales_base,
    available_salable_days
)
with candidate_keys as (
    select
        country_category,
        seller_name_new,
        seller_sku_adj
    from etl_datasync_test.dashboard_product_performance_daily
    where dt_date between %(candidate_start_date)s and %(biz_date)s
      and trim(seller_sku_adj) not in ('', '-')
    group by country_category, seller_name_new, seller_sku_adj
),
inventory_current as (
    select
        country_category,
        seller_name_new,
        seller_sku_adj,
        sum(coalesce(available_total, 0)) as available_total
    from etl_datasync_test.dashboard_inventory_daily_snapshot
    where snapshot_date = %(snapshot_date)s
    group by country_category, seller_name_new, seller_sku_adj
)
select
    %(biz_date)s as sta_dt,
    s.country_category,
    s.seller_name_new,
    s.seller_sku_adj,
    coalesce(s.r_180d_salable_days, 0) as r_180d_salable_days,
    coalesce(s.r_90d_salable_days, 0) as r_90d_salable_days,
    coalesce(s.r_30d_salable_days, 0) as r_30d_salable_days,
    coalesce(s.r_14d_salable_days, 0) as r_14d_salable_days,
    coalesce(s.r_7d_salable_days, 0) as r_7d_salable_days,
    coalesce(s.r_3d_salable_days, 0) as r_3d_salable_days,
    coalesce(s.sales_30, 0) as sales_30,
    coalesce(i.available_total, 0) as available_total,
    coalesce(s.sales_30, 0) / nullif(s.r_30d_salable_days, 0) as available_daily_sales_base,
    case
        when coalesce(i.available_total, 0) = 0 then 0
        else coalesce(i.available_total, 0)
             / nullif(coalesce(s.sales_30, 0) / nullif(s.r_30d_salable_days, 0), 0)
    end as available_salable_days
from __PRODUCT_PERIODS__ s
inner join candidate_keys c
        on s.country_category = c.country_category
       and s.seller_name_new = c.seller_name_new
       and s.seller_sku_adj = c.seller_sku_adj
left join inventory_current i
       on s.country_category = i.country_category
      and s.seller_name_new = i.seller_name_new
      and s.seller_sku_adj = i.seller_sku_adj;
