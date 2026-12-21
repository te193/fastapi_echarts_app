"""Explain the snapshot's 302 purchase advice without rewriting exported quantities."""

from datetime import timedelta

import pymysql

from etl.replenishment_trial_quantity import fixed_trial_quantity, load_trial_advice


def _key(*values):
    return tuple(str(value or "").strip().casefold() for value in values)


def attach_trial_export_actions(rows, selected_date, source_factory):
    if not rows:
        return
    biz_date = selected_date - timedelta(days=1)
    try:
        with source_factory(connect_timeout=5, read_timeout=10) as source:
            advice = {
                _key(r["country_category"], r["store"], r["msku"]): r
                for r in load_trial_advice(source, biz_date)
            }
    except (pymysql.MySQLError, OSError, ValueError):
        advice = {}

    for row in rows:
        key = _key(row.get("country_category"), row.get("seller_name_new"), row.get("seller_sku_adj"))
        record = advice.get(key)
        if not record:
            if row.get("trial_fixed_replenish_qty") or row.get("new_product_mark") in ("新品期", "新品·测款扶持"):
                row["trial_replenishment_action"] = "人工审核"
                row["trial_advice_note"] = f"{biz_date} 新品采购建议待核"
            continue

        expected = fixed_trial_quantity(record)
        requested = record["recommended_purchase_qty"]
        qty = row.get("executable_replenish_qty")
        if qty is None:
            qty = row.get("replenish_qty") or 0
        note = record["reason"] or "无采购建议"
        if record["stage_id"] not in (1, 2, 3) or (requested and not expected):
            action, note = "人工审核", "新品阶段或采购建议待核"
        elif qty and qty != expected:
            action, note = "人工审核", "快照数量与上游建议不一致，需复核后再采购"
        elif qty > 0 and expected:
            action = "直接补货"
        else:
            action = "暂缓补货"
            if expected:
                note = "上游有建议，本次可执行补货量为0"
        row.update(trial_stage=record["stage_name"] or "待核", trial_purchase_advice=requested,
                   trial_replenishment_action=action, trial_advice_note=f"{biz_date} {note}")
