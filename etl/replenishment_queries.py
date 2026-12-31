"""Load SQL as UTF-8 without depending on the scheduler's working directory."""
from pathlib import Path

from dashboard_core.replenishment_roles import role_case
from etl.replenishment_manual_holds import manual_hold_condition

_SQL = Path(__file__).resolve().parent / "sql" / "replenishment"


def _load(name):
    return (_SQL / f"{name}.sql").read_text(encoding="utf-8")


# Each positive-stock date counts once across marketplaces. Build the same
# SQL inline for independent maintenance and once per connection for full runs.
PRODUCT_PERIODS_SQL = _load("product_periods").strip()
PERIODS_TABLE = "tmp_repl_periods"
CREATE_PERIODS_SQL = f"""
create temporary table {PERIODS_TABLE}
    (primary key (country_category, seller_name_new, seller_sku_adj))
    engine=InnoDB as
{PRODUCT_PERIODS_SQL}
"""


def _with_periods(sql, *, prepared=False):
    if sql.count("__PRODUCT_PERIODS__") != 1:
        raise ValueError("Expected exactly one product period source")
    source = PERIODS_TABLE if prepared else f"(\n{PRODUCT_PERIODS_SQL}\n)"
    return sql.replace("__PRODUCT_PERIODS__", source)


def _result():
    sql = _load("result")
    bindings = {
        "__REPLENISHMENT_ROLE_30D__": role_case("role_sales_30 / 30.0", "pprofit_ratio_30"),
        "__MANUAL_HOLD_CALC__": manual_hold_condition("calc"),
        "__MANUAL_HOLD_MERGED__": manual_hold_condition("merged"),
    }
    for key, value in bindings.items():
        if sql.count(key) != 1:
            raise ValueError(f"Expected one {key} in replenishment/result.sql")
        sql = sql.replace(key, value)
    return sql


# Materialize all permanent work tables before replacing the old snapshot.
_RESULT = _result()
REPLENISHMENT_RESULT_SQL = _with_periods(_RESULT)
PREPARED_RESULT_SQL = _with_periods(_RESULT, prepared=True)
SELECT_LISTING_BASIC_SYNC_SQL = _load("select_listing_basic_sync")
SELECT_ORDER_PROFIT_SOURCE_SYNC_SQL = _load("select_order_profit_source_sync")
SELECT_FBA_SHIPMENT_SYNC_SQL = _load("select_fba_shipment_sync")
_SALABLE = _load("insert_salable_days")
INSERT_SALABLE_DAYS_SQL = _with_periods(_SALABLE)
PREPARED_SALABLE_SQL = _with_periods(_SALABLE, prepared=True)
CREATE_REPLENISHMENT_RESULT_SQL = _load("create_replenishment_result")

# Materialize the decision set before updating the same table. Persistent
# work-table DDL here would silently commit an incomplete result on MySQL.
MOQ_GATING_SQL = _load("moq_gating")

DELETE_COUNTRY_METRICS_SQL = """
delete from etl_datasync_test.dashboard_replenishment_country_metrics
where snapshot_date = %(snapshot_date)s
"""

DROP_COUNTRY_LISTING_PRICE_SQL = """
drop temporary table if exists tmp_replenishment_country_listing_price
"""

CREATE_COUNTRY_LISTING_PRICE_SQL = """
create temporary table tmp_replenishment_country_listing_price (
    country_category varchar(64) not null,
    seller_name_new varchar(128) not null,
    country varchar(64) not null,
    seller_sku varchar(128) not null,
    price decimal(18,4) null,
    primary key (country_category, seller_name_new, country, seller_sku)
) engine=InnoDB
"""

INSERT_COUNTRY_LISTING_PRICE_SQL = """
insert into tmp_replenishment_country_listing_price (
    country_category,
    seller_name_new,
    country,
    seller_sku,
    price
)
select
    country_category,
    seller_name_new,
    country,
    seller_sku,
    max(price) as price
from etl_datasync_test.dashboard_listing_price_daily_snapshot
where snapshot_date = %(snapshot_date)s
group by country_category, seller_name_new, country, seller_sku
"""

BUILD_COUNTRY_METRICS_SQL = _load("build_country_metrics")

# The ordinary equality permits a complete primary-key probe. Keep the byte
# check too, since the collation can equate distinct listing identifiers.
UPDATE_COUNTRY_METRICS_LISTING_PRICE_SQL = """
update etl_datasync_test.dashboard_replenishment_country_metrics m
left join tmp_replenishment_country_listing_price lp
       on lp.country_category = m.country_category
      and lp.seller_name_new = m.seller_name_new
      and lp.country = m.country
      and lp.seller_sku = m.seller_sku_adj
      and binary lp.seller_sku = binary m.seller_sku_adj
set m.listing_price = lp.price
where m.snapshot_date = %(snapshot_date)s
"""
