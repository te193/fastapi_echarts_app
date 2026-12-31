select
    p.country_category,
    p.seller_name_new,
    p.seller_sku_adj,
    count(distinct case when p.dt_date >= date_sub(%(biz_date)s, interval 179 day)
                           and p.afn_fulfillable_quantity > 0 then p.dt_date end) as r_180d_salable_days,
    count(distinct case when p.dt_date >= date_sub(%(biz_date)s, interval 89 day)
                           and p.afn_fulfillable_quantity > 0 then p.dt_date end) as r_90d_salable_days,
    count(distinct case when p.dt_date >= date_sub(%(biz_date)s, interval 29 day)
                           and p.afn_fulfillable_quantity > 0 then p.dt_date end) as r_30d_salable_days,
    count(distinct case when p.dt_date >= date_sub(%(biz_date)s, interval 13 day)
                           and p.afn_fulfillable_quantity > 0 then p.dt_date end) as r_14d_salable_days,
    count(distinct case when p.dt_date >= date_sub(%(biz_date)s, interval 6 day)
                           and p.afn_fulfillable_quantity > 0 then p.dt_date end) as r_7d_salable_days,
    count(distinct case when p.dt_date >= date_sub(%(biz_date)s, interval 2 day)
                           and p.afn_fulfillable_quantity > 0 then p.dt_date end) as r_3d_salable_days,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 179 day) then coalesce(p.sales_qty, 0) else 0 end) as sales_180,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 89 day) then coalesce(p.sales_qty, 0) else 0 end) as sales_90,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 29 day) then coalesce(p.sales_qty, 0) else 0 end) as sales_30,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 13 day) then coalesce(p.sales_qty, 0) else 0 end) as sales_14,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 6 day) then coalesce(p.sales_qty, 0) else 0 end) as sales_7,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 2 day) then coalesce(p.sales_qty, 0) else 0 end) as sales_3,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 179 day) then coalesce(p.sales_amount, 0) else 0 end) as amount_180,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 89 day) then coalesce(p.sales_amount, 0) else 0 end) as amount_90,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 29 day) then coalesce(p.sales_amount, 0) else 0 end) as amount_30,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 13 day) then coalesce(p.sales_amount, 0) else 0 end) as amount_14,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 6 day) then coalesce(p.sales_amount, 0) else 0 end) as amount_7,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 2 day) then coalesce(p.sales_amount, 0) else 0 end) as amount_3,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 179 day) then coalesce(p.order_gross_profit, 0) else 0 end) as pprofit_180,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 89 day) then coalesce(p.order_gross_profit, 0) else 0 end) as pprofit_90,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 29 day) then coalesce(p.order_gross_profit, 0) else 0 end) as pprofit_30,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 13 day) then coalesce(p.order_gross_profit, 0) else 0 end) as pprofit_14,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 6 day) then coalesce(p.order_gross_profit, 0) else 0 end) as pprofit_7,
    sum(case when p.dt_date >= date_sub(%(biz_date)s, interval 2 day) then coalesce(p.order_gross_profit, 0) else 0 end) as pprofit_3
from etl_datasync_test.dashboard_product_performance_daily p
where p.dt_date between %(product_start_date)s and %(biz_date)s
group by p.country_category, p.seller_name_new, p.seller_sku_adj
