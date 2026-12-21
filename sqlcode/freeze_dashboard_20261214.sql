-- Run once in the local dashboard DB before deploying the 2026-12-14 freeze.
-- The shared performance ETL rewrites past days. Keep just the columns used by
-- price review, ad budget and return goods. Never replace a published copy.
create table dashboard_frozen_performance_20261214 as
select dt_date, country_category, country, seller_name_new, seller_sku_adj,
       sales_qty, sales_amount, order_gross_profit, ranking, afn_fulfillable_quantity,
       ad_spend, ad_sales, ad_orders, ad_clicks, ad_impressions, sessions_total
from dashboard_product_performance_daily
where dt_date < '2026-12-14';

alter table dashboard_frozen_performance_20261214
  add index idx_day (dt_date),
  add index idx_item (seller_name_new, seller_sku_adj, dt_date);

create table dashboard_frozen_products_20261214 as
select country_category, seller_name_new, seller_sku_adj,
       max(max_local_name) as product_name, max(max_asin) as asin,
       max(max_brand_name) as product_brand, max(new_old_product) as replenishment_product_type
from dashboard_pur_plan_replenish_data
where cur_date = '2026-12-14'
group by country_category, seller_name_new, seller_sku_adj;

alter table dashboard_frozen_products_20261214
  add index idx_product (country_category, seller_name_new, seller_sku_adj);
