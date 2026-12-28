"""Read dated 302 evidence for the dashboard and export without changing orders."""

from datetime import timedelta

import pymysql

from dashboard_core.replenishment_inputs import fixed_trial_quantity, load_trial_advice


def _key(*values):
    return tuple(str(value or "").strip().casefold() for value in values)


def _advice_index(source_factory, biz_date):
    with source_factory(connect_timeout=3, read_timeout=5) as source:
        return {
            _key(r["country_category"], r["store"], r["msku"]): r
            for r in load_trial_advice(source, biz_date)
        }


def attach_trial_decisions(items, selected_date, source_factory, cached, *, advice=None, biz_date=None):
    candidates = [row for row in items if not row.get("regular_rule_version")]
    if not candidates:
        return
    biz_date = biz_date or selected_date - timedelta(days=1)
    try:
        if advice is None:
            advice = cached(("trial_advice", biz_date), lambda: _advice_index(source_factory, biz_date))
    except (pymysql.MySQLError, OSError, ValueError):
        # Missing or ambiguous upstream data must never change a saved decision.
        return
    for row in candidates:
        record = advice.get(_key(row["country"], row["store"], row["msku"]))
        if record:
            first = record.get("first_sellable_date")
            row["trial_advice"] = {
                "biz_date": biz_date.isoformat(),
                "first_sellable_date": str(first) if first else None,
                "stage_name": record.get("stage_name"),
                "prerequisite_met": record.get("prerequisite_met"),
                "purchase_status": record.get("purchase_status"),
                "recommended_purchase_qty": record.get("recommended_purchase_qty"),
                "valid_qty": fixed_trial_quantity(record),
                "reason": record.get("reason"),
            }


def attach_trial_export_actions(rows, selected_date, source_factory, *, advice=None, biz_date=None):
    if not rows:
        return
    biz_date = biz_date or selected_date - timedelta(days=1)
    try:
        if advice is None:
            advice = _advice_index(source_factory, biz_date)
    except (pymysql.MySQLError, OSError, ValueError):
        advice = {}

    for row in rows:
        key = _key(row.get("country_category"), row.get("seller_name_new"), row.get("seller_sku_adj"))
        record = advice.get(key)
        qty = row.get("executable_replenish_qty")
        if qty is None:
            qty = row.get("replenish_qty") or 0
        # Read the dated ETL decision, not today's stock or the old daily weights.
        row.pop("trial_review_note", None)
        post_days = row.get("trial_post_support_days")
        if qty <= 0 and post_days is not None:
            row["trial_post_support_days"] = None
        review = qty > 0 and post_days is not None and post_days > 120
        if review:
            days = f"{post_days:.1f}" if round(post_days, 1) > 120 else str(post_days)
            row["trial_review_note"] = f"补货后预计可售 {days} 天，超过 120 天，请人工复核后再采购"
        if not record:
            if review or row.get("trial_fixed_replenish_qty") or row.get("new_product_mark") in ("新品期", "新品·测款扶持"):
                row["trial_replenishment_action"] = "人工审核"
                row["trial_advice_note"] = f"{biz_date} 未取得匹配的新品采购建议"
            continue

        expected = fixed_trial_quantity(record)
        requested = record["recommended_purchase_qty"]
        note = record["reason"] or "无采购建议"
        if record["stage_id"] not in (1, 2, 3) or (requested and not expected):
            action, note = "人工审核", "新品阶段缺失或采购建议与阶段不符"
        elif qty and qty != expected:
            action, note = "人工审核", "快照数量与上游建议不一致，需复核后再采购"
        elif qty > 0 and expected:
            action = "人工审核" if review else "直接补货"
        else:
            action = "暂缓补货"
            if expected:
                note = row.get("replenish_block_reason") or "上游有建议，本次可执行补货量为0"
                if row.get("trial_fixed_replenish_qty"):
                    note = "固定建议未形成可执行量，请检查起订量或禁补限制"
        row.update(trial_stage=record["stage_name"] or "未匹配阶段", trial_purchase_advice=requested,
                   trial_replenishment_action=action, trial_advice_note=f"{biz_date} {note}")
