from __future__ import annotations

import argparse
import json
from dashboard_core.daily_plan import PREFLIGHT_PREFIX
from dataclasses import dataclass
from datetime import date
import sys

from etl.dashboard_daily_update import (
    DEFAULT_PERIOD_DAYS,
    DEFAULT_PRODUCT_REFRESH_DAYS,
    SchemaConfig,
    build_params as build_dashboard_params,
    build_schema_config,
    connect_source,
    render_sql,
)
from etl.regular_replenishment import LABEL_SOURCE_SQL, PERIODS
from dashboard_core.database import apply_database_ini_env


@dataclass(frozen=True)
class SourceReadinessCheck:
    name: str
    label: str
    required_date_key: str
    sql: str


@dataclass(frozen=True)
class SourceReadinessResult:
    name: str
    label: str
    required_date: object
    row_count: int | None
    expected_count: int | None = None
    missing_count: int = 0
    duplicate_count: int = 0
    invalid_count: int = 0
    role_ready: tuple[bool, ...] = ()

    @property
    def ready(self) -> bool:
        if self.role_ready:
            return all(self.role_ready)
        if self.expected_count is None:
            return self.row_count is not None and self.row_count > 0
        # A published sales-key snapshot may genuinely contain no 302 links.
        return self.row_count == self.expected_count and not (
            self.missing_count or self.duplicate_count or self.invalid_count
        )

    def counts(self) -> str:
        line = f"required_date={self.required_date}"
        if self.role_ready:
            line += f" 就绪周期={sum(self.role_ready)}/{len(PERIODS)}"
            missing = [f"{span}天" for span, ready in zip(PERIODS, self.role_ready, strict=True)
                       if not ready]
            return line + (" 缺失周期=" + ",".join(missing) if missing else "")
        line += f" rows={self.row_count}"
        if self.expected_count is not None:
            line += (f" 302应匹配={self.expected_count} 缺失={self.missing_count}"
                     f" 重复={self.duplicate_count} 无效键={self.invalid_count}")
        return line


class PreflightFailure(RuntimeError):
    pass


# Probe all three windows in one snapshot. The actual calculation still checks
# coverage against the selected links, after merging and eligibility rules.
ROLE_CHECK = SourceReadinessCheck(
    "regular_sales_role_source",
    "补货销售角色",
    "biz_date",
    "/* regular_sales_role_source */ select " + ", ".join(
        f"exists(select 1 {LABEL_SOURCE_SQL.format(biz_date='%(biz_date)s')} "
        f"and label_period='{span}d') as ready_{span}d"
        for span in PERIODS
    ),
)

SOURCE_READINESS_CHECKS = (
    SourceReadinessCheck(
        "product_performance_daily_source",
        "product performance",
        "biz_date",
        """
        /* product_performance_daily_source */
        select count(*) as row_count
        from dwd_datasync.lx_statistics_product_performance
        where start_date >= %(biz_date)s
          and start_date < %(next_product_end_date)s
          and seller_sku not like 'Amazon.Found%%'
        """,
    ),
    SourceReadinessCheck(
        "restock_snapshot_source",
        "restock snapshot",
        "snapshot_date",
        """
        /* restock_snapshot_source */
        select count(*) as row_count
        from etl_datasync.etl_dispose_lx_replenishment_suggest_restocking
        where create_time >= %(snapshot_date)s
          and create_time < %(next_snapshot_date)s
        """,
    ),
    SourceReadinessCheck(
        "inventory_snapshot_source",
        "inventory snapshot",
        "snapshot_date",
        """
        /* inventory_snapshot_source */
        select count(*) as row_count
        from etl_datasync.etl_dispose_lx_storage_fba_warehouse_detail
        where create_time >= %(snapshot_date)s
          and create_time < %(next_snapshot_date)s
        """,
    ),
    SourceReadinessCheck(
        "listing_price_snapshot_source",
        "listing price snapshot",
        "snapshot_date",
        """
        /* listing_price_snapshot_source */
        select count(*) as row_count
        from dwd_datasync.lx_sales_mws_listing
        where create_time >= %(snapshot_date)s
          and create_time < %(next_snapshot_date)s
        """,
    ),
    SourceReadinessCheck(
        "limit_price_source_current",
        "limit price current source",
        "snapshot_date",
        """
        /* limit_price_source_current */
        select count(*) as row_count
        from temporary_dwd.`在库节点_输出定价表`
        where msku is not null
          and msku <> ''
          and 新店铺 is not null
          and 新店铺 <> ''
          and 国家 is not null
          and 国家 <> ''
          and 国家类别 is not null
          and 国家类别 <> ''
        """,
    ),
    SourceReadinessCheck(
        "dws_product_operation_status_daily",
        "运营状态快照",
        "biz_date",
        """
        /* dws_product_operation_status_daily */
        select count(*) as row_count
        from dws_datasync.dws_product_operation_status_daily
        where data_date = %(biz_date)s and entity_type = 'sales_key'
        """,
    ),
    SourceReadinessCheck(
        "dws_product_new_product_purchase_advice",
        "新品采购建议",
        "biz_date",
        """
        /* dws_product_new_product_purchase_advice */
        select coalesce(sum(matches), 0) as row_count, count(*) as expected_count,
               count(case when matches = 0 then 1 end) as missing_count,
               count(case when matches > 1 then 1 end) as duplicate_count,
               count(case when nullif(trim(country_category), '') is null
                            or nullif(trim(store), '') is null
                            or nullif(trim(msku), '') is null then 1 end) as invalid_count
        from (
            select s.country_category, s.store, s.msku, count(a.data_date) as matches
            from dws_datasync.dws_product_operation_status_daily s
            left join dws_datasync.dws_product_new_product_purchase_advice a
              on a.data_date = s.data_date and a.country_category = s.country_category
             and a.store = s.store and a.msku = s.msku
            where s.data_date = %(biz_date)s and s.entity_type = 'sales_key' and s.status_id = 302
            group by s.country_category, s.store, s.msku
        ) as trial_coverage
        """,
    ),
    ROLE_CHECK,
)


def _int_value(row: dict[str, object], key: str) -> int:
    try:
        return int(row.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def _execute_count_check(
    source_conn,
    schemas: SchemaConfig,
    check: SourceReadinessCheck,
    params: dict[str, object],
) -> SourceReadinessResult:
    with source_conn.cursor() as cursor:
        cursor.execute(render_sql(check.sql, schemas), params)
        row = cursor.fetchone() or {}
    roles = ()
    if check.name == ROLE_CHECK.name:
        roles = tuple(_int_value(row, f"ready_{span}d") == 1 for span in PERIODS)
    return SourceReadinessResult(
        name=check.name,
        label=check.label,
        required_date=params.get(check.required_date_key),
        row_count=None if roles else _int_value(row, "row_count"),
        role_ready=roles,
        expected_count=int(row["expected_count"]) if "expected_count" in row else None,
        missing_count=_int_value(row, "missing_count"),
        duplicate_count=_int_value(row, "duplicate_count"),
        invalid_count=_int_value(row, "invalid_count"),
    )


def check_source_readiness(
    source_conn,
    schemas: SchemaConfig,
    params: dict[str, object],
    checks: tuple[SourceReadinessCheck, ...] = SOURCE_READINESS_CHECKS,
) -> list[SourceReadinessResult]:
    results = []
    failed = {}
    for check in checks:
        if (check.name == "dws_product_new_product_purchase_advice"
                and "dws_product_operation_status_daily" in failed):
            print(f"[skipped] source_preflight {check.name}: 缺少运营状态快照，无法核对302覆盖")
            continue
        result = _execute_count_check(source_conn, schemas, check, params)
        results.append(result)
        if not result.ready:
            failed[result.name] = result
        prefix = "[success]" if result.ready else "[failed]"
        print(f"{prefix} source_preflight {result.name}: {result.counts()}")

    if failed:
        readiness = {r.name: r.ready for r in results}
        # A skipped 302 check must not release its consumer when the parent is missing.
        print(PREFLIGHT_PREFIX + json.dumps({c.name: readiness.get(c.name, False) for c in checks}))
        detail = "; ".join(f"{result.name} {result.counts()}" for result in failed.values())
        raise PreflightFailure(
            "Remote source preflight failed: "
            f"biz_date={params['biz_date']} snapshot_date={params['snapshot_date']}; {detail}"
        )

    return results


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Check remote source data before the daily dashboard ETL.")
    parser.add_argument("--biz-date", help="Business date to validate, format YYYY-MM-DD. Default: yesterday.")
    parser.add_argument("--snapshot-date", help="Snapshot date to validate, format YYYY-MM-DD. Default: today.")
    parser.add_argument("--period-start", help="Accepted for compatibility with dashboard ETL args.")
    parser.add_argument("--period-end", help="Accepted for compatibility with dashboard ETL args.")
    parser.add_argument("--period-days", type=int, default=DEFAULT_PERIOD_DAYS)
    parser.add_argument("--product-refresh-days", type=int, default=DEFAULT_PRODUCT_REFRESH_DAYS)
    parser.add_argument("--product-full-load", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--legacy-regular", action="store_true",
                        help="Omit sales roles only for the legacy replenishment comparison.")
    args, unknown = parser.parse_known_args()
    if unknown:
        print(f"[info] source_preflight ignored_args={' '.join(unknown)}")
    return args


def print_plan(params: dict[str, object], schemas: SchemaConfig, checks=SOURCE_READINESS_CHECKS) -> None:
    print("Dashboard source preflight plan")
    print(f"  biz_date      : {params['biz_date']}")
    print(f"  snapshot_date : {params['snapshot_date']}")
    print(f"  product_load  : {params['product_start_date']} to {params['product_end_date']}")
    print(f"  etl_source    : {schemas.etl_source_schema}")
    print(f"  dwd_source    : {schemas.dwd_source_schema}")
    print(f"  pricing_source: {schemas.pricing_source_schema}")
    print(f"  checks        : {', '.join(check.name for check in checks)}")


def main() -> int:
    apply_database_ini_env()
    args = parse_args()
    params = build_dashboard_params(args)
    schemas = build_schema_config()
    checks = tuple(c for c in SOURCE_READINESS_CHECKS if not args.legacy_regular or c != ROLE_CHECK)
    print_plan(params, schemas, checks)
    if args.dry_run:
        print("[plan] source_preflight: no connections or writes")
        return 0
    try:
        with connect_source() as source_conn:
            check_source_readiness(source_conn, schemas, params, checks)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print("[success] source_preflight: remote source data is ready")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
