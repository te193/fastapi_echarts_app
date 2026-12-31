from __future__ import annotations

import argparse
import json
import os
import re
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from dashboard_core.daily_plan import REPLENISHMENT_UNITS
from dashboard_core.database import (
    CONFIG_ENV_MAP, SCHEMA_ENV_MAP, apply_database_ini_env, is_real_config_value,
)
from dashboard_core.replenishment_inputs import SELECT_CLEARANCE_SYNC_SQL, SELECT_DISABLED_STORE_SYNC_SQL
from etl.replenishment_queries import (
    BUILD_COUNTRY_METRICS_SQL, CREATE_COUNTRY_LISTING_PRICE_SQL, CREATE_REPLENISHMENT_RESULT_SQL,
    DELETE_COUNTRY_METRICS_SQL, DROP_COUNTRY_LISTING_PRICE_SQL, INSERT_COUNTRY_LISTING_PRICE_SQL,
    CREATE_PERIODS_SQL, PERIODS_TABLE, PREPARED_RESULT_SQL, PREPARED_SALABLE_SQL,
    INSERT_SALABLE_DAYS_SQL, MOQ_GATING_SQL, REPLENISHMENT_RESULT_SQL, SELECT_FBA_SHIPMENT_SYNC_SQL,
    SELECT_LISTING_BASIC_SYNC_SQL, SELECT_ORDER_PROFIT_SOURCE_SYNC_SQL, UPDATE_COUNTRY_METRICS_LISTING_PRICE_SQL,
)
from etl.replenishment_manual_holds import manual_hold_condition
from etl.replenishment_trial_quantity import apply_fixed_trial_quantities, load_trial_advice
from etl.replenishment_oversea_inventory import CREATE_SQL as CREATE_OVERSEA_SQL, sync_oversea_inventory
from etl.replenishment_publication import (
    CREATE_PUBLICATION_SQL, CREATE_TRIAL_EVIDENCE_SQL, record_publication,
)

from etl.dashboard_daily_update import (
    CREATE_LOG_TABLE_SQL,
    CREATE_SCHEMA_SQL,
    SchemaConfig,
    SourceLoadStep,
    assert_source_select_only,
    build_schema_config,
    build_target_insert_sql,
    connect_source,
    connect_target,
    execute_source_load_step,
    ensure_product_daily_replenishment_index,
    log_task,
    parse_day,
    render_sql,
)
from etl.replenishment_timing import observe_sql, set_unit
from etl.replenishment_sales_spike import (
    SpikeConfigurationError,
    refresh_replenishment_sales_spike_flags,
)


DEFAULT_CANDIDATE_DAYS = 1
DEFAULT_STEP_ORDER = [
    "listing_basic_sync",
    "self_asin_sync",
    "disabled_store_sync",
    "clearance_list_sync",
    "fba_shipment_sync",
    "order_profit_source_sync",
    "supplier_moq_sync",
    "check_daily_snapshots",
    "salable_days_stat",
    "oversea_inventory_sync",
    "replenishment_result",
    "moq_gating",
    "country_metrics",
]

REPLENISHMENT_WORK_TABLES = {
    "tmp_pur_plan_candidate_keys": "etl_datasync_test.dashboard_replenishment_work_candidate_keys_v3",
    "tmp_pur_plan_candidate_asins": "etl_datasync_test.dashboard_replenishment_work_candidate_asins_v3",
    "tmp_pur_plan_follow_listing_asins": "etl_datasync_test.dashboard_replenishment_work_follow_listing_asins_v3",
    "tmp_prod_perf_sku_asin_metrics": "etl_datasync_test.dashboard_replenishment_work_sku_asin_metrics_v3",
    "tmp_prod_perf_sku_metrics": "etl_datasync_test.dashboard_replenishment_work_sku_metrics_v3",
    "tmp_asin_origin_sales_fallback": "etl_datasync_test.dashboard_replenishment_work_asin_origin_sales_fallback_v3",
    "tmp_prod_perf_follow_origin": "etl_datasync_test.dashboard_replenishment_work_follow_origin_v3",
    "tmp_prod_perf_sku_follow_metrics": "etl_datasync_test.dashboard_replenishment_work_sku_follow_metrics_v3",
    "tmp_followed_origin_links": "etl_datasync_test.dashboard_replenishment_work_followed_origin_links_v3",
    "tmp_pur_plan_fba_current": "etl_datasync_test.dashboard_replenishment_work_fba_current_v3",
    "tmp_pur_plan_replenish_sug_current": "etl_datasync_test.dashboard_replenishment_work_restock_current_v3",
    "tmp_pur_plan_future_history_stat": "etl_datasync_test.dashboard_replenishment_work_future_history_stat_v3",
    "tmp_pur_plan_prev_history_stat": "etl_datasync_test.dashboard_replenishment_work_prev_history_stat_v3",
    "tmp_pur_plan_sales_change_rate": "etl_datasync_test.dashboard_replenishment_work_sales_change_rate_v3",
    "tmp_pur_plan_support_metric_base": "etl_datasync_test.dashboard_replenishment_work_support_metric_base_v3",
    "tmp_pur_plan_support_calc_base": "etl_datasync_test.dashboard_replenishment_work_support_calc_base_v3",
    "tmp_pur_plan_support_layer_all": "etl_datasync_test.dashboard_replenishment_work_support_layer_all_v3",
    "tmp_pur_plan_replenish_calc": "etl_datasync_test.dashboard_replenishment_work_replenish_calc_v3",
    "tmp_asin_merge_group_daily_base": "etl_datasync_test.dashboard_replenishment_work_asin_merge_group_daily_base_v1",
    "tmp_asin_merge_group_daily_parts": "etl_datasync_test.dashboard_replenishment_work_asin_merge_group_daily_parts_v1",
    "tmp_asin_merge_groups": "etl_datasync_test.dashboard_replenishment_work_asin_merge_groups_v3",
    "tmp_asin_merge_latest_performance": "etl_datasync_test.dashboard_replenishment_work_asin_latest_performance_v1",
    "tmp_asin_merge_targets": "etl_datasync_test.dashboard_replenishment_work_asin_merge_targets_v3",
    "tmp_asin_merge_assignments": "etl_datasync_test.dashboard_replenishment_work_asin_merge_assignments_v3",
    "tmp_asin_merge_purchase_fields": "etl_datasync_test.dashboard_replenishment_work_asin_merge_purchase_fields_v3",
    "tmp_replenishment_country_listing_price": "etl_datasync_test.dashboard_replenishment_work_country_listing_price_v3",
    "tmp_replenishment_moq_gate": "etl_datasync_test.dashboard_replenishment_work_moq_gate_v1",
}

# CTAS work tables lose their indexes whenever they are rebuilt. Keep these
# nonunique access paths alongside the logical names so schema remapping also
# applies to isolated runs. Columns/collations and all calculation SQL stay intact.
REPLENISHMENT_WORK_INDEXES = {
    "tmp_pur_plan_replenish_calc": (
        ("idx_replenish_identity", ("country_category", "seller_name_new", "seller_sku_adj")),
        ("idx_replenish_asin", ("country_category", "max_asin")),
    ),
    "tmp_asin_merge_groups": (
        ("idx_replenish_asin", ("country_category", "max_asin")),
    ),
    "tmp_asin_merge_latest_performance": (
        ("idx_replenish_identity", ("country_category", "seller_name_new", "seller_sku_adj")),
    ),
    "tmp_asin_merge_purchase_fields": (
        ("idx_replenish_asin", ("country_category", "max_asin")),
    ),
}


@dataclass(frozen=True)
class ReplenishmentStep:
    name: str
    statements: tuple[str, ...]


CREATE_SALABLE_DAYS_STAT_SQL = """
create table if not exists etl_datasync_test.pur_plan_prod_perf_salable_days_stat (
    sta_dt date not null,
    country_category varchar(64) not null,
    seller_name_new varchar(128) not null,
    seller_sku_adj varchar(128) not null,
    r_180d_salable_days int not null default 0,
    r_90d_salable_days int not null default 0,
    r_30d_salable_days int not null default 0,
    r_14d_salable_days int not null default 0,
    r_7d_salable_days int not null default 0,
    r_3d_salable_days int not null default 0,
    sales_30 decimal(18,4) not null default 0,
    available_total decimal(18,4) not null default 0,
    available_daily_sales_base decimal(18,6) null,
    available_salable_days decimal(18,6) null,
    created_at datetime not null default current_timestamp,
    updated_at datetime not null default current_timestamp on update current_timestamp,
    primary key (sta_dt, country_category, seller_name_new, seller_sku_adj),
    key idx_salable_lookup (country_category, seller_name_new, seller_sku_adj),
    key idx_salable_days (sta_dt, available_salable_days)
) engine=InnoDB default charset=utf8mb4;
"""

CREATE_HISTORY_DAILY_SYNC_SQL = """
create table if not exists etl_datasync_test.dashboard_replenishment_history_daily_sync (
    dt_date date not null,
    country_category varchar(64) not null,
    seller_name_new varchar(128) not null,
    seller_sku_adj varchar(128) not null,
    day_volume decimal(18,4) not null default 0,
    afn_fulfillable_quantity decimal(18,4) not null default 0,
    synced_at datetime not null default current_timestamp,
    primary key (dt_date, country_category, seller_name_new, seller_sku_adj),
    key idx_repl_hist_lookup (country_category, seller_name_new, seller_sku_adj, dt_date)
) engine=InnoDB default charset=utf8mb4;
"""

CREATE_SELF_ASIN_SYNC_SQL = """
create table if not exists etl_datasync_test.dashboard_replenishment_self_asin_sync (
    seller_name_new varchar(128) not null,
    seller_brand varchar(128) not null,
    asin varchar(64) not null,
    synced_at datetime not null default current_timestamp,
    primary key (seller_name_new, seller_brand, asin),
    key idx_repl_self_asin_lookup (asin, seller_name_new)
) engine=InnoDB default charset=utf8mb4;
"""

CREATE_DISABLED_STORE_SYNC_SQL = """
create table if not exists etl_datasync_test.dashboard_replenishment_disabled_store_sync (
    seller_name_new varchar(128) not null,
    country_category varchar(64) not null,
    synced_at datetime not null default current_timestamp,
    primary key (seller_name_new, country_category)
) engine=InnoDB default charset=utf8mb4;
"""

CREATE_CLEARANCE_SYNC_SQL = """
create table if not exists etl_datasync_test.dashboard_replenishment_clearance_sync (
    msku varchar(500) not null,
    store varchar(100) not null,
    synced_at datetime not null default current_timestamp,
    primary key (msku, store)
) engine=InnoDB default charset=utf8mb4;
"""

CREATE_CLEARANCE_AUDIT_SQL = """
create table if not exists etl_datasync_test.dashboard_replenishment_clearance_audit (
    snapshot_date date not null,
    country_category varchar(64) not null,
    seller_name_new varchar(128) not null,
    seller_sku_adj varchar(128) not null,
    reference_qty decimal(18,4) not null,
    primary key (snapshot_date, country_category, seller_name_new, seller_sku_adj)
) engine=InnoDB default charset=utf8mb4;
"""

CREATE_LISTING_BASIC_SYNC_SQL = """
create table if not exists etl_datasync_test.dashboard_replenishment_listing_basic_sync (
    country_category varchar(64) not null,
    seller_name_new varchar(128) not null,
    seller_sku varchar(128) not null,
    new_old_product varchar(64) null,
    max_fnsku varchar(128) null,
    max_asin varchar(64) null,
    max_sku varchar(128) null,
    marketplace_status text null,
    seller_name_concat text null,
    onsale_sites text null,
    unsale_sites text null,
    sales_status varchar(64) null,
    marketplace_concat varchar(128) null,
    global_tags text null,
    seller_name_copy varchar(255) null,
    seller_name_ue varchar(128) null,
    principal varchar(128) null,
    sales_team_1 varchar(128) null,
    max_local_name varchar(512) null,
    max_brand_name varchar(255) null,
    max_cg_box_pcs decimal(18,4) null,
    max_cg_delivery decimal(10,2) null,
    max_cg_price decimal(18,4) null,
    max_cg_transport_costs decimal(18,4) null,
    synced_at datetime not null default current_timestamp,
    primary key (country_category, seller_name_new, seller_sku),
    key idx_repl_listing_sku (seller_sku),
    key idx_repl_listing_asin (country_category, max_asin),
    key idx_repl_listing_owner (principal, sales_team_1)
) engine=InnoDB default charset=utf8mb4;
"""

CREATE_FBA_SHIPMENT_SYNC_SQL = """
create table if not exists etl_datasync_test.dashboard_replenishment_fba_shipment_sync (
    country_category varchar(64) not null,
    seller_name_new varchar(128) not null,
    msku varchar(128) not null,
    min_receiving_time datetime null,
    max_receiving_time datetime null,
    receiving_cnt int null,
    days_since_launch int null,
    days_latest_delivery int null,
    since_launch_range varchar(128) null,
    delivery_time_range varchar(128) null,
    synced_at datetime not null default current_timestamp,
    primary key (country_category, seller_name_new, msku),
    key idx_repl_fba_ship_msku (msku)
) engine=InnoDB default charset=utf8mb4;
"""

CREATE_ORDER_PROFIT_SOURCE_SYNC_SQL = """
create table if not exists etl_datasync_test.dashboard_replenishment_order_profit_source (
    seller_name_new varchar(100) not null,
    seller_sku_adj varchar(100) not null,
    country_category varchar(20) not null,
    best_country varchar(64) not null,
    order_cnt_20 int not null,
    final_profit_rate decimal(10,6) null,
    synced_at datetime not null default current_timestamp,
    primary key (seller_name_new, seller_sku_adj, country_category),
    key idx_repl_order_profit_country (country_category, best_country)
) engine=InnoDB default charset=utf8mb4;
"""

CREATE_SUPPLIER_MOQ_SYNC_SQL = """
create table if not exists etl_datasync_test.dashboard_replenishment_supplier_moq_sync (
    snapshot_date date not null,
    sku varchar(500) not null,
    supplier_moq decimal(18,4) null,
    synced_at datetime not null default current_timestamp,
    primary key (snapshot_date, sku),
    key idx_repl_supplier_moq_sku (sku, snapshot_date)
) engine=InnoDB default charset=utf8mb4;
"""


CREATE_COUNTRY_METRICS_SQL = """
create table if not exists etl_datasync_test.dashboard_replenishment_country_metrics (
    snapshot_date date not null,
    period_days int not null,
    period_start date not null,
    period_end date not null,
    country_category varchar(64) not null,
    country varchar(64) not null,
    seller_name_new varchar(128) not null,
    seller_sku_adj varchar(128) not null,
    local_sku_list text null,
    listing_price decimal(18,4) null,
    sales_qty decimal(18,4) not null default 0,
    natural_daily_sales decimal(18,6) not null default 0,
    salable_days int not null default 0,
    salable_daily_sales decimal(18,6) null,
    sales_amount decimal(18,4) not null default 0,
    order_gross_profit decimal(18,4) not null default 0,
    order_gross_margin decimal(10,6) null,
    avg_ranking decimal(18,4) null,
    best_ranking decimal(18,4) null,
    worst_ranking decimal(18,4) null,
    sessions_total decimal(18,4) not null default 0,
    conversion_rate decimal(10,6) null,
    ad_spend decimal(18,4) not null default 0,
    ad_orders decimal(18,4) not null default 0,
    ad_sales decimal(18,4) not null default 0,
    ad_clicks decimal(18,4) not null default 0,
    ad_impressions decimal(18,4) not null default 0,
    acos decimal(10,6) null,
    ctr decimal(10,6) null,
    created_at datetime not null default current_timestamp,
    updated_at datetime not null default current_timestamp on update current_timestamp,
    primary key (snapshot_date, period_days, country_category, country, seller_name_new, seller_sku_adj),
    key idx_repl_country_parent (snapshot_date, period_days, country_category, seller_name_new, seller_sku_adj),
    key idx_repl_country_sales (snapshot_date, period_days, country_category, seller_name_new, sales_qty)
) engine=InnoDB default charset=utf8mb4;
"""

# Create this once during setup. DDL during a snapshot replacement would
# implicitly commit the old snapshot's deletion before validation.
CREATE_REGULAR_STAGE_SQL = """
create table if not exists etl_datasync_test.dashboard_replenishment_regular_stage (
    cur_date date not null,
    country_category varchar(64) not null,
    seller_name_new varchar(128) not null,
    seller_sku_adj varchar(128) not null,
    regular_route varchar(8) null,
    regular_reason varchar(128) not null,
    regular_rule_version varchar(64) not null,
    regular_detail text not null,
    daily_sales decimal(30,14) null,
    stock decimal(24,4) not null,
    cover_days decimal(28,10) null,
    arrival_days decimal(28,10) null,
    arrival_qty decimal(30,10) null,
    lead_qty decimal(30,10) null,
    base_qty decimal(30,10) null,
    need_qty decimal(30,10) null,
    lost_qty decimal(30,10) null,
    short_days decimal(28,10) null,
    level_sort tinyint not null,
    qty decimal(18,4) not null,
    boxes decimal(18,4) not null,
    merge_reason varchar(64) null,
    primary key (cur_date, country_category, seller_name_new, seller_sku_adj)
) engine=InnoDB default charset=utf8mb4
"""

DDL_STATEMENTS = (
    CREATE_SCHEMA_SQL,
    CREATE_LOG_TABLE_SQL,
    CREATE_SALABLE_DAYS_STAT_SQL,
    CREATE_HISTORY_DAILY_SYNC_SQL,
    CREATE_SELF_ASIN_SYNC_SQL,
    CREATE_DISABLED_STORE_SYNC_SQL,
    CREATE_CLEARANCE_SYNC_SQL,
    CREATE_CLEARANCE_AUDIT_SQL,
    CREATE_LISTING_BASIC_SYNC_SQL,
    CREATE_FBA_SHIPMENT_SYNC_SQL,
    CREATE_ORDER_PROFIT_SOURCE_SYNC_SQL,
    CREATE_SUPPLIER_MOQ_SYNC_SQL,
    CREATE_REPLENISHMENT_RESULT_SQL,
    CREATE_REGULAR_STAGE_SQL,
    CREATE_OVERSEA_SQL,
    CREATE_COUNTRY_METRICS_SQL,
    CREATE_PUBLICATION_SQL,
    CREATE_TRIAL_EVIDENCE_SQL,
)

LISTING_BASIC_COLUMNS = (
    "country_category",
    "seller_name_new",
    "seller_sku",
    "new_old_product",
    "max_fnsku",
    "max_asin",
    "max_sku",
    "marketplace_status",
    "seller_name_concat",
    "onsale_sites",
    "unsale_sites",
    "sales_status",
    "global_tags",
    "marketplace_concat",
    "seller_name_copy",
    "seller_name_ue",
    "principal",
    "sales_team_1",
    "max_local_name",
    "max_brand_name",
    "max_cg_box_pcs",
    "max_cg_delivery",
    "max_cg_price",
    "max_cg_transport_costs",
)

SUPPLIER_MOQ_COLUMNS = ("snapshot_date", "sku", "supplier_moq")

DELETE_SUPPLIER_MOQ_SYNC_SQL = """
delete from etl_datasync_test.dashboard_replenishment_supplier_moq_sync
where snapshot_date = %(snapshot_date)s
"""

SELECT_SUPPLIER_MOQ_SYNC_SQL = """
select
    %(snapshot_date)s as snapshot_date,
    sku,
    min(case when moq > 0 then moq end) as supplier_moq
from dwd_datasync.lx_product_local_product_info_GongYingShangBaoJia
where is_primary = '是'
  and sku is not null
  and sku <> ''
group by sku
"""

DELETE_LISTING_BASIC_SYNC_SQL = "delete from etl_datasync_test.dashboard_replenishment_listing_basic_sync;"


SELF_ASIN_COLUMNS = (
    "seller_name_new",
    "seller_brand",
    "asin",
)

DELETE_SELF_ASIN_SYNC_SQL = "delete from etl_datasync_test.dashboard_replenishment_self_asin_sync;"

SELECT_SELF_ASIN_SYNC_SQL = """
select distinct
    store.`店铺名` as seller_name_new,
    store.`品牌名` as seller_brand,
    list.asin
from dwd_datasync.lx_sales_mws_listing list
left join opt_db.store_brand_relation store
       on store.`店铺名` = substring_index(list.seller_name, '-', 1)
      and store.`品牌名` = list.seller_brand
where store.`店铺名` is not null
  and list.asin is not null
  and list.asin <> ''
"""

DISABLED_STORE_COLUMNS = ("seller_name_new", "country_category")

DELETE_DISABLED_STORE_SYNC_SQL = "delete from etl_datasync_test.dashboard_replenishment_disabled_store_sync;"

CLEARANCE_COLUMNS = ("msku", "store")
DELETE_CLEARANCE_SYNC_SQL = "delete from etl_datasync_test.dashboard_replenishment_clearance_sync;"
FBA_SHIPMENT_COLUMNS = (
    "country_category",
    "seller_name_new",
    "msku",
    "min_receiving_time",
    "max_receiving_time",
    "receiving_cnt",
    "days_since_launch",
    "days_latest_delivery",
    "since_launch_range",
    "delivery_time_range",
)

DELETE_FBA_SHIPMENT_SYNC_SQL = "delete from etl_datasync_test.dashboard_replenishment_fba_shipment_sync;"


ORDER_PROFIT_SOURCE_COLUMNS = (
    "seller_name_new",
    "seller_sku_adj",
    "country_category",
    "best_country",
    "order_cnt_20",
    "final_profit_rate",
)

DELETE_ORDER_PROFIT_SOURCE_SYNC_SQL = (
    "delete from etl_datasync_test.dashboard_replenishment_order_profit_source;"
)


HISTORY_DAILY_COLUMNS = (
    "dt_date",
    "country_category",
    "seller_name_new",
    "seller_sku_adj",
    "day_volume",
    "afn_fulfillable_quantity",
)

HISTORY_SOURCE_TABLES = {
    2024: "etl_datasync.etl_dispose_lx_statistics_product_performance_2024",
    2025: "etl_datasync.etl_dispose_lx_statistics_product_performance_2025",
    2026: "etl_datasync.etl_dispose_lx_statistics_product_performance_2026",
}

DELETE_HISTORY_DAILY_SYNC_SQL = "delete from etl_datasync_test.dashboard_replenishment_history_daily_sync;"

SELECT_HISTORY_DAILY_SYNC_SQL = """
select
    start_date as dt_date,
    country_category,
    seller_name_new,
    seller_sku_adj,
    sum(coalesce(volume, 0)) as day_volume,
    max(afn_fulfillable_quantity) as afn_fulfillable_quantity
from {history_source_table}
where start_date between %(history_start_date)s and %(history_end_date)s
group by start_date, country_category, seller_name_new, seller_sku_adj
"""

CHECK_DAILY_SNAPSHOTS_SQL = """
select
    (select count(*)
     from etl_datasync_test.dashboard_inventory_daily_snapshot
     where snapshot_date = %(snapshot_date)s) as inventory_rows,
    (select count(*)
     from etl_datasync_test.dashboard_restock_daily_snapshot
     where snapshot_date = %(snapshot_date)s) as restock_rows;
"""

DELETE_SALABLE_DAYS_SQL = """
delete from etl_datasync_test.pur_plan_prod_perf_salable_days_stat
where sta_dt = %(biz_date)s;
"""


REPLENISHMENT_TEMPORARY_SQL = (
    CHECK_DAILY_SNAPSHOTS_SQL,
    INSERT_SALABLE_DAYS_SQL,
    REPLENISHMENT_RESULT_SQL,
)

STEPS = {
    "listing_basic_sync": SourceLoadStep(
        "listing_basic_sync",
        DELETE_LISTING_BASIC_SYNC_SQL,
        SELECT_LISTING_BASIC_SYNC_SQL,
        "etl_datasync_test.dashboard_replenishment_listing_basic_sync",
        LISTING_BASIC_COLUMNS,
        projection_keys=("country_category", "seller_name_new", "seller_sku"),
    ),
    "self_asin_sync": SourceLoadStep(
        "self_asin_sync",
        DELETE_SELF_ASIN_SYNC_SQL,
        SELECT_SELF_ASIN_SYNC_SQL,
        "etl_datasync_test.dashboard_replenishment_self_asin_sync",
        SELF_ASIN_COLUMNS,
    ),
    "disabled_store_sync": SourceLoadStep(
        "disabled_store_sync",
        DELETE_DISABLED_STORE_SYNC_SQL,
        SELECT_DISABLED_STORE_SYNC_SQL,
        "etl_datasync_test.dashboard_replenishment_disabled_store_sync",
        DISABLED_STORE_COLUMNS,
    ),
    "clearance_list_sync": SourceLoadStep(
        "clearance_list_sync",
        DELETE_CLEARANCE_SYNC_SQL,
        SELECT_CLEARANCE_SYNC_SQL,
        "etl_datasync_test.dashboard_replenishment_clearance_sync",
        CLEARANCE_COLUMNS,
    ),
    "fba_shipment_sync": SourceLoadStep(
        "fba_shipment_sync",
        DELETE_FBA_SHIPMENT_SYNC_SQL,
        SELECT_FBA_SHIPMENT_SYNC_SQL,
        "etl_datasync_test.dashboard_replenishment_fba_shipment_sync",
        FBA_SHIPMENT_COLUMNS,
    ),
    "order_profit_source_sync": SourceLoadStep(
        "order_profit_source_sync",
        DELETE_ORDER_PROFIT_SOURCE_SYNC_SQL,
        SELECT_ORDER_PROFIT_SOURCE_SYNC_SQL,
        "etl_datasync_test.dashboard_replenishment_order_profit_source",
        ORDER_PROFIT_SOURCE_COLUMNS,
        projection_keys=("seller_name_new", "seller_sku_adj", "country_category"),
    ),
    "supplier_moq_sync": SourceLoadStep(
        "supplier_moq_sync",
        DELETE_SUPPLIER_MOQ_SYNC_SQL,
        SELECT_SUPPLIER_MOQ_SYNC_SQL,
        "etl_datasync_test.dashboard_replenishment_supplier_moq_sync",
        SUPPLIER_MOQ_COLUMNS,
    ),
    "history_daily_sync": SourceLoadStep(
        "history_daily_sync",
        DELETE_HISTORY_DAILY_SYNC_SQL,
        SELECT_HISTORY_DAILY_SYNC_SQL,
        "etl_datasync_test.dashboard_replenishment_history_daily_sync",
        HISTORY_DAILY_COLUMNS,
    ),
    "oversea_inventory_sync": ReplenishmentStep("oversea_inventory_sync", ()),
    "check_daily_snapshots": ReplenishmentStep("check_daily_snapshots", (CHECK_DAILY_SNAPSHOTS_SQL,)),
    "salable_days_stat": ReplenishmentStep("salable_days_stat", (DELETE_SALABLE_DAYS_SQL, INSERT_SALABLE_DAYS_SQL)),
    "replenishment_result": ReplenishmentStep(
        "replenishment_result",
        tuple(statement.strip() + ";" for statement in REPLENISHMENT_RESULT_SQL.split(";") if statement.strip()),
    ),
    "moq_gating": ReplenishmentStep(
        "moq_gating",
        tuple(statement.strip() + ";" for statement in MOQ_GATING_SQL.split(";") if statement.strip()),
    ),
    "country_metrics": ReplenishmentStep(
        "country_metrics",
        (
            DELETE_COUNTRY_METRICS_SQL,
            DROP_COUNTRY_LISTING_PRICE_SQL,
            CREATE_COUNTRY_LISTING_PRICE_SQL,
            INSERT_COUNTRY_LISTING_PRICE_SQL,
            BUILD_COUNTRY_METRICS_SQL,
            UPDATE_COUNTRY_METRICS_LISTING_PRICE_SQL,
        ),
    ),
}


def default_biz_date() -> date:
    return date.today() - timedelta(days=1)


def subtract_one_year(day: date) -> date:
    try:
        return day.replace(year=day.year - 1)
    except ValueError:
        return day.replace(year=day.year - 1, day=28)


def iter_history_source_ranges(start_date: date, end_date: date):
    year = start_date.year
    while year <= end_date.year:
        if year not in HISTORY_SOURCE_TABLES:
            raise RuntimeError(f"No history source table configured for year {year}")
        yield (
            HISTORY_SOURCE_TABLES[year],
            max(start_date, date(year, 1, 1)),
            min(end_date, date(year, 12, 31)),
        )
        year += 1


def build_params(args: argparse.Namespace) -> dict[str, object]:
    candidate_days = int(args.candidate_days or DEFAULT_CANDIDATE_DAYS)
    if candidate_days < 1:
        raise SystemExit("candidate_days must be at least 1")
    biz_date = parse_day(args.biz_date) if args.biz_date else default_biz_date()
    snapshot_date = parse_day(args.snapshot_date) if args.snapshot_date else date.today()
    history_year = subtract_one_year(biz_date).year
    history_start_date = (
        parse_day(getattr(args, "history_start_date", None))
        if getattr(args, "history_start_date", None)
        else date(history_year, 1, 1) - timedelta(days=90)
    )
    history_end_date = (
        parse_day(getattr(args, "history_end_date", None))
        if getattr(args, "history_end_date", None)
        else date(history_year, 12, 31) + timedelta(days=90)
    )
    return {
        "biz_date": biz_date,
        "snapshot_date": snapshot_date,
        "next_snapshot_date": snapshot_date + timedelta(days=1),
        "period_start": biz_date - timedelta(days=89),
        "period_end": biz_date,
        "product_start_date": biz_date - timedelta(days=179),
        "candidate_start_date": biz_date - timedelta(days=candidate_days - 1),
        "candidate_days": candidate_days,
        "history_start_date": history_start_date,
        "history_end_date": history_end_date,
    }


def render_replenishment_sql(sql: str, schemas: SchemaConfig) -> str:
    rendered = render_sql(sql, schemas)
    rendered = rendered.replace("etl_datasync_test.pur_plan_", f"{schemas.target_schema}.pur_plan_")
    rendered = rendered.replace("etl_datasync.pur_plan_", f"{schemas.target_schema}.pur_plan_")
    return rendered


def split_sql_statements(sql: str) -> list[str]:
    return [statement.strip() for statement in sql.split(";") if statement.strip()]


def render_replenishment_work_sql(sql: str, schemas: SchemaConfig) -> str:
    rendered = render_replenishment_sql(sql, schemas)
    for temporary_name, work_table in REPLENISHMENT_WORK_TABLES.items():
        rendered_work_table = render_replenishment_sql(work_table, schemas)
        rendered = re.sub(rf"\b{re.escape(temporary_name)}\b", rendered_work_table, rendered)
    return rendered


def render_replenishment_work_table(temporary_name: str, schemas: SchemaConfig) -> str:
    try:
        work_table = REPLENISHMENT_WORK_TABLES[temporary_name]
    except KeyError as exc:
        raise KeyError(f"Missing replenishment work table mapping for {temporary_name}") from exc
    return render_replenishment_sql(work_table, schemas)


def replenishment_work_index_statements(temporary_name: str, schemas: SchemaConfig) -> list[str]:
    work_table = render_replenishment_work_table(temporary_name, schemas)
    return [
        f"create index {name} on {work_table} ({', '.join(columns)})"
        for name, columns in REPLENISHMENT_WORK_INDEXES.get(temporary_name, ())
    ]


def build_replenishment_result_statements(
    schemas: SchemaConfig, result_sql: str = REPLENISHMENT_RESULT_SQL,
) -> list[str]:
    statements = split_sql_statements(result_sql)
    expanded: list[str] = []
    for statement in statements:
        drop_match = re.fullmatch(r"drop\s+temporary\s+table\s+if\s+exists\s+(\w+)", statement, re.IGNORECASE)
        if drop_match:
            render_replenishment_work_table(drop_match.group(1), schemas)
            continue

        create_match = re.fullmatch(
            r"create\s+temporary\s+table\s+(\w+)\s+as\s+(.*)",
            statement,
            re.IGNORECASE | re.DOTALL,
        )
        if create_match:
            temporary_name = create_match.group(1)
            work_table = render_replenishment_work_table(temporary_name, schemas)
            select_sql = render_replenishment_work_sql(create_match.group(2), schemas)
            expanded.extend(
                [
                    f"drop table if exists {work_table}",
                    f"create table {work_table} as\n{select_sql}",
                ]
            )
            expanded.extend(replenishment_work_index_statements(temporary_name, schemas))
            continue

        explicit_create_match = re.fullmatch(
            r"create\s+temporary\s+table\s+(\w+)\s*(\(.*)",
            statement,
            re.IGNORECASE | re.DOTALL,
        )
        if explicit_create_match:
            temporary_name = explicit_create_match.group(1)
            work_table = render_replenishment_work_table(temporary_name, schemas)
            definition_sql = render_replenishment_work_sql(explicit_create_match.group(2), schemas)
            expanded.extend(
                [
                    f"drop table if exists {work_table}",
                    f"create table {work_table} {definition_sql}",
                ]
            )
            expanded.extend(replenishment_work_index_statements(temporary_name, schemas))
            continue

        expanded.append(render_replenishment_work_sql(statement, schemas))
    return expanded


def parse_steps(raw_steps: str) -> list[str]:
    if raw_steps == "all":
        return DEFAULT_STEP_ORDER[:]
    step_names = [name.strip() for name in raw_steps.split(",") if name.strip()]
    unknown = [name for name in step_names if name not in STEPS]
    if unknown:
        raise SystemExit(f"Unknown step(s): {', '.join(unknown)}")
    if "replenishment_result" in step_names:
        # Partial runs need the same current exclusion rules as a full refresh.
        dependencies = ("clearance_list_sync", "disabled_store_sync", "oversea_inventory_sync")
        step_names = [name for name in step_names if name not in dependencies]
        index = step_names.index("replenishment_result")
        step_names[index:index] = dependencies
    return step_names


def ensure_tables(conn, schemas: SchemaConfig) -> None:
    with conn.cursor() as cursor:
        for statement in DDL_STATEMENTS:
            cursor.execute(render_replenishment_sql(statement, schemas))
        ensure_replenishment_columns(cursor, schemas)
        ensure_product_daily_replenishment_index(cursor, schemas)
        from etl.replenishment_advance import ensure_tables as ensure_advance_tables
        ensure_advance_tables(cursor, schemas.target_schema)
    conn.commit()


def ensure_replenishment_columns(cursor, schemas: SchemaConfig) -> None:
    # Both joins look up *all* stores for the same regional ASIN. The
    # existing primary key starts with region but then requires a store.
    cursor.execute("""
        select 1 from information_schema.statistics
        where table_schema = %s and table_name = 'dashboard_replenishment_listing_basic_sync'
          and index_name = 'idx_repl_listing_asin' limit 1
    """, (schemas.target_schema,))
    if not cursor.fetchone():
        cursor.execute(f"""
            alter table `{schemas.target_schema}`.dashboard_replenishment_listing_basic_sync
            add key idx_repl_listing_asin (country_category, max_asin)
        """)
    # A store may now have several disabled regions. Old keys must be reloaded
    # from the source before calculating, never expanded to cover every region.
    cursor.execute("""
        select count(*) as n from information_schema.columns
        where table_schema = %s and table_name = 'dashboard_replenishment_disabled_store_sync'
          and column_name = 'country_category'
    """, (schemas.target_schema,))
    if not cursor.fetchone()["n"]:
        cursor.execute(f"""
            alter table `{schemas.target_schema}`.dashboard_replenishment_disabled_store_sync
            add column country_category varchar(64) not null after seller_name_new,
            drop primary key, add primary key (seller_name_new, country_category)
        """)
    column_specs = {
        "dashboard_replenishment_country_metrics": [
            ("listing_price", "decimal(18,4) null", "local_sku_list"),
        ],
        "pur_plan_prod_perf_salable_days_stat": [
            ("r_180d_salable_days", "int not null default 0", "seller_sku_adj"),
        ],
        "dashboard_replenishment_listing_basic_sync": [
            ("global_tags", "text null", "marketplace_concat"),
            ("max_cg_delivery", "decimal(10,2) null", "max_cg_box_pcs"),
        ],
        "dashboard_pur_plan_replenish_data": [
            ("regular_route", "varchar(8) null", "daily_avg_sales"),
            ("regular_reason", "varchar(128) null", "regular_route"),
            ("regular_rule_version", "varchar(64) null", "regular_reason"),
            ("regular_detail", "text null", "regular_rule_version"),
            ("group_fulfillable_quantity", "decimal(24,4) null", "afn_fulfillable_quantity"),
            ("group_daily_avg_sales", "decimal(30,14) null", "group_fulfillable_quantity"),
            ("oversea_valid_quantity", "decimal(18,4) null", "local_quantity"),
            ("oversea_shipping_quantity", "decimal(18,4) null", "oversea_valid_quantity"),
            ("global_tags", "text null", "marketplace_concat"),
            ("r_180d_salable_days", "int null", "local_quantity"),
            ("sales_180d", "decimal(18,4) null", "r_3d_salable_days"),
            ("amount_180d", "decimal(18,4) null", "final_sales_3d"),
            ("amount_90d", "decimal(18,4) null", "amount_180d"),
            ("pprofit_180d", "decimal(18,4) null", "amount_3d"),
            ("pprofit_90d", "decimal(18,4) null", "pprofit_180d"),
            ("pprofit_ratio_180d", "decimal(10,6) null", "pprofit_3d"),
            ("pprofit_ratio_90d", "decimal(10,6) null", "pprofit_ratio_180d"),
            ("followed_flag", "tinyint not null default 0", "fllow_flag"),
            ("followed_by_count", "int not null default 0", "followed_flag"),
            ("followed_by_links", "text null", "followed_by_count"),
            ("follow_origin_link", "varchar(255) null", "followed_by_links"),
            ("replenish_block_reason", "varchar(64) null", "follow_origin_link"),
            ("trial_fixed_replenish_qty", "smallint unsigned null comment '测款固定补货量'", "replenish_qty"),
            ("trial_post_support_days", "decimal(18,6) null comment '新品补货后可售天数'", "trial_fixed_replenish_qty"),
            ("asin_merge_flag", "tinyint not null default 0", "replenish_block_reason"),
            ("asin_merge_target", "varchar(255) null", "asin_merge_flag"),
            ("asin_merge_reason", "varchar(64) null", "asin_merge_target"),
            ("purchase_lead_days_raw", "decimal(10,2) null", "max_cg_transport_costs"),
            ("effective_purchase_lead_days", "decimal(10,2) not null default 0", "purchase_lead_days_raw"),
            ("purchase_lead_status", "varchar(32) not null default 'unconfigured'", "effective_purchase_lead_days"),
            ("arrival_inventory_support_days", "decimal(18,6) null", "inventory_support_days"),
            ("arrival_inventory_qty", "decimal(18,4) null", "arrival_inventory_support_days"),
            ("lead_time_demand_qty", "decimal(18,4) null", "arrival_inventory_qty"),
            ("base_replenish_need_qty", "decimal(18,4) null", "lead_time_demand_qty"),
            ("lead_adjusted_replenish_need_qty", "decimal(18,4) null", "base_replenish_need_qty"),
            ("lead_time_stockout_flag", "tinyint not null default 0", "lead_adjusted_replenish_need_qty"),
            ("lead_time_stockout_days", "decimal(18,6) null", "lead_time_stockout_flag"),
            ("lead_time_lost_sales_qty", "decimal(18,4) null", "lead_time_stockout_days"),
            ("supplier_moq", "decimal(18,4) null", "replenish_cost"),
            ("moq_status", "varchar(32) null", "supplier_moq"),
            ("calculated_replenish_qty", "decimal(18,4) null", "moq_status"),
            ("calculated_replenish_box_qty", "decimal(18,4) null", "calculated_replenish_qty"),
            ("calculated_replenish_cost", "decimal(18,4) null", "calculated_replenish_box_qty"),
            ("executable_replenish_qty", "decimal(18,4) null", "calculated_replenish_cost"),
            ("executable_replenish_box_qty", "decimal(18,4) null", "executable_replenish_qty"),
            ("executable_replenish_cost", "decimal(18,4) null", "executable_replenish_box_qty"),
            ("moq_shortfall_qty", "decimal(18,4) null", "executable_replenish_cost"),
            ("sales_spike_status", "varchar(32) not null default 'normal'", "asin_merge_reason"),
            ("sales_spike_flag", "tinyint not null default 0", "sales_spike_status"),
            ("sales_spike_date", "date null", "sales_spike_flag"),
            ("sales_spike_qty", "decimal(18,4) null", "sales_spike_date"),
            ("sales_spike_baseline", "decimal(18,6) null", "sales_spike_qty"),
            ("sales_spike_score", "decimal(18,6) null", "sales_spike_baseline"),
            ("sales_spike_reason", "varchar(500) null", "sales_spike_score"),
        ],
    }
    for table_name, columns in column_specs.items():
        cursor.execute(
            """
            select column_name
            from information_schema.columns
            where table_schema = %(schema)s
              and table_name = %(table)s
            """,
            {"schema": schemas.target_schema, "table": table_name},
        )
        existing = {
            next(iter(row.values())) if isinstance(row, dict) else row[0]
            for row in cursor.fetchall()
        }
        for column_name, definition, after_column in columns:
            if column_name in existing:
                continue
            cursor.execute(
                f"alter table `{schemas.target_schema}`.`{table_name}` "
                f"add column `{column_name}` {definition} after `{after_column}`"
            )
            existing.add(column_name)


def check_daily_snapshots(conn, schemas: SchemaConfig, params: dict[str, object]) -> None:
    with conn.cursor() as cursor:
        cursor.execute(render_replenishment_sql(CHECK_DAILY_SNAPSHOTS_SQL, schemas), params)
        row = cursor.fetchone() or {}
    inventory_rows = int(row.get("inventory_rows") or 0)
    restock_rows = int(row.get("restock_rows") or 0)
    if inventory_rows <= 0 or restock_rows <= 0:
        raise RuntimeError(
            "Missing daily snapshots for snapshot_date="
            f"{params['snapshot_date']}: inventory_rows={inventory_rows}, restock_rows={restock_rows}"
        )
    print(
        "[success] check_daily_snapshots: "
        f"inventory_rows={inventory_rows}, restock_rows={restock_rows}"
    )


def validate_replenishment_result(
    conn,
    schemas: SchemaConfig,
    params: dict[str, object],
) -> int:
    with conn.cursor() as cursor:
        cursor.execute(
            render_replenishment_sql(
                f"""
                select count(*) as row_count,
                    sum(coalesce(trim(r.seller_sku_adj), '') in ('', '-')) as invalid_msku_count,
                    coalesce(sum(r.moq_status is null or r.executable_replenish_qty is null
                        or (r.moq_status = 'below_minimum' and r.executable_replenish_qty <> 0)), 0)
                        as incomplete_moq_count,
                    coalesce(sum(case when exists (
                        select 1
                        from etl_datasync_test.dashboard_replenishment_clearance_sync clearance
                        where clearance.msku = trim(r.seller_sku_adj)
                          and (clearance.store = '全部' or clearance.store = lower(trim(r.seller_name_new)))
                    ) or {manual_hold_condition('r')} then 1 else 0 end), 0) as clearance_count
                from etl_datasync_test.dashboard_pur_plan_replenish_data r
                where r.cur_date = %(snapshot_date)s
                """,
                schemas,
            ),
            params,
        )
        row = cursor.fetchone() or {}
    row_count = int(row.get("row_count") or 0)
    if int(row.get("invalid_msku_count") or 0):
        raise RuntimeError("补货结果仍含空白或占位 MSKU，取消本批写入。")
    if int(row.get("incomplete_moq_count") or 0):
        raise RuntimeError("补货结果的起订量处理不完整，取消本批写入。")
    if int(row.get("clearance_count") or 0):
        raise RuntimeError("补货结果仍含清货名单或临时禁补对象，生成校验失败。")
    if row_count <= 0:
        candidates = render_replenishment_work_table("tmp_pur_plan_candidate_keys", schemas)
        with conn.cursor() as cursor:
            cursor.execute(render_replenishment_sql(f"""
                select count(*) as candidate_count,
                    coalesce(sum(case when not exists (
                        select 1
                        from etl_datasync_test.dashboard_replenishment_clearance_sync clearance
                        where clearance.msku = trim(candidate.seller_sku_adj)
                          and (clearance.store = '全部' or clearance.store = lower(trim(candidate.seller_name_new)))
                    ) and not {manual_hold_condition('candidate')} then 1 else 0 end), 0) as allowed_count
                from {candidates} candidate
            """, schemas))
            eligibility = cursor.fetchone() or {}
        if int(eligibility.get("candidate_count") or 0) > 0 and int(eligibility.get("allowed_count") or 0) == 0:
            print(f"[success] replenishment_business_result: snapshot_date={params['snapshot_date']} rows=0; all candidates excluded by clearance list")
            return 0
        raise RuntimeError(
            "Business result validation failed: "
            f"replenishment snapshot_date={params['snapshot_date']} has 0 rows "
            f"for biz_date={params['biz_date']}."
        )
    print(
        "[success] replenishment_business_result: "
        f"snapshot_date={params['snapshot_date']} rows={row_count}"
    )
    return row_count


# These values are evaluated after the original target selection. Recomputing
# the recipient from the new demand would allow an order to change stores.
_REGULAR_INPUT_SQL = """
select r.country_category, r.seller_name_new, r.seller_sku_adj, r.max_asin,
       r.asin_merge_flag, r.asin_merge_target, r.followed_flag,
       r.max_cg_box_pcs, r.effective_purchase_lead_days, r.sales_status,
       r.max_cg_price, r.max_cg_transport_costs,
       if(r.asin_merge_flag=1, g.group_support_inventory_qty, r.support_inventory_qty) as stock,
       disabled.seller_name_new is not null as disabled
from etl_datasync_test.dashboard_pur_plan_replenish_data r
left join tmp_asin_merge_groups g on r.asin_merge_flag=1
    and g.country_category=r.country_category and g.max_asin=r.max_asin
left join etl_datasync_test.dashboard_replenishment_disabled_store_sync disabled
    on disabled.seller_name_new=lower(trim(r.seller_name_new))
   and disabled.country_category=trim(r.country_category)
where r.cur_date=%(snapshot_date)s
"""

_REGULAR_STAGE_FIELDS = (
    "cur_date", "country_category", "seller_name_new", "seller_sku_adj",
    "regular_route", "regular_reason", "regular_rule_version", "regular_detail",
    "daily_sales", "stock", "cover_days", "arrival_days", "arrival_qty",
    "lead_qty", "base_qty", "need_qty", "lost_qty", "short_days", "level_sort",
    "qty", "boxes", "merge_reason",
)
_REGULAR_STAGE_INSERT = (
    "insert into etl_datasync_test.dashboard_replenishment_regular_stage ("
    + ", ".join(_REGULAR_STAGE_FIELDS) + ") values ("
    + ", ".join(f"%({key})s" for key in _REGULAR_STAGE_FIELDS) + ")"
)
_REGULAR_STAGE_CLEAR = """
delete from etl_datasync_test.dashboard_replenishment_regular_stage
where cur_date=%(snapshot_date)s
"""
_REGULAR_STAGE_JOIN = """
inner join etl_datasync_test.dashboard_replenishment_regular_stage s
    on s.cur_date=r.cur_date and s.country_category=r.country_category
    and s.seller_name_new=r.seller_name_new and s.seller_sku_adj=r.seller_sku_adj
"""
_REGULAR_UPDATE = """
update etl_datasync_test.dashboard_pur_plan_replenish_data r
""" + _REGULAR_STAGE_JOIN + """
set r.regular_route=s.regular_route, r.regular_reason=s.regular_reason,
    r.regular_rule_version=s.regular_rule_version, r.regular_detail=s.regular_detail,
    r.daily_avg_sales=s.daily_sales, r.pre_daily_avg_sales=s.daily_sales,
    r.group_daily_avg_sales=if(r.asin_merge_flag=1,s.daily_sales,null),
    r.pre_normal_replenish_need_qty=120*s.daily_sales-s.stock,
    r.sales_change_rate_adj=null, r.sales_adj_factor=1,
    r.history_recovery_flag=0, r.history_recovery_need_qty=null,
    r.salable_days=r.fba_local_quantity/nullif(s.daily_sales,0),
    r.`60d_stocko_qty`=60*s.daily_sales-r.fba_local_quantity,
    r.`90d_stocko_qty`=90*s.daily_sales-r.fba_local_quantity,
    r.`180d_stocko_qty`=180*s.daily_sales-r.fba_local_quantity,
    r.stockout_status=case
        when s.cover_days is null then null
        when s.cover_days>60 then '不会缺货'
        when r.stock_up_num=0 and r.local_quantity=0 and r.oversea_valid_quantity=0
         and r.oversea_shipping_quantity=0 then '缺货未补货'
        else '缺货已补货' end,
    r.inventory_support_days=s.cover_days, r.arrival_inventory_support_days=s.arrival_days,
    r.arrival_inventory_qty=s.arrival_qty, r.lead_time_demand_qty=s.lead_qty,
    r.base_replenish_need_qty=s.base_qty, r.lead_adjusted_replenish_need_qty=s.need_qty,
    r.lead_time_stockout_flag=coalesce(s.lost_qty>0,0), r.lead_time_stockout_days=s.short_days,
    r.lead_time_lost_sales_qty=s.lost_qty, r.support_replenish_level_sort=s.level_sort,
    r.support_replenish_level=case s.level_sort when 1 then '紧急补货' when 2 then '建议补货'
        when 3 then '计划补货' when 4 then '库存充足' when 5 then '日销为0'
        when 10 then '数据缺失' when 11 then '非承接链接'
        when 12 then '禁补店铺' when 13 then '无可承接补货店铺'
        when 14 then '销售角色未达标' when 15 then '合格月不足' end,
    r.asin_merge_reason=coalesce(s.merge_reason,r.asin_merge_reason),
    r.replenish_block_reason=case
        when s.level_sort=12 then '禁补店铺'
        when r.followed_flag=1 then r.replenish_block_reason
        else coalesce(s.merge_reason,r.replenish_block_reason) end,
    r.replenish_dur_calc_stocko_qty=s.need_qty,
    r.replenish_need_qty=if(s.qty>0,s.need_qty,0),
    r.replenish_qty=s.qty, r.replenish_box_qty=s.boxes,
    r.replenish_cost=if(s.qty=0,0,s.qty*(r.max_cg_price+r.max_cg_transport_costs))
where r.cur_date=%(snapshot_date)s
"""

# The advance-order module reads group demand directly from this work table.
_REGULAR_GROUP_UPDATE = """
update tmp_asin_merge_groups g
inner join etl_datasync_test.dashboard_pur_plan_replenish_data r
    on r.asin_merge_flag=1 and g.country_category=r.country_category and g.max_asin=r.max_asin
""" + _REGULAR_STAGE_JOIN + """
set g.group_daily_avg_sales=coalesce(s.daily_sales,0),
    g.group_inventory_support_days=s.cover_days, g.group_arrival_inventory_support_days=s.arrival_days,
    g.group_arrival_inventory_qty=coalesce(s.arrival_qty,0), g.group_lead_time_demand_qty=coalesce(s.lead_qty,0),
    g.group_base_replenish_need_qty=coalesce(s.base_qty,0), g.group_replenish_need_qty=coalesce(s.need_qty,0),
    g.group_lead_adjusted_replenish_need_qty=coalesce(s.need_qty,0),
    g.group_lead_time_stockout_flag=coalesce(s.lost_qty>0,0),
    g.group_lead_time_stockout_days=coalesce(s.short_days,0),
    g.group_lead_time_lost_sales_qty=coalesce(s.lost_qty,0),
    g.group_support_replenish_level_sort=case
        when s.daily_sales is null then 10 when s.daily_sales=0 then 5
        when s.arrival_days<=35 then 1 when s.arrival_days<=65 then 2
        when s.arrival_days<=90 then 3 else 4 end
where r.cur_date=%(snapshot_date)s
"""


# Assignment rows are also read by the replenishment acceptance checks. Copy
# the recalculated group fields without changing membership or its recipient.
_REGULAR_ASSIGNMENT_UPDATE = """
update tmp_asin_merge_assignments a
inner join tmp_asin_merge_groups g
    on g.country_category=a.country_category and g.max_asin=a.max_asin
set a.group_daily_avg_sales=g.group_daily_avg_sales,
    a.group_inventory_support_days=g.group_inventory_support_days,
    a.group_arrival_inventory_support_days=g.group_arrival_inventory_support_days,
    a.group_arrival_inventory_qty=g.group_arrival_inventory_qty,
    a.group_lead_time_demand_qty=g.group_lead_time_demand_qty,
    a.group_base_replenish_need_qty=g.group_base_replenish_need_qty,
    a.group_replenish_need_qty=g.group_replenish_need_qty,
    a.group_lead_adjusted_replenish_need_qty=g.group_lead_adjusted_replenish_need_qty,
    a.group_lead_time_stockout_flag=g.group_lead_time_stockout_flag,
    a.group_lead_time_stockout_days=g.group_lead_time_stockout_days,
    a.group_lead_time_lost_sales_qty=g.group_lead_time_lost_sales_qty,
    a.group_support_replenish_level_sort=g.group_support_replenish_level_sort
where a.asin_merge_flag=1
"""


def _regular_identity(row):
    return row["country_category"], row["seller_name_new"], row["seller_sku_adj"]


def _no_daily_level(route, detail):
    """Only an explicit failure in the final role check rules out both paths."""
    periods = detail.get("periods", {})
    if not route and any(periods.get(span, {}).get("passed") is False for span in ("180", "365")):
        return 14
    if route and detail.get("main_site") and detail.get("qualified_months", 0) < (2 if route == "B" else 1):
        return 15
    return 10


def _regular_stage_row(row, decision, snapshot_date):
    """Use unrounded demand for both the time threshold and box rounding."""
    area, store, msku = _regular_identity(row)
    route = decision["regular_route"]
    daily = decision["daily_sales"]
    if daily is not None:
        daily = Decimal(str(daily))
    if route not in (None, "C", "B") or (daily is not None and (not daily.is_finite() or daily < 0)):
        raise ValueError(f"常规补货路径或日销无效 {area}/{store}/{msku}")
    if route is None:
        daily = None
    if row["stock"] is None or row["effective_purchase_lead_days"] is None:
        raise ValueError(f"常规补货缺少库存或交期 {area}/{store}/{msku}")
    stock, lead = Decimal(row["stock"]), Decimal(row["effective_purchase_lead_days"])
    box = Decimal(row["max_cg_box_pcs"] or 0)
    merged = bool(row["asin_merge_flag"])
    target = row["asin_merge_target"] == f"{store}/{msku}"
    # A permitted fallback to the original store is always unmerged and
    # must use that store's own demand and inventory.
    can_receive = (target and not row["followed_flag"]) if merged else (not row["followed_flag"] or target)
    can_receive = can_receive and not row["disabled"]
    qty = boxes = 0
    cover = arrival_days = lead_qty = arrival = base = need = lost = short = None
    detail = json.loads(decision["regular_detail"])
    level = _no_daily_level(route, detail) if daily is None else 5
    if daily is not None and daily > 0:
        cover = stock / daily
        arrival_days = cover - lead
        lead_qty = lead * daily
        arrival = max(stock - lead_qty, 0)
        base = max(120 * daily - stock, 0)
        need = max(120 * daily - arrival, 0)
        lost = max(lead_qty - stock, 0)
        short = max(-arrival_days, 0)
        level = next((i for i, limit in enumerate((35, 65, 90), 1)
                      if stock <= (limit + lead) * daily), 4)
        if can_receive and level <= 3 and need > 0:
            if box > 0:
                boxes = max(1, (need / box).to_integral_value(rounding=ROUND_HALF_UP))
                qty = boxes * box
            else:
                qty = max(50, need.to_integral_value(rounding=ROUND_HALF_UP))
    merge_reason = None
    if merged:
        if not row["asin_merge_target"]:
            merge_reason = "无可承接补货店铺"
        elif not target:
            merge_reason = "同ASIN已合并至主链接"
        elif level == 4:
            merge_reason = "同ASIN库存充足不补货"
        else:
            merge_reason = "产品组补货目标链接"
    notes = []
    # Keep 1–9 reserved for the existing stock, MOQ and campaign levels.
    # Non-recipient rows carry the group evidence but never count as orders.
    if row["disabled"]:
        level = 12
        notes.append("禁补店铺")
    elif not can_receive:
        level = 13 if merged and not row["asin_merge_target"] else 11
        notes.append(merge_reason if merged and not target else "被跟卖点不补货")
    elif qty > 0:
        if row.get("sales_status") == "停售中":
            notes.append("承接停售，保留理论量" if merged else "链接停售，保留理论量")
        if row.get("max_cg_price") is None:
            notes.append("缺采购价")
        if row.get("max_cg_transport_costs") is None:
            notes.append("缺头程费")
    reason = "，".join([*notes, decision["regular_reason"]])[:128]
    # A merged group's total can include non-displayed links. Save the actual
    # input instead of reconstructing it from the receiving store's stock.
    detail["decision_stock_qty"] = float(stock)
    return dict(decision, cur_date=snapshot_date, daily_sales=daily, stock=stock,
                regular_detail=json.dumps(detail, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                cover_days=cover, arrival_days=arrival_days, arrival_qty=arrival,
                lead_qty=lead_qty, base_qty=base, need_qty=need, lost_qty=lost, short_days=short,
                level_sort=level, qty=qty, boxes=boxes, merge_reason=merge_reason, regular_reason=reason)


def apply_regular_decisions(conn, schemas, params, decisions):
    """Apply a complete snapshot without DDL or commits. Any key mismatch fails closed."""
    by_key = {}
    for decision in decisions:
        key = _regular_identity(decision)
        if key in by_key:
            raise ValueError(f"常规补货重复对象 {key}")
        by_key[key] = decision
    staged = []
    group_rates = {}
    with conn.cursor() as cursor:
        cursor.execute(render_replenishment_work_sql(_REGULAR_INPUT_SQL, schemas), params)
        for row in cursor.fetchall():
            key = _regular_identity(row)
            decision = by_key.pop(key, None)
            if decision is None:
                raise ValueError(f"常规补货缺少对应决策 {key}")
            record = _regular_stage_row(row, decision, params["snapshot_date"])
            if row["asin_merge_flag"]:
                group = row["country_category"], row["max_asin"]
                rate = (record["daily_sales"], record["regular_route"], record["stock"],
                        row["effective_purchase_lead_days"], row["asin_merge_target"])
                if group_rates.setdefault(group, rate) != rate:
                    raise ValueError(f"常规补货同组日销、库存、交期或承接链接不一致 {group}")
            staged.append(record)
        if by_key:
            raise ValueError(f"常规补货决策未匹配输出行 {next(iter(by_key))}")
        if not staged:
            # A genuinely empty batch is allowed only if all candidates are
            # held or in clearance. Fail while the prior snapshot can still roll back.
            validate_replenishment_result(conn, schemas, params)
            return 0
        clear = render_replenishment_sql(_REGULAR_STAGE_CLEAR, schemas)
        cursor.execute(clear, params)
        cursor.executemany(render_replenishment_sql(_REGULAR_STAGE_INSERT, schemas), staged)
        cursor.execute(render_replenishment_work_sql(_REGULAR_GROUP_UPDATE, schemas), params)
        cursor.execute(render_replenishment_work_sql(_REGULAR_ASSIGNMENT_UPDATE, schemas))
        cursor.execute(render_replenishment_sql(_REGULAR_UPDATE, schemas), params)
        if cursor.rowcount != len(staged):
            raise RuntimeError(f"常规补货回写数量不一致，应写 {len(staged)} 行，实写 {cursor.rowcount} 行")
        cursor.execute(clear, params)
    return len(staged)


def _country_metrics_in_transaction(conn, schemas, params):
    """The only DDL here is session-local CREATE/DROP TEMPORARY TABLE."""
    rows = None
    with conn.cursor() as cursor:
        for statement in STEPS["country_metrics"].statements:
            set_unit("countries" if statement in (DELETE_COUNTRY_METRICS_SQL, BUILD_COUNTRY_METRICS_SQL)
                     else "country_price")
            cursor.execute(render_replenishment_sql(statement, schemas), params)
            if statement == BUILD_COUNTRY_METRICS_SQL:
                rows = cursor.rowcount
    if rows is None or rows < 0:
        raise RuntimeError("未取得国家表现生成行数")
    return rows


def _progress(unit, done=None, total=None):
    """Only opcodes and completed statement counts, never SQL or input values."""
    set_unit(unit)
    if unit not in REPLENISHMENT_UNITS or not os.getenv("DASHBOARD_RUN_STAMP"):
        return
    event = {"stage": "replenishment_stage", "step": unit}
    if done is not None:
        event.update(stage="replenishment_sql", done=done, total=total)
    print(json.dumps(event), flush=True)


def _work_unit(statement):
    # Only inspect the target, not table references inside a nested SELECT.
    target = re.search(r"dashboard_replenishment_work_(\w+?)_v\d+\b", statement[:160], re.I)
    return target[1] if target else "write_snapshot"


def execute_sql_step(conn, schemas: SchemaConfig, step: ReplenishmentStep, params: dict[str, object],
                     *, trial_advice=(), regular_source=None, legacy_regular=False,
                     prepared_periods=False) -> None:
    if step.name == "check_daily_snapshots":
        check_daily_snapshots(conn, schemas, params)
        return

    started_at = datetime.now()
    affected_rows = 0
    try:
        advance_context = None
        regular_count = None
        batch = None
        country_rows = None
        if step.name == "replenishment_result":
            from etl.replenishment_advance import prepare_campaign, apply_campaign
            # Resolve active-campaign source evidence before replacing results.
            advance_context = prepare_campaign(params['snapshot_date'], schemas)
            with conn.cursor() as check:
                check.execute(f"""select 1 from `{schemas.target_schema}`.dashboard_replenishment_disabled_store_sync
                    where trim(country_category) = '' limit 1""")
                if check.fetchone():
                    raise RuntimeError("禁补名单仍为旧版整店配置，请先运行 disabled_store_sync")
        with conn.cursor() as cursor:
            if step.name == "replenishment_result":
                statements = (build_replenishment_result_statements(schemas, PREPARED_RESULT_SQL)
                              if prepared_periods else build_replenishment_result_statements(schemas))
            else:
                sql = step.statements
                if step.name == "salable_days_stat" and prepared_periods:
                    sql = (DELETE_SALABLE_DAYS_SQL, PREPARED_SALABLE_SQL)
                statements = [render_replenishment_sql(statement, schemas) for statement in sql]
            for index, statement in enumerate(statements):
                if step.name == "replenishment_result":
                    _progress(_work_unit(statement), index, len(statements))
                cursor.execute(statement, params)
                if statement.lstrip().lower().startswith(("insert", "delete")):
                    affected_rows += max(cursor.rowcount, 0)
            if step.name == "replenishment_result" and not legacy_regular and statements:
                from etl.regular_replenishment import build_regular_decisions
                _progress("regular")
                decisions = build_regular_decisions(conn, schemas, params, source_conn=regular_source)
                regular_count = apply_regular_decisions(conn, schemas, params, decisions)
                print(f"[success] regular_replenishment: affected_rows={regular_count}")
            if advance_context is not None:
                _progress("campaign")
                advance_rows = apply_campaign(conn, schemas, params['snapshot_date'], prepared=advance_context,
                                              clear_regular=not legacy_regular)
                print(f"[success] advance_replenishment: affected_rows={advance_rows}")
            if step.name == "replenishment_result" and trial_advice:
                _progress("trial")
                trial_rows = apply_fixed_trial_quantities(
                    conn, schemas, params["snapshot_date"], trial_advice, biz_date=params["biz_date"],
                    clear_regular=not legacy_regular,
                )
                print(f"[success] trial_fixed_replenishment: affected_rows={trial_rows}")
            if step.name == "replenishment_result":
                _progress("moq")
                cursor.execute(render_replenishment_sql(MOQ_GATING_SQL, schemas), params)
                print(f"[success] moq_gating: affected_rows={cursor.rowcount}")
        if step.name == "replenishment_result":
            _progress("spikes")
            try:
                spike_rows = refresh_replenishment_sales_spike_flags(
                    conn,
                    schemas,
                    snapshot_date=params["snapshot_date"],
                    biz_date=params["biz_date"],
                    calibration_path=Path("config/replenishment_sales_spike.json"),
                    commit=False,
                )
                print(f"[success] sales_spike_refresh: affected_rows={spike_rows}")
            except SpikeConfigurationError as exc:
                print(f"[warning] sales_spike_refresh skipped: {exc}", file=sys.stderr)
            _progress("validate")
            written = validate_replenishment_result(conn, schemas, params)
            if regular_count is not None and written != regular_count:
                raise RuntimeError(f"补货快照行数已变化，应有 {regular_count} 行，实际 {written} 行")
            # The permanent work-table DDL has finished before the result DELETE.
            # Keep every consumer-visible write, including the task log, together.
            _progress("audit")
            refresh_clearance_audit(conn, schemas, params, commit=False)
            _progress("countries")
            country_started = datetime.now()
            country_rows = _country_metrics_in_transaction(conn, schemas, params)
            log_task(conn, schemas, "country_metrics", params, "success",
                     country_rows, country_started, commit=False)
            _progress("publish")
            batch = record_publication(conn, schemas, params, written=written,
                                       country_rows=country_rows, trial_advice=trial_advice)
        elif step.name in ("moq_gating", "country_metrics"):
            batch = record_publication(conn, schemas, params)
        log_task(conn, schemas, step.name, params, "success", affected_rows, started_at, commit=False)
        conn.commit()
        if country_rows is not None:
            print(f"[success] country_metrics: affected_rows={country_rows}")
        if batch:
            print(f"[success] replenishment_published: snapshot_date={params['snapshot_date']} batch_id={batch}")
        print(f"[success] {step.name}: affected_rows={affected_rows}")
    except Exception:
        conn.rollback()
        error = traceback.format_exc()
        log_task(conn, schemas, step.name, params, "failed", affected_rows, started_at, error)
        print(f"[failed] {step.name}", file=sys.stderr)
        raise


def refresh_clearance_audit(conn, schemas: SchemaConfig, params: dict[str, object], *, commit=True) -> None:
    """Save only positive demand evidence after result validation; replace one date atomically."""
    with conn.cursor() as cursor:
        cursor.execute(render_replenishment_sql("""delete from
            etl_datasync_test.dashboard_replenishment_clearance_audit
            where snapshot_date = %(snapshot_date)s""", schemas), params)
        cursor.execute(render_replenishment_work_sql(build_clearance_audit_sql(), schemas), params)
    if commit:
        conn.commit()


def clearance_reference_targets_sql() -> str:
    """Restore only the clearance predicate for reference ranking; keep disabled-store rules."""
    prefix = "create temporary table tmp_asin_merge_targets as"
    target = next(s[len(prefix):].strip() for s in split_sql_statements(REPLENISHMENT_RESULT_SQL)
                  if s.startswith(prefix))
    target, count = re.subn(
        r"and not exists\s*\(\s*select 1\s+from etl_datasync_test\.dashboard_replenishment_clearance_sync clearance.*?\n\s*\)\s*(?=and grp\.)",
        "", target, count=1, flags=re.DOTALL)
    if count != 1:
        raise RuntimeError("Cannot build clearance reference target selection")
    return target


def build_clearance_audit_sql() -> str:
    """Preserve the historical clearance comparison, separate from actual orders."""
    statements = split_sql_statements(REPLENISHMENT_RESULT_SQL)
    # The final group table already holds regular demand. Reuse the earlier
    # daily parts so a pre-exclusion, legacy comparison stays on one basis.
    group_prefix = "create temporary table tmp_asin_merge_groups as"
    original_groups = next(s[len(group_prefix):].strip() for s in statements if s.startswith(group_prefix))
    targets = clearance_reference_targets_sql().replace("tmp_asin_merge_groups", "clearance_reference_groups")
    prefix = "create temporary table tmp_asin_merge_assignments as"
    assignments = next(s[len(prefix):].strip() for s in statements if s.startswith(prefix))
    assignments = assignments.replace("tmp_asin_merge_targets", "clearance_reference_targets")
    assignments = assignments.replace("tmp_asin_merge_groups", "clearance_reference_groups")
    final = next(s for s in statements if s.startswith(
        "insert into etl_datasync_test.dashboard_pur_plan_replenish_data"))
    # Reuse the full final projection, restoring the original assignment only for
    # this appendix. The actual result continues to exclude clearance objects.
    original = final.split("\nselect\n", 1)[1].rsplit("\nwhere not exists (", 1)[0]
    original = "select\n" + original.replace("tmp_asin_merge_assignments", "clearance_reference_assignments")
    quantity = re.search(r"case\s+when coalesce\(r\.history_recovery_flag.*?end as calculated_replenish_qty",
                         MOQ_GATING_SQL, re.DOTALL).group().rsplit(" as ", 1)[0]
    return f"""insert into etl_datasync_test.dashboard_replenishment_clearance_audit
        (snapshot_date, country_category, seller_name_new, seller_sku_adj, reference_qty)
        with clearance_reference_groups as ({original_groups}),
        clearance_reference_targets as ({targets}),
        clearance_reference_assignments as ({assignments}),
        clearance_reference_original as ({original}),
        clearance_reference_quantities as (
            select r.country_category, r.seller_name_new, r.seller_sku_adj,
                m.supplier_moq, {quantity} as reference_qty
            from clearance_reference_original r
            left join etl_datasync_test.dashboard_replenishment_supplier_moq_sync m
                   on m.snapshot_date = r.cur_date and binary m.sku = binary r.max_sku
            where exists (
                select 1 from etl_datasync_test.dashboard_replenishment_clearance_sync clearance
                where clearance.msku = trim(r.seller_sku_adj)
                  and (clearance.store = '全部' or clearance.store = lower(trim(r.seller_name_new)))
            )
        )
        select %(snapshot_date)s, country_category, seller_name_new, seller_sku_adj, reference_qty
        from clearance_reference_quantities
        where reference_qty > 0
          and (coalesce(supplier_moq, 0) <= 0 or reference_qty >= supplier_moq)"""


def execute_history_daily_sync_step(
    target_conn,
    source_conn,
    schemas: SchemaConfig,
    step: SourceLoadStep,
    params: dict[str, object],
    batch_size: int,
) -> None:
    started_at = datetime.now()
    affected_rows = 0
    target_insert_sql = build_target_insert_sql(step.target_table, step.target_columns, schemas)

    history_start_date = params["history_start_date"]
    history_end_date = params["history_end_date"]
    if not isinstance(history_start_date, date) or not isinstance(history_end_date, date):
        raise RuntimeError("history_start_date and history_end_date must be dates")

    try:
        with target_conn.cursor() as target_cursor:
            target_cursor.execute(render_sql(step.delete_statement, schemas), params)
        target_conn.commit()

        for source_table, chunk_start, chunk_end in iter_history_source_ranges(history_start_date, history_end_date):
            source_sql = render_sql(
                step.source_select_statement.format(history_source_table=source_table),
                schemas,
            )
            assert_source_select_only(source_sql)
            chunk_params = dict(params)
            chunk_params["history_start_date"] = chunk_start
            chunk_params["history_end_date"] = chunk_end
            chunk_rows = 0
            with source_conn.cursor() as source_cursor, target_conn.cursor() as target_cursor:
                source_cursor.execute(source_sql, chunk_params)
                while True:
                    rows = source_cursor.fetchmany(batch_size)
                    if not rows:
                        break
                    target_cursor.executemany(target_insert_sql, rows)
                    chunk_rows += len(rows)
                    affected_rows += len(rows)
            target_conn.commit()
            print(f"[success] {step.name}: {source_table} {chunk_start}~{chunk_end} rows={chunk_rows}")

        log_task(target_conn, schemas, step.name, params, "success", affected_rows, started_at)
        print(f"[success] {step.name}: affected_rows={affected_rows}")
    except Exception:
        target_conn.rollback()
        error = traceback.format_exc()
        log_task(target_conn, schemas, step.name, params, "failed", affected_rows, started_at, error)
        print(f"[failed] {step.name}", file=sys.stderr)
        raise


def print_plan(step_names: list[str], params: dict[str, object], schemas: SchemaConfig) -> None:
    print("Replenishment local ETL plan")
    print(f"  biz_date        : {params['biz_date']}")
    print(f"  snapshot_date   : {params['snapshot_date']}")
    print(f"  candidate_start : {params['candidate_start_date']}")
    print(f"  product_start   : {params['product_start_date']}")
    print(f"  history_window  : {params['history_start_date']} ~ {params['history_end_date']}")
    print(f"  target_schema   : {schemas.target_schema}")
    print(f"  steps           : {', '.join(step_names)}")


_INDEPENDENT_SOURCES = ("listing_basic_sync", "order_profit_source_sync")


def _sync_input(name, schemas, params, batch_size):
    # Never share a cursor, transaction or streaming connection across workers.
    with closing(connect_target()) as target, closing(connect_source()) as source:
        observe_sql(target, "local")
        observe_sql(source, "remote")
        _progress(name)
        execute_source_load_step(target, source, schemas, STEPS[name], params, batch_size)


def _prepare_periods(conn, schemas, params):
    # All regional keys are needed: a follower can be absent on the candidate
    # day. Candidate selection and the additional listing links are applied later.
    _progress("product_periods")
    with conn.cursor() as cursor:
        cursor.execute(f"drop temporary table if exists {PERIODS_TABLE}")
        cursor.execute(render_replenishment_sql(CREATE_PERIODS_SQL, schemas), params)
    conn.commit()  # Only the session-local rollup. Release reads before waiting.


def _prepare_full_inputs(conn, schemas, params, batch_size, *, parallel):
    """Only overlap disjoint source projections and the local product read."""
    _progress("check_daily_snapshots")
    check_daily_snapshots(conn, schemas, params)
    if not parallel:
        for name in _INDEPENDENT_SOURCES:
            _sync_input(name, schemas, params, batch_size)
        _prepare_periods(conn, schemas, params)
        return
    # Exiting the pool waits for both workers even on error. No downstream
    # calculation or publication can start until all three inputs succeeded.
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="replenishment") as pool:
        workers = [pool.submit(_sync_input, name, schemas, params, batch_size)
                   for name in _INDEPENDENT_SOURCES]
        _prepare_periods(conn, schemas, params)
        for worker in workers:
            worker.result()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run replenishment local ETL setup.")
    parser.add_argument("--biz-date", help="Business date, format YYYY-MM-DD. Default: yesterday.")
    parser.add_argument("--snapshot-date", help="Inventory snapshot date, format YYYY-MM-DD. Default: today.")
    parser.add_argument("--candidate-days", type=int, default=DEFAULT_CANDIDATE_DAYS)
    parser.add_argument("--legacy-regular", action="store_true",
                        help="Run the previous regular replenishment calculation for baseline comparison.")
    parser.add_argument("--steps", default="all", help="Comma separated step names or all.")
    parser.add_argument("--history-start-date", help="History sync start date, format YYYY-MM-DD.")
    parser.add_argument("--history-end-date", help="History sync end date, format YYYY-MM-DD.")
    parser.add_argument("--skip-ddl", action="store_true", help="Do not create local target tables before running.")
    parser.add_argument("--batch-size", type=int, default=1000, help="Rows per local bulk insert from read-only source.")
    parser.add_argument("--dry-run", action="store_true", help="Print plan only; do not connect or execute SQL.")
    args = parser.parse_args()

    apply_database_ini_env()
    step_names = parse_steps(args.steps)
    params = build_params(args)
    schemas = build_schema_config()
    print_plan(step_names, params, schemas)
    if "replenishment_result" in step_names:
        print("  regular_rule    : " + ("legacy" if args.legacy_regular else "regular_nonpeak_v1"))

    if args.dry_run:
        return

    conn = connect_target()
    needs_source = any(isinstance(STEPS[name], SourceLoadStep) or name in
                       {"oversea_inventory_sync", "replenishment_result"} for name in step_names)
    source_conn = None
    try:
        if not args.skip_ddl:
            ensure_tables(conn, schemas)
            print("[success] ensure_tables")
        observe_sql(conn, "local")
        # Explicit --steps requests keep their order and are self-contained.
        full = args.steps == "all"
        if full:
            _prepare_full_inputs(conn, schemas, params, args.batch_size,
                                 parallel=os.getenv("DASHBOARD_REPLENISHMENT_PARALLEL_INPUTS", "1") == "1")
            step_names = [name for name in step_names
                          if name not in (*_INDEPENDENT_SOURCES, "check_daily_snapshots")]
        if needs_source:
            source_conn = connect_source()
            observe_sql(source_conn, "remote")
        prepared = {"prepared_periods": True} if full else {}
        for step_name in step_names:
            # Standalone maintenance is still supported. Result generation publishes all three.
            if step_name in ("moq_gating", "country_metrics") and "replenishment_result" in step_names:
                continue
            step = STEPS[step_name]
            _progress("trial_advice" if step_name == "replenishment_result" else step_name)
            if step_name == "oversea_inventory_sync":
                sync_oversea_inventory(conn, source_conn, schemas, params)
            elif isinstance(step, SourceLoadStep):
                if source_conn is None:
                    raise RuntimeError("Source connection is required for listing_basic_sync")
                if step.name == "history_daily_sync":
                    execute_history_daily_sync_step(conn, source_conn, schemas, step, params, args.batch_size)
                else:
                    execute_source_load_step(conn, source_conn, schemas, step, params, args.batch_size)
            elif step_name == "replenishment_result":
                trial_advice = load_trial_advice(
                    source_conn, params["biz_date"], require_coverage=bool(os.getenv("DASHBOARD_RUN_STAMP"))
                )
                execute_sql_step(conn, schemas, step, params, trial_advice=trial_advice,
                                 regular_source=source_conn, legacy_regular=args.legacy_regular, **prepared)
            else:
                execute_sql_step(conn, schemas, step, params, **prepared)
    finally:
        set_unit(None)
        if source_conn is not None:
            source_conn.close()
        conn.close()


if __name__ == "__main__":
    main()
