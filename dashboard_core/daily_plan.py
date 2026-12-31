"""Explicit dependencies for the daily plan. Keep the old result ordering and worker limit."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path


@dataclass(frozen=True)
class Job:
    label: str
    task_label: str
    module: str
    prefix: str
    needs: tuple[str, ...]
    sources: tuple[str, ...] = ()


JOBS = {
    "source_preflight": Job("远端数据预检", "远端数据完整性预检",
        "etl.dashboard_source_preflight", "etl_source_preflight_run", ()),
    "dashboard": Job("产品与库存快照", "看板总 ETL",
        "etl.dashboard_daily_update", "etl_daily_run", (), (
        "product_performance_daily_source", "restock_snapshot_source",
        "inventory_snapshot_source", "listing_price_snapshot_source",
    )),
    "replenishment": Job("补货计算", "补货 ETL",
        "etl.replenishment_update", "etl_replenishment_run", ("dashboard",), (
        "dws_product_operation_status_daily", "dws_product_new_product_purchase_advice",
        "regular_sales_role_source",
    )),
    "replenishment_tracking": Job("补货追踪", "补货追踪汇总 ETL",
        "etl.replenishment_tracking_summary_update", "etl_replenishment_tracking_summary_run", ("replenishment",)),
    # History writes the same fact table used for choosing the regular replenishment months.
    # Never race it against (or move it in front of) replenishment.
    "product_history": Job("产品历史修正", "产品表现历史同步",
        "etl.product_performance_history_sync", "etl_product_history_run", ("replenishment",)),
    "sales_role": Job("销售角色与生命周期", "销售角色 / 生命周期 ETL",
        "etl.sales_role_snapshot_update", "etl_sales_role_run", ("product_history",)),
    "pricing": Job("定价及依赖分析", "定价及依赖分析 ETL",
        "etl.daily_pricing_update", "etl_pricing_run", ("product_history",), ("limit_price_source_current",)),
}
# Stable unit codes, shared by the ETL event producer and read-only monitor.
REPLENISHMENT_UNITS = {
    "listing_basic_sync": "同步商品基础信息", "order_profit_source_sync": "同步订单毛利",
    "check_daily_snapshots": "核对库存快照", "product_periods": "汇总销量、毛利和可售天数",
    "salable_days_stat": "计算可售天数", "self_asin_sync": "同步自营 ASIN",
    "disabled_store_sync": "同步区域禁补", "clearance_list_sync": "同步清货名单",
    "fba_shipment_sync": "同步 FBA 发货", "supplier_moq_sync": "同步供应商起订量",
    "oversea_inventory_sync": "同步海外仓库存", "trial_advice": "读取新品建议",
    "country_metrics": "统计各国家表现", "country_price": "匹配国家价格",
    "validate": "核验补货明细", "moq_gating": "校验最小起订量",
    "candidate_keys": "汇总候选商品", "candidate_asins": "归集候选 ASIN",
    "follow_listing_asins": "核对跟卖链接", "sku_asin_metrics": "汇总 ASIN 表现",
    "sku_metrics": "计算 SKU 表现", "asin_origin_sales_fallback": "核对主销销量",
    "follow_origin": "识别主销店铺", "sku_follow_metrics": "汇总跟卖表现",
    "followed_origin_links": "核对主销链接", "fba_current": "核对 FBA 库存",
    "restock_current": "合并补货建议", "future_history_stat": "统计历史同期",
    "prev_history_stat": "统计历史销量", "sales_change_rate": "计算销售变化",
    "support_metric_base": "汇总支撑指标", "support_calc_base": "计算库存支撑天数",
    "support_layer_all": "计算补货层级", "replenish_calc": "计算补货数量",
    "asin_merge_group_daily_base": "统计合并组日销", "asin_merge_group_daily_parts": "核对组员日销",
    "asin_merge_groups": "合并 ASIN", "asin_latest_performance": "匹配最近表现",
    "asin_merge_targets": "选择补货链接", "asin_merge_assignments": "分配合并组数量",
    "asin_merge_purchase_fields": "合并采购信息", "write_snapshot": "生成补货明细",
    "regular": "筛选历史月份与常规补货路径", "campaign": "计算提前补货",
    "trial": "核对新品试销建议", "moq": "校验最小起订量", "spikes": "检查异常销量",
    "audit": "核对清货名单", "countries": "统计各国家表现", "publish": "校验并发布结果",
}
SOURCE_KEYS = frozenset(source for job in JOBS.values() for source in job.sources)
PREFLIGHT_PREFIX = "[readiness] "
PREFLIGHT_ATTEMPTS = 3
PREFLIGHT_RETRY_MINUTES = 15


def groups(steps, parallel):
    """Topological order with exactly one allowed overlap, for disjoint final outputs."""
    scheduled = set()
    waves = []
    for index, step in enumerate(steps, 1):
        if step.key in scheduled or not set(JOBS[step.key].needs).issubset(scheduled):
            raise ValueError(f"invalid daily dependency order: {step.key}")
        if parallel and step.key == "pricing" and waves[-1][0][1].key == "sales_role":
            waves[-1].append((index, step))
        else:
            waves.append([(index, step)])
        scheduled.add(step.key)
    return waves


def failed_sources(stdout: Path, *, legacy=False):
    """Only a completed, strictly recognized preflight can release independent consumers."""
    expected = SOURCE_KEYS - ({"regular_sales_role_source"} if legacy else set())
    try:
        lines = stdout.read_text(encoding="utf-8-sig").splitlines()
        values = [json.loads(s[len(PREFLIGHT_PREFIX):]) for s in lines if s.startswith(PREFLIGHT_PREFIX)]
        if len(values) == 1 and isinstance(values[0], dict):
            result = values[0]
            if set(result) == expected and all(type(v) is bool for v in result.values()):
                missing = [name for name, ready in result.items() if not ready]
                return sorted(missing) or None
    except (OSError, ValueError):
        pass
    return None


def blockers(key, completed, missing):
    job = JOBS[key]
    return [first for first in job.needs if first not in completed] + [
        name for name in job.sources if name in missing
    ]


def pending_jobs(outcomes, missing, *, can_continue):
    """Project each unstarted job once, assuming the remaining prerequisites succeed.

    Used for reporting only. A hard stop always overrides a satisfiable dependency.
    """
    available = {key for key, state in outcomes.items() if state in ("success", "reused")}
    direct, downstream, proceeding = [], [], []
    for key, job in JOBS.items():
        if key == "source_preflight" or key in outcomes:
            continue
        reasons = blockers(key, available, missing)
        if any(name in job.sources for name in reasons):
            direct.append(key)
        elif reasons or not can_continue:
            downstream.append(key)
        else:
            proceeding.append(key)
            available.add(key)
    return direct, downstream, proceeding
