
insert into etl_datasync_test.dashboard_replenishment_country_metrics (
    snapshot_date,
    period_days,
    period_start,
    period_end,
    country_category,
    country,
    seller_name_new,
    seller_sku_adj,
    local_sku_list,
    listing_price,
    sales_qty,
    natural_daily_sales,
    salable_days,
    salable_daily_sales,
    sales_amount,
    order_gross_profit,
    order_gross_margin,
    avg_ranking,
    best_ranking,
    worst_ranking,
    sessions_total,
    conversion_rate,
    ad_spend,
    ad_orders,
    ad_sales,
    ad_clicks,
    ad_impressions,
    acos,
    ctr,
    created_at,
    updated_at
)
select
    %(snapshot_date)s as snapshot_date,
    period_def.period_days,
    date_sub(%(biz_date)s, interval period_def.period_days - 1 day) as period_start,
    %(biz_date)s as period_end,
    p.country_category,
    coalesce(nullif(p.country, ''), '-') as country,
    p.seller_name_new,
    p.seller_sku_adj,
    group_concat(distinct nullif(p.local_sku, '') order by nullif(p.local_sku, '') separator ',') as local_sku_list,
    null as listing_price,
    sum(coalesce(p.sales_qty, 0)) as sales_qty,
    sum(coalesce(p.sales_qty, 0)) / period_def.period_days as natural_daily_sales,
    sum(case when coalesce(p.afn_fulfillable_quantity, 0) > 0 then 1 else 0 end) as salable_days,
    sum(coalesce(p.sales_qty, 0))
        / nullif(sum(case when coalesce(p.afn_fulfillable_quantity, 0) > 0 then 1 else 0 end), 0) as salable_daily_sales,
    sum(coalesce(p.sales_amount, 0)) as sales_amount,
    sum(coalesce(p.order_gross_profit, 0)) as order_gross_profit,
    sum(coalesce(p.order_gross_profit, 0)) / nullif(sum(coalesce(p.sales_amount, 0)), 0) as order_gross_margin,
    avg(case when p.dt_date = %(biz_date)s then nullif(p.ranking, 0) end) as avg_ranking,
    min(nullif(p.ranking, 0)) as best_ranking,
    max(nullif(p.ranking, 0)) as worst_ranking,
    sum(coalesce(p.sessions_total, 0)) as sessions_total,
    sum(coalesce(p.sales_qty, 0)) / nullif(sum(coalesce(p.sessions_total, 0)), 0) as conversion_rate,
    sum(coalesce(p.ad_spend, 0)) as ad_spend,
    sum(coalesce(p.ad_orders, 0)) as ad_orders,
    sum(coalesce(p.ad_sales, 0)) as ad_sales,
    sum(coalesce(p.ad_clicks, 0)) as ad_clicks,
    sum(coalesce(p.ad_impressions, 0)) as ad_impressions,
    sum(coalesce(p.ad_spend, 0)) / nullif(sum(coalesce(p.ad_sales, 0)), 0) as acos,
    sum(coalesce(p.ad_clicks, 0)) / nullif(sum(coalesce(p.ad_impressions, 0)), 0) as ctr,
    now(),
    now()
from (
    select 7 as period_days
    union all select 14
    union all select 30
    union all select 90
    union all select 180
) period_def
inner join etl_datasync_test.dashboard_product_performance_daily p
        on p.dt_date between date_sub(%(biz_date)s, interval period_def.period_days - 1 day)
                         and %(biz_date)s
inner join etl_datasync_test.dashboard_pur_plan_replenish_data r
        on r.cur_date = %(snapshot_date)s
       and r.country_category = p.country_category
       and r.seller_name_new = p.seller_name_new
       and r.seller_sku_adj = p.seller_sku_adj
where period_def.period_days in (7, 14, 30, 90, 180)
group by
    period_def.period_days,
    p.country_category,
    coalesce(nullif(p.country, ''), '-'),
    p.seller_name_new,
    p.seller_sku_adj
