"""Opportunity comparisons and ranked recommendations."""
from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any
import pymysql
from dashboard_core.catalog import PERIOD_PRESET_TABLES
from dashboard_core.database import render_sql
from .dashboard_values import (
    ALERT_COMPARISON_TABLE, ALERT_MONTHLY_METRIC_TABLE, MARGIN_TRANSITION_LAYERS,
    OPPORTUNITY_COMPARISON_TABLE, PeriodWindow, alert_compare_days_from_code, format_day,
    is_alert_month_mode, normalize_alert_comparison_code, to_float, to_int,
)


class OpportunityQueries:
    def get_opportunities_payload(
        self,
        filters: dict[str, Any],
        opportunity_type: str = "all",
        compare_days: int = 14,
        comparison_code: str = "",
        comparison_mode: str = "days",
        previous_month: str = "",
        recent_month: str = "",
        stock_status: str = "all",
        transition_filter: str = "",
        sort_field: str = "",
        sort_dir: str = "",
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        with self.connect() as conn:
            if is_alert_month_mode(comparison_mode):
                payload = self._fetch_opportunity_pool_monthly(
                    conn,
                    filters,
                    previous_month=previous_month,
                    recent_month=recent_month,
                    opportunity_type=opportunity_type,
                    stock_status=stock_status,
                    transition_filter=transition_filter,
                )
            else:
                selected_code = normalize_alert_comparison_code(comparison_code, compare_days)
                compare_days = alert_compare_days_from_code(selected_code) or compare_days
                available_months = self._fetch_alert_month_options(conn)
                payload = self._fetch_opportunity_pool_snapshot(
                    conn,
                    filters,
                    comparison_code=selected_code,
                    compare_days=compare_days,
                    opportunity_type=opportunity_type,
                    stock_status=stock_status,
                    transition_filter=transition_filter,
                    available_months=available_months,
                )
                if payload is None:
                    payload = self._fetch_opportunity_pool_precomputed(
                        conn,
                        filters,
                        comparison_code=selected_code,
                        compare_days=compare_days,
                        opportunity_type=opportunity_type,
                        stock_status=stock_status,
                        transition_filter=transition_filter,
                    )

        total = len(payload["items"])
        self._sort_items(
            payload["items"],
            sort_field,
            sort_dir,
            {
                "label": "label",
                "score": "score",
                "msku": "msku",
                "store": "store",
                "country": "country",
                "daily_sales": "daily_sales",
                "scoped_revenue": "scoped_revenue",
                "rank_sessions": "rank_delta",
                "stock": "sellable_days",
                "ad": "tacos",
                "price": "current_price",
            },
            default=[("score", True), ("scoped_revenue", True), ("msku", False)],
        )
        safe_page_size = max(10, min(100, int(page_size or 20)))
        total_pages = max(1, math.ceil(total / safe_page_size))
        safe_page = min(max(1, int(page or 1)), total_pages)
        start = (safe_page - 1) * safe_page_size
        payload["total_count"] = total
        payload["total"] = total
        payload["page"] = safe_page
        payload["page_size"] = safe_page_size
        payload["total_pages"] = total_pages
        payload["items"] = payload["items"][start:start + safe_page_size]
        return payload

    def get_opportunities_export_payload(
        self,
        filters: dict[str, Any],
        opportunity_type: str = "all",
        compare_days: int = 14,
        comparison_code: str = "",
        comparison_mode: str = "days",
        previous_month: str = "",
        recent_month: str = "",
        stock_status: str = "all",
        transition_filter: str = "",
    ) -> dict[str, Any]:
        with self.connect() as conn:
            if is_alert_month_mode(comparison_mode):
                return self._fetch_opportunity_pool_monthly(
                    conn,
                    filters,
                    previous_month=previous_month,
                    recent_month=recent_month,
                    opportunity_type=opportunity_type,
                    stock_status=stock_status,
                    transition_filter=transition_filter,
                )
            selected_code = normalize_alert_comparison_code(comparison_code, compare_days)
            compare_days = alert_compare_days_from_code(selected_code) or compare_days
            payload = self._fetch_opportunity_pool_snapshot(
                conn,
                filters,
                comparison_code=selected_code,
                compare_days=compare_days,
                opportunity_type=opportunity_type,
                stock_status=stock_status,
                transition_filter=transition_filter,
            )
            if payload is not None:
                return payload
            return self._fetch_opportunity_pool_precomputed(
                conn,
                filters,
                comparison_code=selected_code,
                compare_days=compare_days,
                opportunity_type=opportunity_type,
                stock_status=stock_status,
                transition_filter=transition_filter,
            )

    def _fetch_opportunity_pool(
        self,
        conn,
        window: PeriodWindow,
        filters: dict[str, Any],
        compare_days: int = 14,
        opportunity_type: str = "all",
        stock_status: str = "all",
        transition_filter: str = "",
    ) -> dict[str, Any]:
        table = self._render_period_table(window.period_table)
        scoped_filters = dict(filters)
        scoped_filters["over_limit"] = scoped_filters.get("over_limit") or "no"
        where_sql, params = self._period_where(window, scoped_filters, alias="p")
        days = 30 if compare_days >= 30 else 14 if compare_days >= 14 else 7
        recent_end = window.end_date
        recent_start = recent_end - timedelta(days=days - 1)
        previous_end = recent_start - timedelta(days=1)
        previous_start = previous_end - timedelta(days=days - 1)
        params.update(
            {
                "recent_start": recent_start,
                "recent_end": recent_end,
                "previous_start": previous_start,
                "previous_end": previous_end,
            }
        )
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                select
                    p.item_key,
                    p.seller_sku_adj,
                    p.seller_name_new,
                    p.country,
                    p.sales_qty,
                    p.sales_amount,
                    p.order_gross_profit,
                    p.order_gross_margin,
                    p.daily_sales,
                    p.fba_sellable_inventory,
                    p.current_price,
                    p.limit_price,
                    p.limit_price_10,
                    p.over_limit_flag,
                    p.ad_spend,
                    p.ad_sales,
                    p.acos,
                    p.tacos,
                    sum(case when d.dt_date between %(recent_start)s and %(recent_end)s then d.sales_qty else 0 end) as recent_sales_qty,
                    sum(case when d.dt_date between %(previous_start)s and %(previous_end)s then d.sales_qty else 0 end) as previous_sales_qty,
                    sum(case when d.dt_date between %(recent_start)s and %(recent_end)s then d.sales_amount else 0 end) as recent_sales_amount,
                    sum(case when d.dt_date between %(previous_start)s and %(previous_end)s then d.sales_amount else 0 end) as previous_sales_amount,
                    sum(case when d.dt_date between %(recent_start)s and %(recent_end)s then d.order_gross_profit else 0 end) as recent_order_gross_profit,
                    sum(case when d.dt_date between %(previous_start)s and %(previous_end)s then d.order_gross_profit else 0 end) as previous_order_gross_profit,
                    sum(case when d.dt_date between %(recent_start)s and %(recent_end)s then d.sessions_total else 0 end) as recent_sessions,
                    sum(case when d.dt_date between %(previous_start)s and %(previous_end)s then d.sessions_total else 0 end) as previous_sessions,
                    avg(case when d.dt_date between %(recent_start)s and %(recent_end)s and d.ranking > 0 then d.ranking end) as recent_rank,
                    avg(case when d.dt_date between %(previous_start)s and %(previous_end)s and d.ranking > 0 then d.ranking end) as previous_rank
                from {table} p
                left join dashboard_product_performance_daily d
                  on d.item_key = p.item_key
                 and d.dt_date between %(previous_start)s and %(recent_end)s
                where {where_sql}
                  and coalesce(p.seller_sku_adj, '') <> ''
                  and (coalesce(p.sales_qty, 0) > 0 or coalesce(p.sales_amount, 0) > 0)
                group by p.item_key, p.seller_sku_adj, p.seller_name_new, p.country
                """,
                params,
            )
            rows = cursor.fetchall()

        items = [self._build_opportunity_item(row, days) for row in rows]
        return self._build_opportunity_payload(
            items,
            opportunity_type=opportunity_type,
            stock_status=stock_status,
            transition_filter=transition_filter,
            window=f"近{days}天 {format_day(recent_start)} ~ {format_day(recent_end)}",
            comparison_window=f"前{days}天 {format_day(previous_start)} ~ {format_day(previous_end)}",
            compare_days=days,
            comparison_code=f"d{days}",
            comparison_mode="days",
        )

    def _build_opportunity_payload(
        self,
        items: list[dict[str, Any]],
        *,
        opportunity_type: str,
        stock_status: str,
        transition_filter: str,
        window: str,
        comparison_window: str,
        compare_days: int,
        comparison_code: str,
        comparison_mode: str = "days",
        previous_month: str = "",
        recent_month: str = "",
        available_months: list[dict[str, Any]] | None = None,
        empty_text: str = "当前筛选下没有符合加码条件的机会 SKU。",
    ) -> dict[str, Any]:
        items = [item for item in items if item["opportunity_types"]]
        if opportunity_type != "all":
            items = [item for item in items if opportunity_type in item["opportunity_types"]]
        if stock_status == "enough":
            items = [item for item in items if item["stock_status"] == "enough"]
        elif stock_status == "short":
            items = [item for item in items if item["stock_status"] == "short"]
        items = self._apply_transition_filter(items, transition_filter)
        items.sort(key=lambda item: (-item["score"], -item["scoped_revenue"], item["msku"]))

        type_defs = self._opportunity_type_defs()
        summary = {item["key"]: 0 for item in type_defs if item["key"] != "all"}
        boost_revenue = 0.0
        for item in items:
            for key in item["opportunity_types"]:
                if key in summary:
                    summary[key] += 1
            boost_revenue += item["estimated_boost_revenue"]

        return {
            "items": items,
            "summary": summary,
            "analysis": self._build_opportunity_analysis(items, summary),
            "stats": {
                "total": len(items),
                "high_margin_scale": summary.get("high_margin_scale", 0),
                "rank_improve": summary.get("rank_improve", 0),
                "inventory_push": summary.get("inventory_push", 0),
                "estimated_boost_revenue": round(boost_revenue, 2),
            },
            "types": type_defs,
            "window": window,
            "comparison_window": comparison_window,
            "compare_days": compare_days,
            "comparison_code": comparison_code,
            "comparison_mode": comparison_mode,
            "comparison_type": comparison_mode,
            "previous_month": previous_month,
            "recent_month": recent_month,
            "available_comparisons": [
                {"code": "d7", "label": "近7天 vs 前7天", "type": "days"},
                {"code": "d14", "label": "近14天 vs 前14天", "type": "days"},
                {"code": "d30", "label": "近30天 vs 前30天", "type": "days"},
                {"code": "d60", "label": "近60天 vs 前60天", "type": "days"},
                {"code": "d90", "label": "近90天 vs 前90天", "type": "days"},
            ],
            "available_months": available_months or [],
            "empty_text": empty_text,
        }


    def _latest_opportunity_comparison_snapshot(self, conn, comparison_code: str) -> date | None:
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    f"""
                    select max(snapshot_date) as snapshot_date
                    from {render_sql(OPPORTUNITY_COMPARISON_TABLE, self.schemas)}
                    where comparison_code = %(comparison_code)s
                    """,
                    {"comparison_code": comparison_code},
                )
                row = cursor.fetchone() or {}
            return row.get("snapshot_date")
        except pymysql.err.ProgrammingError as exc:
            if exc.args and exc.args[0] == 1146:
                return None
            raise

    def _fetch_opportunity_pool_snapshot(
        self,
        conn,
        filters: dict[str, Any],
        comparison_code: str,
        compare_days: int,
        opportunity_type: str = "all",
        stock_status: str = "all",
        transition_filter: str = "",
        comparison_mode: str = "days",
        previous_month: str = "",
        recent_month: str = "",
        available_months: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        snapshot_date = self._latest_opportunity_comparison_snapshot(conn, comparison_code)
        if not snapshot_date:
            return None

        filter_sql, params = self._filter_clause(filters, alias="o")
        params.update({"snapshot_date": snapshot_date, "comparison_code": comparison_code})
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    f"""
                    select o.*
                    from {render_sql(OPPORTUNITY_COMPARISON_TABLE, self.schemas)} o
                    where o.snapshot_date = %(snapshot_date)s
                      and o.comparison_code = %(comparison_code)s
                      and o.filter_flag = 1
                      and {filter_sql}
                    order by o.score desc, o.recent_sales_amount desc, o.seller_sku_adj
                    """,
                    params,
                )
                rows = cursor.fetchall()
        except pymysql.err.ProgrammingError as exc:
            if exc.args and exc.args[0] == 1146:
                return None
            raise

        items = [self._build_precomputed_opportunity_item(row) for row in rows]
        first_row = rows[0] if rows else {}
        return self._build_opportunity_payload(
            items,
            opportunity_type=opportunity_type,
            stock_status=stock_status,
            transition_filter=transition_filter,
            window=self._opportunity_window_text(first_row, recent=True, fallback=f"近{compare_days}天"),
            comparison_window=self._opportunity_window_text(first_row, recent=False, fallback=f"前{compare_days}天"),
            compare_days=compare_days,
            comparison_code=comparison_code,
            comparison_mode=comparison_mode,
            previous_month=previous_month or str(first_row.get("previous_month") or ""),
            recent_month=recent_month or str(first_row.get("recent_month") or ""),
            available_months=available_months,
        )

    def _opportunity_window_text(self, row: dict[str, Any], recent: bool, fallback: str = "") -> str:
        if not row:
            return fallback
        if str(row.get("comparison_mode") or "") == "month":
            month = row.get("recent_month") if recent else row.get("previous_month")
            prefix = "观察月份" if recent else "对比月份"
            return f"{prefix} {month}" if month else fallback
        start = row.get("recent_start") if recent else row.get("previous_start")
        end = row.get("recent_end") if recent else row.get("previous_end")
        prefix = "观察" if recent else "对比"
        if start and end:
            return f"{prefix} {format_day(start)} ~ {format_day(end)}"
        return fallback

    def _build_precomputed_opportunity_item(self, row: dict[str, Any]) -> dict[str, Any]:
        primary_type = str(row.get("primary_type") or "observe")
        types = [item for item in str(row.get("opportunity_types") or "").split(",") if item]
        if not types and primary_type != "observe":
            types = [primary_type]
        comparison_mode = str(row.get("comparison_mode") or "days")
        previous_qty = to_float(row.get("previous_sales_qty"))
        recent_qty = to_float(row.get("recent_sales_qty"))
        previous_daily_sales = to_float(row.get("previous_daily_sales"))
        recent_daily_sales = to_float(row.get("recent_daily_sales"))
        sales_change_rate = to_float(row.get("sales_change_rate"))
        previous_rank_raw = row.get("previous_rank")
        recent_rank_raw = row.get("recent_rank")
        previous_rank = int(round(to_float(previous_rank_raw))) if previous_rank_raw is not None else None
        recent_rank = int(round(to_float(recent_rank_raw))) if recent_rank_raw is not None else None
        recent_sales_amount = to_float(row.get("recent_sales_amount"))
        recent_profit = to_float(row.get("recent_order_gross_profit"))
        margin = to_float(row.get("recent_margin"))
        previous_margin_raw = row.get("previous_margin")
        previous_margin = to_float(previous_margin_raw) if previous_margin_raw is not None else None
        recent_margin_raw = row.get("recent_margin")
        recent_margin = to_float(recent_margin_raw) if recent_margin_raw is not None else None
        sales_text = (
            f"日均 {recent_daily_sales:.2f} / {previous_daily_sales:.2f}（总量 {recent_qty:.0f} / {previous_qty:.0f}，{sales_change_rate:+.1%}）"
            if comparison_mode == "month"
            else f"{recent_qty:.0f} / {previous_qty:.0f} ({sales_change_rate:+.1%})"
        )
        return {
            "type": primary_type,
            "opportunity_types": types,
            "label": self._opportunity_label(primary_type),
            "score": to_int(row.get("score")),
            "msku": str(row.get("seller_sku_adj") or "-"),
            "store": str(row.get("seller_name_new") or "-"),
            "country": str(row.get("country") or "-"),
            "keyword": str(row.get("seller_sku_adj") or ""),
            "daily_sales": round(recent_daily_sales, 2),
            "sales_change_rate": round(sales_change_rate, 4),
            "recent_qty": round(recent_qty, 2),
            "previous_qty": round(previous_qty, 2),
            "sales_text": sales_text,
            "scoped_revenue": round(recent_sales_amount, 2),
            "profit": round(recent_profit, 2),
            "margin": round(margin, 4),
            "previous_margin": round(previous_margin, 4) if previous_margin is not None else None,
            "recent_margin": round(recent_margin, 4) if recent_margin is not None else None,
            "previous_margin_layer": self._margin_layer(previous_margin),
            "recent_margin_layer": self._margin_layer(recent_margin),
            "previous_rank": previous_rank,
            "recent_rank": recent_rank,
            "previous_rank_layer": self._rank_layer(previous_rank),
            "recent_rank_layer": self._rank_layer(recent_rank),
            "rank_text": f"{previous_rank or '—'} -> {recent_rank or '—'}",
            "rank_delta": to_float(row.get("rank_delta")),
            "recent_sessions": 0,
            "conversion": 0,
            "fba_sellable_inventory": round(to_float(row.get("fba_sellable_inventory"))),
            "sellable_days": round(to_float(row.get("sellable_days")), 1),
            "stock_status": str(row.get("stock_status") or "short"),
            "acos": round(to_float(row.get("acos")), 4),
            "tacos": round(to_float(row.get("tacos")), 4),
            "ad_spend": round(to_float(row.get("ad_spend")), 2),
            "current_price": round(to_float(row.get("current_price")), 2),
            "limit_price_35": round(to_float(row.get("limit_price")), 2),
            "limit_price_10": round(to_float(row.get("limit_price_10")), 2),
            "over_limit": bool(row.get("over_limit_flag")),
            "estimated_boost_revenue": round(to_float(row.get("estimated_boost_revenue")), 2),
            "suggested_action": self._opportunity_action(primary_type),
        }

    def _fetch_opportunity_pool_precomputed(
        self,
        conn,
        filters: dict[str, Any],
        comparison_code: str,
        compare_days: int,
        opportunity_type: str = "all",
        stock_status: str = "all",
        transition_filter: str = "",
    ) -> dict[str, Any]:
        snapshot_date = self._latest_alert_comparison_snapshot(conn, comparison_code)
        if not snapshot_date:
            return self._build_opportunity_payload(
                [],
                opportunity_type=opportunity_type,
                stock_status=stock_status,
                transition_filter=transition_filter,
                window="",
                comparison_window="",
                compare_days=compare_days,
                comparison_code=comparison_code,
                empty_text="当前比较口径暂无机会数据。",
            )

        period_snapshot_date = self._get_latest_snapshot_date(conn)
        period_table = self._render_period_table(PERIOD_PRESET_TABLES["last_90_days"])
        filter_sql, params = self._filter_clause(filters, alias="a")
        params.update({"snapshot_date": snapshot_date, "comparison_code": comparison_code, "period_snapshot_date": period_snapshot_date})
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                select
                    a.item_key,
                    a.seller_sku_adj,
                    a.seller_name_new,
                    a.country,
                    a.recent_sales_qty as sales_qty,
                    a.recent_sales_amount as sales_amount,
                    a.recent_order_gross_profit as order_gross_profit,
                    a.recent_margin as order_gross_margin,
                    a.recent_daily_sales as daily_sales,
                    coalesce(a.fba_sellable_inventory, 0) as fba_sellable_inventory,
                    coalesce(p.current_price, 0) as current_price,
                    coalesce(p.limit_price, 0) as limit_price,
                    coalesce(p.limit_price_10, 0) as limit_price_10,
                    coalesce(p.over_limit_flag, a.over_limit_flag, 0) as over_limit_flag,
                    coalesce(p.ad_spend, 0) as ad_spend,
                    coalesce(p.ad_sales, 0) as ad_sales,
                    coalesce(p.acos, 0) as acos,
                    coalesce(p.tacos, 0) as tacos,
                    a.recent_sales_qty as recent_sales_qty,
                    a.previous_sales_qty as previous_sales_qty,
                    a.recent_sales_amount as recent_sales_amount,
                    a.previous_sales_amount as previous_sales_amount,
                    a.recent_daily_sales as recent_daily_sales,
                    a.previous_daily_sales as previous_daily_sales,
                    a.recent_order_gross_profit as recent_order_gross_profit,
                    a.previous_order_gross_profit as previous_order_gross_profit,
                    a.recent_margin as recent_margin,
                    a.previous_margin as previous_margin,
                    a.recent_rank as recent_rank,
                    a.previous_rank as previous_rank,
                    0 as recent_sessions,
                    0 as previous_sessions,
                    'days' as comparison_type
                from {render_sql(ALERT_COMPARISON_TABLE, self.schemas)} a
                left join {period_table} p
                  on p.snapshot_date = %(period_snapshot_date)s
                 and p.item_key = a.item_key
                where a.snapshot_date = %(snapshot_date)s
                  and a.comparison_code = %(comparison_code)s
                  and a.filter_flag = 1
                  and {filter_sql}
                """,
                params,
            )
            rows = cursor.fetchall()

        items = [self._build_opportunity_item(row, compare_days) for row in rows]
        return self._build_opportunity_payload(
            items,
            opportunity_type=opportunity_type,
            stock_status=stock_status,
            transition_filter=transition_filter,
            window=f"近{compare_days}天",
            comparison_window=f"前{compare_days}天",
            compare_days=compare_days,
            comparison_code=comparison_code,
            comparison_mode="days",
        )

    def _fetch_opportunity_pool_monthly(
        self,
        conn,
        filters: dict[str, Any],
        previous_month: str = "",
        recent_month: str = "",
        opportunity_type: str = "all",
        stock_status: str = "all",
        transition_filter: str = "",
    ) -> dict[str, Any]:
        snapshot_date = self._latest_alert_monthly_snapshot(conn)
        available_months = self._fetch_alert_month_options(conn, snapshot_date)
        previous_month, recent_month = self._resolve_alert_month_pair(available_months, previous_month, recent_month)
        comparison_code = f"{previous_month}_vs_{recent_month}" if previous_month and recent_month else ""
        if comparison_code:
            payload = self._fetch_opportunity_pool_snapshot(
                conn,
                filters,
                comparison_code=comparison_code,
                compare_days=0,
                opportunity_type=opportunity_type,
                stock_status=stock_status,
                transition_filter=transition_filter,
                comparison_mode="month",
                previous_month=previous_month,
                recent_month=recent_month,
                available_months=available_months,
            )
            if payload is not None:
                return payload
        if not snapshot_date or not previous_month or not recent_month:
            return self._build_opportunity_payload(
                [],
                opportunity_type=opportunity_type,
                stock_status=stock_status,
                transition_filter=transition_filter,
                window="",
                comparison_window="",
                compare_days=0,
                comparison_code="",
                comparison_mode="month",
                previous_month=previous_month,
                recent_month=recent_month,
                available_months=available_months,
                empty_text="当前月度对比暂无机会数据。",
            )

        period_snapshot_date = self._get_latest_snapshot_date(conn)
        period_table = self._render_period_table(PERIOD_PRESET_TABLES["last_90_days"])
        filter_sql, params = self._filter_clause(filters, alias="a")
        params.update({
            "snapshot_date": snapshot_date,
            "previous_month": previous_month,
            "recent_month": recent_month,
            "period_snapshot_date": period_snapshot_date,
        })
        monthly_table = render_sql(ALERT_MONTHLY_METRIC_TABLE, self.schemas)
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                with joined as (
                    select
                        coalesce(r.item_key, p.item_key) as item_key,
                        coalesce(r.seller_name_new, p.seller_name_new) as seller_name_new,
                        coalesce(r.seller_name, p.seller_name) as seller_name,
                        coalesce(r.seller_sku_adj, p.seller_sku_adj) as seller_sku_adj,
                        coalesce(r.country_category, p.country_category) as country_category,
                        coalesce(r.country, p.country) as country,
                        coalesce(r.local_sku, p.local_sku) as local_sku,
                        coalesce(r.filter_flag, p.filter_flag, 1) as filter_flag,
                        coalesce(r.over_limit_flag, p.over_limit_flag, 0) as over_limit_flag,
                        coalesce(r.daily_sales_band, '日销 0') as daily_sales_band,
                        coalesce(r.margin_band, p.margin_band, '毛利率 <0%') as margin_band,
                        coalesce(r.data_start, p.data_start) as recent_start,
                        coalesce(r.data_end, p.data_end) as recent_end,
                        coalesce(r.stat_days, 0) as recent_days,
                        coalesce(p.data_start, r.data_start) as previous_start,
                        coalesce(p.data_end, r.data_end) as previous_end,
                        coalesce(p.stat_days, 0) as previous_days,
                        coalesce(r.sales_qty, 0) as recent_sales_qty,
                        coalesce(p.sales_qty, 0) as previous_sales_qty,
                        coalesce(r.daily_sales, 0) as recent_daily_sales,
                        coalesce(p.daily_sales, 0) as previous_daily_sales,
                        coalesce(r.sales_amount, 0) as recent_sales_amount,
                        coalesce(p.sales_amount, 0) as previous_sales_amount,
                        coalesce(r.order_gross_profit, 0) as recent_order_gross_profit,
                        coalesce(p.order_gross_profit, 0) as previous_order_gross_profit,
                        r.margin as recent_margin,
                        p.margin as previous_margin,
                        r.avg_rank as recent_rank,
                        p.avg_rank as previous_rank,
                        coalesce(r.fba_sellable_inventory, p.fba_sellable_inventory, 0) as fba_sellable_inventory
                    from {monthly_table} r
                    left join {monthly_table} p
                      on p.snapshot_date = r.snapshot_date
                     and p.item_key = r.item_key
                     and p.month_code = %(previous_month)s
                    where r.snapshot_date = %(snapshot_date)s
                      and r.month_code = %(recent_month)s
                    union all
                    select
                        p.item_key, p.seller_name_new, p.seller_name, p.seller_sku_adj, p.country_category, p.country, p.local_sku,
                        p.filter_flag, p.over_limit_flag, '日销 0', p.margin_band,
                        p.data_start, p.data_end, 0,
                        p.data_start, p.data_end, p.stat_days,
                        0, p.sales_qty, 0, p.daily_sales, 0, p.sales_amount, 0, p.order_gross_profit,
                        null, p.margin, null, p.avg_rank, p.fba_sellable_inventory
                    from {monthly_table} p
                    left join {monthly_table} r
                      on r.snapshot_date = p.snapshot_date
                     and r.item_key = p.item_key
                     and r.month_code = %(recent_month)s
                    where p.snapshot_date = %(snapshot_date)s
                      and p.month_code = %(previous_month)s
                      and r.item_key is null
                )
                select
                    j.*,
                    coalesce(ps.current_price, 0) as current_price,
                    coalesce(ps.limit_price, 0) as limit_price,
                    coalesce(ps.limit_price_10, 0) as limit_price_10,
                    coalesce(ps.over_limit_flag, j.over_limit_flag, 0) as over_limit_flag,
                    coalesce(ps.ad_spend, 0) as ad_spend,
                    coalesce(ps.ad_sales, 0) as ad_sales,
                    coalesce(ps.acos, 0) as acos,
                    coalesce(ps.tacos, 0) as tacos,
                    0 as recent_sessions,
                    0 as previous_sessions,
                    'month' as comparison_type
                from joined j
                left join {period_table} ps
                  on ps.snapshot_date = %(period_snapshot_date)s
                 and ps.item_key = j.item_key
                where j.filter_flag = 1
                  and {filter_sql}
                """,
                params,
            )
            rows = cursor.fetchall()

        items = [self._build_opportunity_item(row, 0) for row in rows]
        return self._build_opportunity_payload(
            items,
            opportunity_type=opportunity_type,
            stock_status=stock_status,
            transition_filter=transition_filter,
            window=f"观察月份 {recent_month}",
            comparison_window=f"对比月份 {previous_month}",
            compare_days=0,
            comparison_code=f"{previous_month}_vs_{recent_month}",
            comparison_mode="month",
            previous_month=previous_month,
            recent_month=recent_month,
            available_months=available_months,
        )

    def _build_opportunity_analysis(self, items: list[dict[str, Any]], summary: dict[str, int]) -> dict[str, Any]:
        labels = {item["key"]: item["label"] for item in self._opportunity_type_defs()}
        margin_layers = MARGIN_TRANSITION_LAYERS
        rank_layers = ["无排名", "1-50", "51-100", "101-200", "201-500", ">500"]
        score_bands = [("0-40", 0, 40), ("40-60", 40, 60), ("60-80", 60, 80), ("80-100", 80, 101)]
        stock_bands = [("<14天", 0, 14), ("14-21天", 14, 21), ("21-60天", 21, 60), (">60天", 60, float("inf"))]
        return {
            "type_distribution": self._type_distribution(summary, labels, len(items)),
            "site_ranking": self._top_dimension(items, "country", "estimated_boost_revenue"),
            "store_ranking": self._top_dimension(items, "store", "estimated_boost_revenue"),
            "margin_transition": self._transition_analysis(items, "previous_margin_layer", "recent_margin_layer", margin_layers, margin_layers),
            "rank_transition": self._transition_analysis(items, "previous_rank_layer", "recent_rank_layer", rank_layers, list(reversed(rank_layers))),
            "score_distribution": [
                {"label": label, "count": sum(1 for item in items if low <= to_float(item.get("score")) < high)}
                for label, low, high in score_bands
            ],
            "boost_ranking": self._top_dimension(items, "country", "estimated_boost_revenue"),
            "stock_distribution": [
                {"label": label, "count": sum(1 for item in items if low <= to_float(item.get("sellable_days")) < high)}
                for label, low, high in stock_bands
            ],
            "opportunity_scatter": [
                {
                    "name": item.get("msku"),
                    "type": item.get("type"),
                    "type_label": item.get("label"),
                    "margin": item.get("margin", 0),
                    "daily_sales": item.get("daily_sales", 0),
                    "estimated_boost_revenue": item.get("estimated_boost_revenue", 0),
                }
                for item in items[:1000]
            ],
        }

    def _opportunity_type_defs(self) -> list[dict[str, str]]:
        return [
            {"key": "all", "label": "全部机会", "rule": "展示所有满足机会规则的 SKU，按机会分从高到低排序。"},
            {"key": "high_margin_scale", "label": "高毛利可放量", "rule": "毛利率不低于25%，日销不低于1，可售天数不低于21天，且未超限价。"},
            {"key": "rank_improve", "label": "排名改善", "rule": "近 N 天平均排名较前 N 天改善至少5名，且改善幅度不低于20%。"},
            {"key": "inventory_push", "label": "库存充足待推", "rule": "可售天数不低于30天，毛利率不低于15%，日销不低于0.5。"},
            {"key": "low_sales_high_margin", "label": "低销高毛利", "rule": "毛利率不低于35%，日销低于1，可售天数不低于21天。"},
            {"key": "ad_efficiency", "label": "广告效率可加码", "rule": "TACOS不高于5%或ACOS不高于20%，毛利率不低于20%，且有销售或广告表现。"},
        ]

    def _build_opportunity_item(self, row: dict[str, Any], compare_days: int) -> dict[str, Any]:
        comparison_type = str(row.get("comparison_type") or "days")
        sales_qty = to_float(row.get("sales_qty"))
        sales_amount = to_float(row.get("sales_amount"))
        profit = to_float(row.get("order_gross_profit"))
        margin = to_float(row.get("order_gross_margin", row.get("recent_margin")))
        daily_sales = to_float(row.get("daily_sales"))
        fba_sellable = to_float(row.get("fba_sellable_inventory"))
        sellable_days = fba_sellable / daily_sales if daily_sales > 0 else 0.0
        previous_qty = to_float(row.get("previous_sales_qty"))
        recent_qty = to_float(row.get("recent_sales_qty"))
        previous_daily_sales = to_float(row.get("previous_daily_sales"))
        recent_daily_sales = to_float(row.get("recent_daily_sales"))
        if comparison_type in {"month", "month_to_date"}:
            sales_change_rate = (recent_daily_sales - previous_daily_sales) / previous_daily_sales if previous_daily_sales else (1.0 if recent_daily_sales > 0 else 0.0)
        else:
            sales_change_rate = (recent_qty - previous_qty) / previous_qty if previous_qty else (1.0 if recent_qty > 0 else 0.0)
        previous_sessions = to_float(row.get("previous_sessions"))
        recent_sessions = to_float(row.get("recent_sessions"))
        sessions_change_rate = (recent_sessions - previous_sessions) / previous_sessions if previous_sessions else (1.0 if recent_sessions > 0 else 0.0)
        previous_rank_raw = row.get("previous_rank")
        recent_rank_raw = row.get("recent_rank")
        previous_rank = int(round(to_float(previous_rank_raw))) if previous_rank_raw is not None else None
        recent_rank = int(round(to_float(recent_rank_raw))) if recent_rank_raw is not None else None
        previous_sales_amount = to_float(row.get("previous_sales_amount"))
        recent_sales_amount = to_float(row.get("recent_sales_amount"))
        previous_margin = (
            to_float(row.get("previous_order_gross_profit")) / previous_sales_amount
            if previous_sales_amount
            else None
        )
        recent_margin = (
            to_float(row.get("recent_order_gross_profit")) / recent_sales_amount
            if recent_sales_amount
            else None
        )
        rank_delta = (previous_rank - recent_rank) if previous_rank is not None and recent_rank is not None else 0
        rank_improve_ratio = (rank_delta / previous_rank) if previous_rank else 0.0
        ad_spend = to_float(row.get("ad_spend"))
        ad_sales = to_float(row.get("ad_sales"))
        acos = to_float(row.get("acos"))
        tacos = to_float(row.get("tacos"))
        over_limit = bool(row.get("current_over_limit_flag", row.get("over_limit_flag")))

        types: list[str] = []
        if margin >= 0.25 and daily_sales >= 1 and sellable_days >= 21 and not over_limit:
            types.append("high_margin_scale")
        if rank_delta >= 5 and rank_improve_ratio >= 0.20 and sellable_days >= 14:
            types.append("rank_improve")
        if sellable_days >= 30 and margin >= 0.15 and daily_sales >= 0.5 and not over_limit:
            types.append("inventory_push")
        if margin >= 0.35 and daily_sales < 1 and sellable_days >= 21 and not over_limit:
            types.append("low_sales_high_margin")
        if (tacos <= 0.05 or (acos > 0 and acos <= 0.20)) and margin >= 0.20 and (sales_amount > 0 or ad_spend > 0):
            types.append("ad_efficiency")

        stock_status = "enough" if sellable_days >= 21 else "short"
        score = self._opportunity_score(
            margin=margin,
            daily_sales=daily_sales,
            sales_amount=sales_amount,
            sales_change_rate=sales_change_rate,
            rank_improve_ratio=rank_improve_ratio,
            sessions_change_rate=sessions_change_rate,
            sellable_days=sellable_days,
            over_limit=over_limit,
            tacos=tacos,
        )
        primary_type = types[0] if types else "observe"
        avg_price = sales_amount / sales_qty if sales_qty else 0
        estimated_boost_revenue = round(max(daily_sales, 0) * min(max(sellable_days, 0), 30) * 0.15 * avg_price, 2)
        sales_text = (
            f"日均 {recent_daily_sales:.2f} / {previous_daily_sales:.2f}（总量 {recent_qty:.0f} / {previous_qty:.0f}，{sales_change_rate:+.1%}）"
            if comparison_type in {"month", "month_to_date"}
            else f"{recent_qty:.0f} / {previous_qty:.0f} ({sales_change_rate:+.1%})"
        )
        return {
            "type": primary_type,
            "opportunity_types": types,
            "label": self._opportunity_label(primary_type),
            "score": score,
            "msku": str(row.get("seller_sku_adj") or "-"),
            "store": str(row.get("seller_name_new") or "-"),
            "country": str(row.get("country") or "-"),
            "keyword": str(row.get("seller_sku_adj") or ""),
            "daily_sales": round(daily_sales, 2),
            "sales_change_rate": round(sales_change_rate, 4),
            "recent_qty": round(recent_qty, 2),
            "previous_qty": round(previous_qty, 2),
            "sales_text": sales_text,
            "scoped_revenue": round(sales_amount, 2),
            "profit": round(profit, 2),
            "margin": round(margin, 4),
            "previous_margin": round(previous_margin, 4) if previous_margin is not None else None,
            "recent_margin": round(recent_margin, 4) if recent_margin is not None else None,
            "previous_margin_layer": self._margin_layer(previous_margin),
            "recent_margin_layer": self._margin_layer(recent_margin),
            "previous_rank": previous_rank,
            "recent_rank": recent_rank,
            "previous_rank_layer": self._rank_layer(previous_rank),
            "recent_rank_layer": self._rank_layer(recent_rank),
            "rank_text": f"{previous_rank or '—'} -> {recent_rank or '—'}",
            "rank_delta": rank_delta,
            "recent_sessions": round(recent_sessions),
            "conversion": round(recent_qty / recent_sessions, 4) if recent_sessions else 0,
            "fba_sellable_inventory": round(fba_sellable),
            "sellable_days": round(sellable_days, 1),
            "stock_status": stock_status,
            "acos": round(acos, 4),
            "tacos": round(tacos, 4),
            "ad_spend": round(ad_spend, 2),
            "current_price": round(to_float(row.get("current_price")), 2),
            "limit_price_35": round(to_float(row.get("limit_price")), 2),
            "limit_price_10": round(to_float(row.get("limit_price_10")), 2),
            "over_limit": over_limit,
            "estimated_boost_revenue": estimated_boost_revenue,
            "suggested_action": self._opportunity_action(primary_type),
        }
    def _opportunity_score(
        self,
        margin: float,
        daily_sales: float,
        sales_amount: float,
        sales_change_rate: float,
        rank_improve_ratio: float,
        sessions_change_rate: float,
        sellable_days: float,
        over_limit: bool,
        tacos: float,
    ) -> int:
        margin_score = min(max(margin, 0) / 0.35, 1) * 25
        sales_score = (min(max(sales_change_rate, 0), 1) * 0.4 + min(daily_sales / 5, 1) * 0.35 + min(sales_amount / 50000, 1) * 0.25) * 25
        traffic_score = (min(max(rank_improve_ratio, 0), 0.5) / 0.5 * 0.55 + min(max(sessions_change_rate, 0), 1) * 0.45) * 20
        if sellable_days < 14:
            stock_score = 0
        elif sellable_days <= 60:
            stock_score = min((sellable_days - 14) / 46, 1) * 20
        else:
            stock_score = 18
        risk_penalty = 0
        if over_limit:
            risk_penalty += 4
        if tacos > 0.12:
            risk_penalty += 3
        if sellable_days < 14:
            risk_penalty += 2
        if margin < 0.15:
            risk_penalty += 1
        return max(0, min(100, int(round(margin_score + sales_score + traffic_score + stock_score - risk_penalty))))

    def _opportunity_label(self, key: str) -> str:
        return {
            "high_margin_scale": "高毛利可放量",
            "rank_improve": "排名改善",
            "inventory_push": "库存充足待推",
            "low_sales_high_margin": "低销高毛利",
            "ad_efficiency": "广告效率可加码",
        }.get(key, "机会观察")

    def _opportunity_action(self, key: str) -> str:
        return {
            "high_margin_scale": "建议加广告或重点推款",
            "rank_improve": "建议观察排名趋势并加资源承接",
            "inventory_push": "建议做促销、广告或调价测试",
            "low_sales_high_margin": "建议测试降价或提高曝光",
            "ad_efficiency": "建议提高预算或扩词",
        }.get(key, "建议人工复核后再处理")
