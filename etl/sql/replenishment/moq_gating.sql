
update /*+ no_merge(g) */ etl_datasync_test.dashboard_pur_plan_replenish_data r
inner join (
select
    base.*,
    case
        when base.calculated_replenish_qty <= 0 then 'not_applicable'
        when supplier_moq is null or supplier_moq <= 0 then 'unconfigured'
        when calculated_replenish_qty < supplier_moq then 'below_minimum'
        else 'met'
    end as moq_status,
    case
        when base.calculated_replenish_qty > 0 and base.supplier_moq > 0
            then greatest(supplier_moq - calculated_replenish_qty, 0)
        else 0
    end as moq_shortfall_qty
from (
    select
        r.cur_date,
        r.country_category,
        r.seller_name_new,
        r.seller_sku_adj,
        m.supplier_moq,
        case
            when coalesce(r.history_recovery_flag, 0) = 1
             and coalesce(r.support_replenish_level_sort, 99) not in (1, 2, 3)
             and coalesce(r.replenish_block_reason, '') <> '被跟卖点不补货'
             and not (coalesce(r.asin_merge_flag, 0) = 1 and coalesce(r.replenish_qty, 0) = 0)
                then case when coalesce(r.max_cg_box_pcs, 0) > 0 then r.max_cg_box_pcs else 50 end
            else coalesce(r.replenish_qty, 0)
        end as calculated_replenish_qty,
        case
            when coalesce(r.history_recovery_flag, 0) = 1
             and coalesce(r.support_replenish_level_sort, 99) not in (1, 2, 3)
             and coalesce(r.replenish_block_reason, '') <> '被跟卖点不补货'
             and not (coalesce(r.asin_merge_flag, 0) = 1 and coalesce(r.replenish_qty, 0) = 0)
                then case when coalesce(r.max_cg_box_pcs, 0) > 0 then 1 else 0 end
            else coalesce(r.replenish_box_qty, 0)
        end as calculated_replenish_box_qty,
        case
            when coalesce(r.history_recovery_flag, 0) = 1
             and coalesce(r.support_replenish_level_sort, 99) not in (1, 2, 3)
             and coalesce(r.replenish_block_reason, '') <> '被跟卖点不补货'
             and not (coalesce(r.asin_merge_flag, 0) = 1 and coalesce(r.replenish_qty, 0) = 0)
                then (case when coalesce(r.max_cg_box_pcs, 0) > 0 then r.max_cg_box_pcs else 50 end)
                   * (coalesce(r.max_cg_price, 0) + coalesce(r.max_cg_transport_costs, 0))
            when r.replenish_qty > 0 then r.replenish_cost
            else coalesce(r.replenish_cost, 0)
        end as calculated_replenish_cost
    from etl_datasync_test.dashboard_pur_plan_replenish_data r
    left join etl_datasync_test.dashboard_replenishment_supplier_moq_sync m
           on m.snapshot_date = r.cur_date
          and m.sku = r.max_sku
          and binary m.sku = binary r.max_sku
    where r.cur_date = %(snapshot_date)s
) base
) g
        on g.cur_date = r.cur_date
       and g.country_category = r.country_category
       and g.seller_name_new = r.seller_name_new
       and g.seller_sku_adj = r.seller_sku_adj
set r.supplier_moq = g.supplier_moq,
    r.moq_status = g.moq_status,
    r.calculated_replenish_qty = g.calculated_replenish_qty,
    r.calculated_replenish_box_qty = g.calculated_replenish_box_qty,
    r.calculated_replenish_cost = g.calculated_replenish_cost,
    r.executable_replenish_qty = case when g.moq_status = 'below_minimum' then 0 else g.calculated_replenish_qty end,
    r.executable_replenish_box_qty = case when g.moq_status = 'below_minimum' then 0 else g.calculated_replenish_box_qty end,
    r.executable_replenish_cost = case when g.moq_status = 'below_minimum' then 0 else g.calculated_replenish_cost end,
    r.moq_shortfall_qty = g.moq_shortfall_qty
where r.cur_date = %(snapshot_date)s;
