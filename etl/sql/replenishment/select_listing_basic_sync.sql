
select
    country_category,
    seller_name_new,
    seller_sku,
    case
        when max(max_brand_name) regexp '2027|2026|2025' then '新品'
        else '老品'
    end as new_old_product,
    max(max_fnsku) as max_fnsku,
    max(max_asin) as max_asin,
    max(max_sku) as max_sku,
    group_concat(distinct concat(marketplace, ':', status) separator ',') as marketplace_status,
    group_concat(distinct seller_name separator ',') as seller_name_concat,
    max(onsale_sites) as onsale_sites,
    max(unsale_sites) as unsale_sites,
    case
        when max(onsale_sites) = 0 then '停售中'
        else '在售中'
    end as sales_status,
    group_concat(
        distinct case
            when nullif(global_tags, '') is not null then concat(marketplace, ':', global_tags)
            else null
        end
        order by marketplace
        separator ' | '
    ) as global_tags,
    '汇总' as marketplace_concat,
    case
        when country_category = '北美站' then concat(max(seller_name_ue), '-US')
        when country_category = '英国站' then concat(max(seller_name_ue), '-UK')
        else coalesce(max(inventory_seller_name_copy), concat(max(seller_name_ue), '-DE'))
    end as seller_name_copy,
    max(seller_name_ue) as seller_name_ue,
    max(principal) as principal,
    max(sales_team_1) as sales_team_1,
    max(max_local_name) as max_local_name,
    max(max_brand_name) as max_brand_name,
    max(max_cg_box_pcs) as max_cg_box_pcs,
    max(max_cg_delivery) as max_cg_delivery,
    max(max_cg_price) as max_cg_price,
    max(max_cg_transport_costs) as max_cg_transport_costs
from (
    select
        sml.seller_sku,
        sml.fnsku as max_fnsku,
        sml.asin as max_asin,
        sml.local_sku as max_sku,
        sml.marketplace,
        sml.status,
        sml.global_tags,
        sml.seller_name,
        count(case when sml.status = '在售' then 1 end)
            over (partition by sml.country_category, sml.seller_name_new, sml.seller_sku) as onsale_sites,
        count(case when sml.status = '停售' then 1 end)
            over (partition by sml.country_category, sml.seller_name_new, sml.seller_sku) as unsale_sites,
        sml.seller_name_ue,
        sml.seller_name_new,
        sml.country_category,
        sml.principal,
        sml.sales_team_1,
        inv_store.inventory_seller_name_copy,
        max(sml.local_name)
            over (partition by sml.country_category, sml.seller_name_new, sml.seller_sku) as max_local_name,
        max(plpi.brand_name)
            over (partition by sml.country_category, sml.seller_name_new, sml.seller_sku) as max_brand_name,
        max(plpi.cg_box_pcs)
            over (partition by sml.country_category, sml.seller_name_new, sml.seller_sku) as max_cg_box_pcs,
        max(lead_info.cg_delivery)
            over (partition by sml.country_category, sml.seller_name_new, sml.seller_sku) as max_cg_delivery,
        max(plpi.cg_price)
            over (partition by sml.country_category, sml.seller_name_new, sml.seller_sku) as max_cg_price,
        max(plpi.cg_transport_costs)
            over (partition by sml.country_category, sml.seller_name_new, sml.seller_sku) as max_cg_transport_costs
    from (
        select
            seller_sku,
            fnsku,
            asin,
            local_sku,
            local_name,
            marketplace,
            status,
            global_tags,
            seller_name,
            seller_name_ue,
            seller_name_new,
            country_category,
            principal,
            sales_team_1
        from etl_datasync.etl_dispose_lx_sales_mws_listing
        union all
        select
            raw.seller_sku,
            raw.fnsku,
            raw.asin,
            raw.local_sku,
            null as local_name,
            raw.marketplace,
            raw.status,
            raw.global_tags,
            raw.seller_name,
            substring_index(raw.seller_name, '-', 1) as seller_name_ue,
            substring_index(raw.seller_name, '-', 1) as seller_name_new,
            case
                when upper(raw.marketplace) in ('US', 'CA', 'MX', 'BR')
                  or raw.marketplace in ('美国', '加拿大', '巴西', '墨西哥') then '北美站'
                when upper(raw.marketplace) in ('UK', 'GB')
                  or raw.marketplace = '英国' then '英国站'
                else '欧洲站'
            end as country_category,
            null as principal,
            null as sales_team_1
        from dwd_datasync.lx_sales_mws_listing raw
        where trim(raw.seller_sku) not in ('', '-')
          and raw.asin is not null
          and raw.asin <> ''
    ) as sml
    left join etl_datasync.etl_dispose_lx_product_local_product_info as plpi
           on sml.seller_sku = plpi.seller_sku
          and sml.marketplace = plpi.country
          and sml.seller_name_new = plpi.seller_name_new
    left join dwd_datasync.lx_product_local_product_info as lead_info
           on binary sml.local_sku = binary lead_info.sku
    left join (
        select
            sku,
            msku,
            substring_index(store_name, '-', 1) as seller_name_new,
            substring_index(
                group_concat(
                    distinct store_name
                    order by
                        case when upper(substring_index(store_name, '-', -1)) = 'DE' then 0 else 1 end,
                        store_name
                    separator ','
                ),
                ',',
                1
            ) as inventory_seller_name_copy
        from (
            select distinct sku, msku, store_name
            from dwd_datasync.lx_storage_inventory_details
            where nullif(sku, '') is not null
              and nullif(msku, '') is not null
              and nullif(store_name, '') is not null
        ) inventory_links
        group by sku, msku, substring_index(store_name, '-', 1)
    ) inv_store
           on inv_store.sku = sml.local_sku
          and inv_store.msku = sml.seller_sku
          and inv_store.seller_name_new = sml.seller_name_new
) listing_basic
group by country_category, seller_name_new, seller_sku
