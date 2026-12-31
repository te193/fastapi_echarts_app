"""Public preflight details shared by the monitor and the offline DingTalk formatter."""
from __future__ import annotations

import re
from typing import NamedTuple


class Source(NamedTuple):
    name: str
    table: str
    schema_key: str
    date_key: str

    def qualified_name(self, schemas):
        default = {"etl_source": "etl_datasync", "dwd_source": "dwd_datasync",
                   "pricing_source": "temporary_dwd", "": "dws_datasync"}[self.schema_key]
        schema = schemas.get(self.schema_key, default)
        if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", schema):
            schema = default
        return f"{schema}.{self.table}"


SOURCES = {
    "product_performance_daily_source": Source(
        "产品表现", "lx_statistics_product_performance", "dwd_source", "biz_date"),
    "restock_snapshot_source": Source(
        "补货建议", "etl_dispose_lx_replenishment_suggest_restocking", "etl_source", "snapshot_date"),
    "inventory_snapshot_source": Source(
        "FBA 库存", "etl_dispose_lx_storage_fba_warehouse_detail", "etl_source", "snapshot_date"),
    "listing_price_snapshot_source": Source(
        "Listing 价格", "lx_sales_mws_listing", "dwd_source", "snapshot_date"),
    "limit_price_source_current": Source(
        "定价数据", "在库节点_输出定价表", "pricing_source", "snapshot_date"),
    "dws_product_operation_status_daily": Source(
        "运营状态", "dws_product_operation_status_daily", "", "biz_date"),
    "dws_product_new_product_purchase_advice": Source(
        "新品采购建议", "dws_product_new_product_purchase_advice", "", "biz_date"),
    "regular_sales_role_source": Source(
        "补货销售角色", "dws_标签表汇总", "", "biz_date"),
}


def preflight_checks(text):
    """Only expose known checks and typed counts, never raw messages or SQL."""
    result = []
    for line in text.splitlines():
        line = line.lstrip("\ufeff \t")
        match = re.match(r"^\[(success|failed|skipped)\] source_preflight (\w+):", line)
        if not match or match[2] not in SOURCES:
            continue
        source = SOURCES[match[2]]
        count = re.search(r"\brows=(\d{1,12})", line)
        day = re.search(r"required_date=(\d{4}-\d\d-\d\d)", line)
        periods = re.search(r"就绪周期=(\d/\d)", line)
        missing = re.search(r"缺失周期=([0-9天,]{1,48})", line)
        expected = re.search(r"302应匹配=(\d{1,12})\s+缺失=(\d{1,12})\s+重复=(\d{1,12})\s+无效键=(\d{1,12})", line)
        note = ""
        if match[1] == "skipped":
            note = "需先取得运营状态"
        if missing:
            note = f"缺少 {missing[1].replace(',', '、')}"
        if expected:
            note = f"应匹配 {expected[1]}，缺失 {expected[2]}，重复 {expected[3]}，无效键 {expected[4]}"
        result.append(dict(key=match[2], name=source.name, table=source.table, status=match[1], note=note,
                           date=day[1] if day else None, rows=int(count[1]) if count else None,
                           periods=periods[1] if periods else None))
    return result
