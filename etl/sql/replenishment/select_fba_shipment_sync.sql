
select
    country_category,
    seller_name_new,
    msku,
    min_receiving_time,
    max_receiving_time,
    receiving_cnt,
    days_since_launch,
    days_latest_delivery,
    since_launch_range,
    delivery_time_range
from (
    select
        b.*,
        datediff(current_date, min_receiving_time) as days_since_launch,
        datediff(current_date, max_receiving_time) as days_latest_delivery,
        case
            when datediff(current_date, min_receiving_time) between 0 and 30 then '<=30天'
            when datediff(current_date, min_receiving_time) between 31 and 90 then '<=90天'
            when datediff(current_date, min_receiving_time) between 91 and 180 then '<=180'
            when datediff(current_date, min_receiving_time) > 180 then '>180天'
        end as since_launch_range,
        case
            when datediff(current_date, max_receiving_time) between 0 and 7 then '0-7天'
            when datediff(current_date, max_receiving_time) between 8 and 14 then '8-14天'
            when datediff(current_date, max_receiving_time) between 15 and 30 then '15-30天'
            when datediff(current_date, max_receiving_time) >= 30 then '>=30天'
        end as delivery_time_range
    from (
        select
            msku,
            seller_name_new,
            country_category,
            min(str_to_date(receiving_time, '%%Y-%%m-%%d %%H:%%i:%%s')) as min_receiving_time,
            max(str_to_date(receiving_time, '%%Y-%%m-%%d %%H:%%i:%%s')) as max_receiving_time,
            max(receiving_cnt) as receiving_cnt
        from (
            select
                f.country_category,
                f.store_name,
                f.seller_name_new,
                f.msku,
                case
                    when f.receiving_time = '' then null
                    else f.receiving_time
                end as receiving_time,
                r.receiving_cnt
            from etl_datasync.etl_dispose_lx_fba_shipment as f
            left join (
                select
                    msku,
                    store_name,
                    count(*) as receiving_cnt
                from etl_datasync.etl_dispose_lx_fba_shipment
                where receiving_time is not null
                  and quantity_shipped <> 0
                group by msku, store_name
            ) as r
              on f.msku = r.msku
             and f.store_name = r.store_name
            where f.receiving_time is not null
              and f.quantity_received <> 0
        ) as a
        group by msku, seller_name_new, country_category
    ) as b
) as shipment_basic
where msku is not null
  and msku <> ''
  and seller_name_new is not null
  and country_category is not null
