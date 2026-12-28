
with order_base as (
    select
        create_time,
        country,
        amazon_order_id,
        cast(
            case
                when locate('-', seller_name) > 0
                    then left(seller_name, locate('-', seller_name) - 1)
                else seller_name
            end as char(100)
        ) as seller_name_new,
        cast(
            if(
                length(substring_index(seller_sku, ',', 1)) > 16,
                replace(
                    substring_index(substring_index(seller_sku, ',', 1), '-', 1),
                    'amzn.gr.',
                    ''
                ),
                substring_index(seller_sku, ',', 1)
            ) as char(100)
        ) as seller_sku_adj,
        cast(
            case
                when country = '英国' then '英国站'
                when country in ('美国', '加拿大', '巴西', '墨西哥') then '北美站'
                else '欧洲站'
            end as char(20)
        ) as country_category,
        sales_price_amount,
        profit
    from dwd_datasync.lx_sales_mws_orders_detail
    where create_time >= date_sub(%(biz_date)s, interval 90 day)
      and create_time < date_add(%(biz_date)s, interval 1 day)
      and nullif(seller_name, '') is not null
      and nullif(seller_sku, '') is not null
      and nullif(country, '') is not null
),
recent_five_ranked as (
    select /*+ NO_MERGE(order_base) */
        order_base.*,
        row_number() over (
            partition by seller_name_new, seller_sku_adj, country_category, country
            order by create_time desc, amazon_order_id desc
        ) as rn_5
    from order_base
),
country_metrics as (
    select
        seller_name_new,
        seller_sku_adj,
        country_category,
        country,
        count(*) as order_cnt_5,
        sum(sales_price_amount) as sales_price_amount_5,
        sum(profit) as profit_5,
        sum(profit) / sum(sales_price_amount) as profit_rate_5
    from recent_five_ranked
    where rn_5 <= 5
    group by seller_name_new, seller_sku_adj, country_category, country
    having count(*) = 5
       and sum(sales_price_amount) <> 0
),
selected_country as (
    select
        seller_name_new,
        seller_sku_adj,
        country_category,
        country as best_country
    from (
        select
            country_metrics.*,
            row_number() over (
                partition by seller_name_new, seller_sku_adj, country_category
                order by profit_rate_5 desc, sales_price_amount_5 desc, profit_5 desc, country
            ) as country_rank
        from country_metrics
    ) ranked_countries
    where country_rank = 1
),
recent_twenty_ranked as (
    select /*+ NO_MERGE(order_base) */
        order_base.*,
        selected_country.best_country,
        row_number() over (
            partition by order_base.seller_name_new, order_base.seller_sku_adj,
                         order_base.country_category
            order by order_base.create_time desc, order_base.amazon_order_id desc
        ) as rn_20
    from order_base
    inner join selected_country
            on order_base.seller_name_new = selected_country.seller_name_new
           and order_base.seller_sku_adj = selected_country.seller_sku_adj
           and order_base.country_category = selected_country.country_category
           and order_base.country = selected_country.best_country
)
select
    seller_name_new,
    seller_sku_adj,
    country_category,
    best_country,
    count(*) as order_cnt_20,
    round(sum(profit) / sum(sales_price_amount), 2) as final_profit_rate
from recent_twenty_ranked
where rn_20 <= 20
group by seller_name_new, seller_sku_adj, country_category, best_country
having sum(sales_price_amount) <> 0
