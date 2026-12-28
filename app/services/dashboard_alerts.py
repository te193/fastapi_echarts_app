"""Daily and monthly alert views, comparison windows and summary metrics."""
from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any
import pymysql
from dashboard_core.database import render_sql
from .dashboard_values import (
    ALERT_COMPARISON_TABLE, ALERT_MONTHLY_METRIC_TABLE, MARGIN_TRANSITION_LAYERS, PeriodWindow,
    alert_compare_days_from_code, compact_amount, format_day, is_alert_month_mode,
    normalize_alert_comparison_code, normalize_alert_month_code, to_float, to_int,
)


class AlertQueries:
    def get_alerts_payload(
        self,
        filters: dict[str, Any],
        alert_type: str = "all",
        compare_days: int = 7,
        comparison_code: str = "",
        comparison_mode: str = "days",
        previous_month: str = "",
        recent_month: str = "",
        sales_trend: str = "all",
        rank_trend: str = "all",
        margin_status: str = "all",
        stock_status: str = "all",
        transition_filter: str = "",
        sort_field: str = "",
        sort_dir: str = "",
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        with self.connect() as conn:
            window = self._resolve_window(conn, filters)
            payload = self._fetch_alert_center(
                conn,
                window,
                filters,
                compare_days=compare_days,
                comparison_code=comparison_code,
                comparison_mode=comparison_mode,
                previous_month=previous_month,
                recent_month=recent_month,
                alert_type=alert_type,
                sales_trend=sales_trend,
                rank_trend=rank_trend,
                margin_status=margin_status,
                stock_status=stock_status,
                transition_filter=transition_filter,
            )

        payload["total_count"] = len(payload["items"])
        self._sort_items(
            payload["items"],
            sort_field,
            sort_dir,
            {
                "label": "label",
                "title": "title",
                "store": "store",
                "country": "country",
                "sales_text": "recent_qty",
                "recent_qty": "recent_qty",
                "recent_daily_sales": "recent_daily_sales",
                "previous_qty": "previous_qty",
                "previous_daily_sales": "previous_daily_sales",
                "rank_text": "rank_delta",
                "margin_text": "recent_margin",
                "stock_text": "sellable_days",
            },
            default=[("priority", False), ("title", False)],
        )
        total = len(payload["items"])
        safe_page_size = max(10, min(100, int(page_size or 20)))
        total_pages = max(1, math.ceil(total / safe_page_size))
        safe_page = min(max(1, int(page or 1)), total_pages)
        start = (safe_page - 1) * safe_page_size
        payload["items"] = payload["items"][start:start + safe_page_size]
        payload["total"] = total
        payload["page"] = safe_page
        payload["page_size"] = safe_page_size
        payload["total_pages"] = total_pages
        valid_types = {"sales_drop", "margin_low", "rank_drop", "stock_short"}
        payload["selected_type"] = alert_type if alert_type in valid_types else "all"
        payload["rules"] = [
            {"type": "sales_drop", "label": "销量下滑", "rule": f"近{payload.get('compare_days', compare_days)}天销量较前一周期下滑超过30%，且前一周期销量不少于10。"},
            {"type": "margin_low", "label": "低毛利", "rule": "当前筛选周期销售额不少于1000，订单毛利率低于8%。"},
            {"type": "rank_drop", "label": "排名下滑", "rule": f"近{payload.get('compare_days', compare_days)}天平均排名较前一周期下滑至少5名，且下滑幅度不少于20%。"},
            {"type": "stock_short", "label": "库存偏低", "rule": "日销不少于1，FBA可售库存按当前日销测算不足14天。"},
        ]
        return payload

    def get_alerts_export_payload(
        self,
        filters: dict[str, Any],
        alert_type: str = "all",
        compare_days: int = 7,
        comparison_code: str = "",
        comparison_mode: str = "days",
        previous_month: str = "",
        recent_month: str = "",
        sales_trend: str = "all",
        rank_trend: str = "all",
        margin_status: str = "all",
        stock_status: str = "all",
        transition_filter: str = "",
    ) -> dict[str, Any]:
        with self.connect() as conn:
            window = self._resolve_window(conn, filters)
            payload = self._fetch_alert_center(
                conn,
                window,
                filters,
                compare_days=compare_days,
                comparison_code=comparison_code,
                comparison_mode=comparison_mode,
                previous_month=previous_month,
                recent_month=recent_month,
                alert_type=alert_type,
                sales_trend=sales_trend,
                rank_trend=rank_trend,
                margin_status=margin_status,
                stock_status=stock_status,
                transition_filter=transition_filter,
            )
        return {
            "items": payload["items"],
            "window": payload["window"],
            "comparison_window": payload["comparison_window"],
            "compare_days": payload["compare_days"],
            "comparison_code": payload.get("comparison_code"),
            "comparison_type": payload.get("comparison_type"),
            "comparison_label": payload.get("comparison_label"),
            "comparison_mode": payload.get("comparison_mode"),
            "previous_month": payload.get("previous_month"),
            "recent_month": payload.get("recent_month"),
        }

    def _fetch_alert_center(
        self,
        conn,
        window: PeriodWindow,
        filters: dict[str, Any],
        compare_days: int = 7,
        comparison_code: str = "",
        comparison_mode: str = "days",
        previous_month: str = "",
        recent_month: str = "",
        alert_type: str = "all",
        sales_trend: str = "all",
        rank_trend: str = "all",
        margin_status: str = "all",
        stock_status: str = "all",
        transition_filter: str = "",
    ) -> dict[str, Any]:
        if is_alert_month_mode(comparison_mode):
            return self._fetch_alert_center_monthly(
                conn,
                filters,
                previous_month=previous_month,
                recent_month=recent_month,
                alert_type=alert_type,
                sales_trend=sales_trend,
                rank_trend=rank_trend,
                margin_status=margin_status,
                stock_status=stock_status,
                transition_filter=transition_filter,
            )

        analysis_focus_type = self._alert_analysis_focus_type(alert_type, sales_trend, rank_trend, margin_status, stock_status)
        selected_code = normalize_alert_comparison_code(comparison_code, compare_days)
        rendered_table = render_sql(ALERT_COMPARISON_TABLE, self.schemas)
        snapshot_date = self._latest_alert_comparison_snapshot(conn, selected_code)
        options = self._fetch_alert_comparison_options(conn, snapshot_date)
        available_months = self._fetch_alert_month_options(conn)
        compare_days = alert_compare_days_from_code(selected_code) or compare_days
        empty_summary = {"sales_drop": 0, "margin_low": 0, "rank_drop": 0, "stock_short": 0}
        if not snapshot_date:
            return {
                "items": [],
                "summary": empty_summary,
                "analysis": self._build_alert_analysis([], empty_summary, analysis_focus_type),
                "window": "",
                "comparison_window": "",
                "compare_days": compare_days,
                "comparison_code": selected_code,
                "comparison_type": "days" if selected_code.startswith("d") else "month_to_date",
                "comparison_label": selected_code,
                "available_comparisons": options,
                "comparison_mode": "days",
                "available_months": available_months,
                "empty_text": "当前还没有预警预计算数据，请先运行每日 ETL。",
            }

        filter_sql, params = self._filter_clause(filters, alias="a")
        params.update({"snapshot_date": snapshot_date, "comparison_code": selected_code})
        items: list[dict[str, Any]] = []
        first_row: dict[str, Any] = {}

        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    f"""
                    select a.*
                    from {rendered_table} a
                    where a.snapshot_date = %(snapshot_date)s
                      and a.comparison_code = %(comparison_code)s
                      and a.has_alert = 1
                      and {filter_sql}
                    """,
                    params,
                )
                for row in cursor.fetchall():
                    if not first_row:
                        first_row = row
                    items.append(self._build_precomputed_alert_item(row))

                if not first_row:
                    cursor.execute(
                        f"""
                        select a.*
                        from {rendered_table} a
                        where a.snapshot_date = %(snapshot_date)s
                          and a.comparison_code = %(comparison_code)s
                        limit 1
                        """,
                        {"snapshot_date": snapshot_date, "comparison_code": selected_code},
                    )
                    first_row = cursor.fetchone() or {}
        except pymysql.err.ProgrammingError as exc:
            if exc.args and exc.args[0] == 1146:
                return self._fetch_alert_center_legacy(
                    conn,
                    window,
                    filters,
                    compare_days=compare_days,
                    alert_type=alert_type,
                    sales_trend=sales_trend,
                    rank_trend=rank_trend,
                    margin_status=margin_status,
                    stock_status=stock_status,
                    transition_filter=transition_filter,
                )
            raise

        priority = {"sales_drop": 0, "margin_low": 1, "rank_drop": 2, "stock_short": 3}
        filtered = [
            item
            for item in items
            if self._alert_item_matches(
                item,
                alert_type=alert_type,
                sales_trend=sales_trend,
                rank_trend=rank_trend,
                margin_status=margin_status,
                stock_status=stock_status,
            )
        ]
        filtered = self._apply_transition_filter(filtered, transition_filter)
        filtered.sort(key=lambda item: (item["priority"], item["title"]))
        summary = {key: 0 for key in priority}
        for item in filtered:
            for key in item["alert_types"]:
                if key in summary:
                    summary[key] += 1
        return {
            "items": filtered,
            "summary": summary,
            "analysis": self._build_alert_analysis(filtered, summary, analysis_focus_type),
            "window": self._alert_window_text(first_row, recent=True),
            "comparison_window": self._alert_window_text(first_row, recent=False),
            "compare_days": compare_days,
            "comparison_code": selected_code,
            "comparison_type": str(first_row.get("comparison_type") or ("days" if selected_code.startswith("d") else "month_to_date")),
            "comparison_label": str(first_row.get("comparison_label") or selected_code),
            "available_comparisons": options,
            "comparison_mode": "days",
            "available_months": available_months,
            "empty_text": "当前筛选下没有明显异常。",
        }

    def _fetch_alert_center_legacy(
        self,
        conn,
        window: PeriodWindow,
        filters: dict[str, Any],
        compare_days: int = 7,
        alert_type: str = "all",
        sales_trend: str = "all",
        rank_trend: str = "all",
        margin_status: str = "all",
        stock_status: str = "all",
        transition_filter: str = "",
    ) -> dict[str, Any]:
        table = self._render_period_table(window.period_table)
        where_sql, params = self._period_where(window, filters, alias="p")
        analysis_focus_type = self._alert_analysis_focus_type(alert_type, sales_trend, rank_trend, margin_status, stock_status)
        compare_days = 30 if compare_days >= 30 else 14 if compare_days >= 14 else 7
        recent_end = window.end_date
        recent_start = recent_end - timedelta(days=compare_days - 1)
        previous_end = recent_start - timedelta(days=1)
        previous_start = previous_end - timedelta(days=compare_days - 1)
        params.update(
            {
                "recent_start": recent_start,
                "recent_end": recent_end,
                "previous_start": previous_start,
                "previous_end": previous_end,
            }
        )
        items: list[dict[str, Any]] = []

        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                select
                    p.seller_sku_adj, p.seller_name_new, p.country,
                    max(p.sales_amount) as sales_amount,
                    max(p.order_gross_margin) as order_gross_margin,
                    max(p.fba_sellable_inventory) as fba_sellable_inventory,
                    max(p.daily_sales) as daily_sales,
                    max(p.fba_sellable_inventory / nullif(p.daily_sales, 0)) as sellable_days,
                    sum(case when d.dt_date between %(recent_start)s and %(recent_end)s then d.sales_qty else 0 end) as recent_sales_qty,
                    sum(case when d.dt_date between %(previous_start)s and %(previous_end)s then d.sales_qty else 0 end) as previous_sales_qty,
                    sum(case when d.dt_date between %(recent_start)s and %(recent_end)s then d.sales_amount else 0 end) as recent_sales_amount,
                    sum(case when d.dt_date between %(previous_start)s and %(previous_end)s then d.sales_amount else 0 end) as previous_sales_amount,
                    sum(case when d.dt_date between %(recent_start)s and %(recent_end)s then d.order_gross_profit else 0 end) as recent_order_gross_profit,
                    sum(case when d.dt_date between %(previous_start)s and %(previous_end)s then d.order_gross_profit else 0 end) as previous_order_gross_profit,
                    avg(case when d.dt_date between %(recent_start)s and %(recent_end)s and d.ranking > 0 then d.ranking end) as recent_rank,
                    avg(case when d.dt_date between %(previous_start)s and %(previous_end)s and d.ranking > 0 then d.ranking end) as previous_rank
                from {table} p
                left join dashboard_product_performance_daily d
                  on d.item_key = p.item_key
                 and d.dt_date between %(previous_start)s and %(recent_end)s
                where {where_sql}
                group by p.item_key, p.seller_sku_adj, p.seller_name_new, p.country
                """,
                params,
            )
            for row in cursor.fetchall():
                item = self._build_alert_metric_item(row, compare_days)
                if item["has_alert"]:
                    items.append(item)

        priority = {"sales_drop": 0, "margin_low": 1, "rank_drop": 2, "stock_short": 3}
        filtered = [
            item
            for item in items
            if self._alert_item_matches(
                item,
                alert_type=alert_type,
                sales_trend=sales_trend,
                rank_trend=rank_trend,
                margin_status=margin_status,
                stock_status=stock_status,
            )
        ]
        filtered = self._apply_transition_filter(filtered, transition_filter)
        filtered.sort(key=lambda item: (item["priority"], item["title"]))
        summary = {key: 0 for key in priority}
        for item in filtered:
            for key in item["alert_types"]:
                if key in summary:
                    summary[key] += 1
        return {
            "items": filtered,
            "summary": summary,
            "analysis": self._build_alert_analysis(filtered, summary, analysis_focus_type),
            "window": f"近{compare_days}天 {format_day(recent_start)} ~ {format_day(recent_end)}",
            "comparison_window": f"前{compare_days}天 {format_day(previous_start)} ~ {format_day(previous_end)}",
            "compare_days": compare_days,
            "empty_text": "当前筛选下没有明显异常。",
        }

    def _latest_alert_comparison_snapshot(self, conn, comparison_code: str) -> date | None:
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    select max(snapshot_date) as snapshot_date
                    from dashboard_alert_comparison_snapshot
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

    def _fetch_alert_comparison_options(self, conn, snapshot_date: date | None) -> list[dict[str, Any]]:
        if not snapshot_date:
            return []
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    select
                        comparison_code,
                        max(comparison_type) as comparison_type,
                        max(comparison_label) as comparison_label,
                        min(recent_start) as recent_start,
                        max(recent_end) as recent_end,
                        min(previous_start) as previous_start,
                        max(previous_end) as previous_end,
                        max(recent_days) as recent_days,
                        max(previous_days) as previous_days
                    from dashboard_alert_comparison_snapshot
                    where snapshot_date = %(snapshot_date)s
                      and comparison_type = 'days'
                    group by comparison_code
                    order by
                        case
                            when comparison_code = 'd7' then 1
                            when comparison_code = 'd14' then 2
                            when comparison_code = 'd30' then 3
                            when comparison_code = 'd60' then 4
                            when comparison_code = 'd90' then 5
                            else 20
                        end,
                        comparison_code
                    """,
                    {"snapshot_date": snapshot_date},
                )
                rows = cursor.fetchall()
        except pymysql.err.ProgrammingError as exc:
            if exc.args and exc.args[0] == 1146:
                return []
            raise
        return [
            {
                "code": str(row.get("comparison_code") or ""),
                "type": str(row.get("comparison_type") or ""),
                "label": str(row.get("comparison_label") or row.get("comparison_code") or ""),
                "recent_start": format_day(row.get("recent_start")),
                "recent_end": format_day(row.get("recent_end")),
                "previous_start": format_day(row.get("previous_start")),
                "previous_end": format_day(row.get("previous_end")),
                "recent_days": to_int(row.get("recent_days")),
                "previous_days": to_int(row.get("previous_days")),
            }
            for row in rows
            if row.get("comparison_code")
        ]

    def _latest_alert_monthly_snapshot(self, conn) -> date | None:
        try:
            with conn.cursor() as cursor:
                cursor.execute("select max(snapshot_date) as snapshot_date from dashboard_alert_monthly_metric_snapshot")
                row = cursor.fetchone() or {}
            return row.get("snapshot_date")
        except pymysql.err.ProgrammingError as exc:
            if exc.args and exc.args[0] == 1146:
                return None
            raise

    def _fetch_alert_month_options(self, conn, snapshot_date: date | None = None) -> list[dict[str, Any]]:
        snapshot_date = snapshot_date or self._latest_alert_monthly_snapshot(conn)
        if not snapshot_date:
            return []
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    select
                        month_code,
                        min(data_start) as data_start,
                        max(data_end) as data_end,
                        max(stat_days) as stat_days,
                        max(is_month_complete) as is_month_complete
                    from dashboard_alert_monthly_metric_snapshot
                    where snapshot_date = %(snapshot_date)s
                    group by month_code
                    order by month_code
                    """,
                    {"snapshot_date": snapshot_date},
                )
                rows = cursor.fetchall()
        except pymysql.err.ProgrammingError as exc:
            if exc.args and exc.args[0] == 1146:
                return []
            raise
        return [
            {
                "code": str(row.get("month_code") or ""),
                "label": str(row.get("month_code") or ""),
                "data_start": format_day(row.get("data_start")),
                "data_end": format_day(row.get("data_end")),
                "stat_days": to_int(row.get("stat_days")),
                "is_month_complete": bool(row.get("is_month_complete")),
            }
            for row in rows
            if row.get("month_code")
        ]

    def _resolve_alert_month_pair(
        self,
        available_months: list[dict[str, Any]],
        previous_month: str,
        recent_month: str,
    ) -> tuple[str, str]:
        codes = [item["code"] for item in available_months]
        if not codes:
            return "", ""
        recent = normalize_alert_month_code(recent_month)
        previous = normalize_alert_month_code(previous_month)
        if recent not in codes:
            recent = codes[-1]
        if previous not in codes or previous == recent:
            recent_index = codes.index(recent)
            previous = codes[recent_index - 1] if recent_index > 0 else codes[0]
        return previous, recent

    def _fetch_alert_center_monthly(
        self,
        conn,
        filters: dict[str, Any],
        previous_month: str = "",
        recent_month: str = "",
        alert_type: str = "all",
        sales_trend: str = "all",
        rank_trend: str = "all",
        margin_status: str = "all",
        stock_status: str = "all",
        transition_filter: str = "",
    ) -> dict[str, Any]:
        snapshot_date = self._latest_alert_monthly_snapshot(conn)
        available_months = self._fetch_alert_month_options(conn, snapshot_date)
        previous_month, recent_month = self._resolve_alert_month_pair(available_months, previous_month, recent_month)
        analysis_focus_type = self._alert_analysis_focus_type(alert_type, sales_trend, rank_trend, margin_status, stock_status)
        empty_summary = {"sales_drop": 0, "margin_low": 0, "rank_drop": 0, "stock_short": 0}
        if not snapshot_date or not previous_month or not recent_month:
            return {
                "items": [],
                "summary": empty_summary,
                "analysis": self._build_alert_analysis([], empty_summary, analysis_focus_type),
                "window": "",
                "comparison_window": "",
                "compare_days": 0,
                "comparison_code": "",
                "comparison_mode": "month",
                "comparison_type": "month",
                "comparison_label": "",
                "previous_month": previous_month,
                "recent_month": recent_month,
                "available_comparisons": [],
                "available_months": available_months,
                "empty_text": "Month comparison data is not ready.",
            }

        filter_sql, params = self._filter_clause(filters, alias="a")
        params.update(
            {
                "snapshot_date": snapshot_date,
                "previous_month": previous_month,
                "recent_month": recent_month,
            }
        )
        rendered_table = render_sql(ALERT_MONTHLY_METRIC_TABLE, self.schemas)
        items: list[dict[str, Any]] = []
        first_row: dict[str, Any] = {}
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
                        coalesce(r.margin_band, p.margin_band, '毛利率<0%%') as margin_band,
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
                        coalesce(r.daily_sales_amount, 0) as recent_daily_sales_amount,
                        coalesce(p.daily_sales_amount, 0) as previous_daily_sales_amount,
                        coalesce(r.order_gross_profit, 0) as recent_order_gross_profit,
                        coalesce(p.order_gross_profit, 0) as previous_order_gross_profit,
                        r.margin as recent_margin,
                        p.margin as previous_margin,
                        r.avg_rank as recent_rank,
                        p.avg_rank as previous_rank,
                        coalesce(r.fba_sellable_inventory, p.fba_sellable_inventory, 0) as fba_sellable_inventory,
                        coalesce(r.sellable_days, 0) as sellable_days
                    from {rendered_table} r
                    left join {rendered_table} p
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
                        0, p.sales_qty, 0, p.daily_sales, 0, p.sales_amount, 0, p.daily_sales_amount,
                        0, p.order_gross_profit, null, p.margin, null, p.avg_rank,
                        p.fba_sellable_inventory, 0
                    from {rendered_table} p
                    left join {rendered_table} r
                      on r.snapshot_date = p.snapshot_date
                     and r.item_key = p.item_key
                     and r.month_code = %(recent_month)s
                    where p.snapshot_date = %(snapshot_date)s
                      and p.month_code = %(previous_month)s
                      and r.item_key is null
                ),
                classified as (
                    select
                        j.*,
                        case
                            when j.previous_daily_sales <> 0 then (j.recent_daily_sales - j.previous_daily_sales) / abs(j.previous_daily_sales)
                            when j.recent_daily_sales > 0 then 1
                            else 0
                        end as sales_change_rate,
                        (j.previous_sales_qty >= 10 and j.recent_daily_sales <= j.previous_daily_sales * 0.7) as sales_drop_flag,
                        (j.recent_sales_qty >= 10 and j.recent_daily_sales >= j.previous_daily_sales * 1.3) as sales_up_flag,
                        (
                            j.previous_rank is not null
                            and j.recent_rank is not null
                            and j.recent_rank >= j.previous_rank + 5
                            and j.recent_rank >= j.previous_rank * 1.2
                        ) as rank_drop_flag,
                        (
                            j.previous_rank is not null
                            and j.recent_rank is not null
                            and j.recent_rank <= greatest(j.previous_rank - 5, j.previous_rank * 0.8)
                        ) as rank_up_flag,
                        (j.recent_sales_amount >= 1000 and coalesce(j.recent_margin, 0) < 0.08) as margin_low_flag,
                        (
                            j.recent_daily_sales >= 1
                            and j.fba_sellable_inventory > 0
                            and j.fba_sellable_inventory / nullif(j.recent_daily_sales, 0) < 14
                        ) as stock_short_flag
                    from joined j
                )
                select
                    %(snapshot_date)s as snapshot_date,
                    concat(%(previous_month)s, '_vs_', %(recent_month)s) as comparison_code,
                    'month' as comparison_type,
                    concat(%(previous_month)s, ' vs ', %(recent_month)s) as comparison_label,
                    a.*,
                    case when a.previous_rank is not null and a.recent_rank is not null then a.previous_rank - a.recent_rank else 0 end as rank_delta,
                    case when sales_drop_flag then 'down' when sales_up_flag then 'up' else 'stable' end as sales_trend,
                    case when rank_drop_flag then 'down' when rank_up_flag then 'up' else 'stable' end as rank_trend,
                    case when margin_low_flag then 'low' else 'normal' end as margin_status,
                    case when stock_short_flag then 'short' else 'normal' end as stock_status,
                    concat_ws(',', if(sales_drop_flag, 'sales_drop', null), if(margin_low_flag, 'margin_low', null), if(rank_drop_flag, 'rank_drop', null), if(stock_short_flag, 'stock_short', null)) as alert_types,
                    concat_ws(' / ', if(sales_drop_flag, '销量下滑', null), if(margin_low_flag, '低毛利', null), if(rank_drop_flag, '排名下滑', null), if(stock_short_flag, '库存偏低', null)) as alert_labels,
                    case
                        when sales_drop_flag then 'sales_drop'
                        when margin_low_flag then 'margin_low'
                        when rank_drop_flag then 'rank_drop'
                        when stock_short_flag then 'stock_short'
                        else 'observe'
                    end as primary_type,
                    case
                        when sales_drop_flag then 0
                        when margin_low_flag then 1
                        when rank_drop_flag then 2
                        when stock_short_flag then 3
                        else 9
                    end as priority,
                    (sales_drop_flag or margin_low_flag or rank_drop_flag or stock_short_flag) as has_alert
                from classified a
                where a.filter_flag = 1
                  and (sales_drop_flag or margin_low_flag or rank_drop_flag or stock_short_flag)
                  and {filter_sql}
                """,
                params,
            )
            for row in cursor.fetchall():
                if not first_row:
                    first_row = row
                items.append(self._build_precomputed_alert_item(row))

            if not first_row:
                cursor.execute(
                    f"""
                    select
                        %(snapshot_date)s as snapshot_date,
                        'month' as comparison_type,
                        %(recent_month)s as comparison_code,
                        %(recent_month)s as comparison_label,
                        data_start as recent_start,
                        data_end as recent_end,
                        stat_days as recent_days,
                        data_start as previous_start,
                        data_end as previous_end,
                        stat_days as previous_days
                    from {rendered_table}
                    where snapshot_date = %(snapshot_date)s
                      and month_code = %(recent_month)s
                    limit 1
                    """,
                    params,
                )
                first_row = cursor.fetchone() or {}

        priority = {"sales_drop": 0, "margin_low": 1, "rank_drop": 2, "stock_short": 3}
        filtered = [
            item
            for item in items
            if self._alert_item_matches(
                item,
                alert_type=alert_type,
                sales_trend=sales_trend,
                rank_trend=rank_trend,
                margin_status=margin_status,
                stock_status=stock_status,
            )
        ]
        filtered = self._apply_transition_filter(filtered, transition_filter)
        filtered.sort(key=lambda item: (item["priority"], item["title"]))
        summary = {key: 0 for key in priority}
        for item in filtered:
            for key in item["alert_types"]:
                if key in summary:
                    summary[key] += 1
        return {
            "items": filtered,
            "summary": summary,
            "analysis": self._build_alert_analysis(filtered, summary, analysis_focus_type),
            "window": self._alert_window_text(first_row, recent=True),
            "comparison_window": self._alert_window_text(first_row, recent=False),
            "compare_days": 0,
            "comparison_code": f"{previous_month}_vs_{recent_month}",
            "comparison_mode": "month",
            "comparison_type": "month",
            "comparison_label": f"{previous_month} vs {recent_month}",
            "previous_month": previous_month,
            "recent_month": recent_month,
            "available_comparisons": self._fetch_alert_comparison_options(conn, self._latest_alert_comparison_snapshot(conn, "d7")),
            "available_months": available_months,
            "empty_text": "当前筛选下没有明显异常。",
        }

    def _alert_window_text(self, row: dict[str, Any], recent: bool) -> str:
        if not row:
            return ""
        prefix = "当前" if recent else "对比"
        start_key = "recent_start" if recent else "previous_start"
        end_key = "recent_end" if recent else "previous_end"
        days_key = "recent_days" if recent else "previous_days"
        start = row.get(start_key)
        end = row.get(end_key)
        if not start or not end:
            return ""
        return f"{prefix} {format_day(start)} ~ {format_day(end)}（{to_int(row.get(days_key))}天）"

    def _build_precomputed_alert_item(self, row: dict[str, Any]) -> dict[str, Any]:
        alert_types = [item for item in str(row.get("alert_types") or "").split(",") if item]
        labels = [item for item in str(row.get("alert_labels") or "").split(" / ") if item]
        recent_qty = to_float(row.get("recent_sales_qty"))
        previous_qty = to_float(row.get("previous_sales_qty"))
        recent_daily_sales = to_float(row.get("recent_daily_sales"))
        previous_daily_sales = to_float(row.get("previous_daily_sales"))
        sales_change = to_float(row.get("sales_change_rate"))
        previous_rank_raw = row.get("previous_rank")
        recent_rank_raw = row.get("recent_rank")
        previous_rank = int(round(to_float(previous_rank_raw))) if previous_rank_raw is not None else None
        recent_rank = int(round(to_float(recent_rank_raw))) if recent_rank_raw is not None else None
        previous_margin_raw = row.get("previous_margin")
        recent_margin_raw = row.get("recent_margin")
        previous_margin = to_float(previous_margin_raw) if previous_margin_raw is not None else None
        recent_margin = to_float(recent_margin_raw) if recent_margin_raw is not None else None
        comparison_type = str(row.get("comparison_type") or "days")
        sales_text = (
            f"日均 {recent_daily_sales:.2f} / {previous_daily_sales:.2f}（总量 {recent_qty:.0f} / {previous_qty:.0f}，{sales_change:+.1%}）"
            if comparison_type in {"month_to_date", "month"}
            else f"{recent_qty:.0f} / {previous_qty:.0f}（{sales_change:+.1%}）"
        )
        sellable_days = to_float(row.get("sellable_days"))
        daily_sales = recent_daily_sales
        primary_type = str(row.get("primary_type") or "observe")
        tone = "negative" if primary_type in {"sales_drop", "stock_short"} else "warning"
        return {
            "type": primary_type,
            "alert_types": alert_types,
            "label": " / ".join(labels) if labels else "观察",
            "labels": labels,
            "tone": tone,
            "title": str(row.get("seller_sku_adj") or "-"),
            "subtitle": f"{row.get('seller_name_new') or '-'} / {row.get('country') or '-'}",
            "store": str(row.get("seller_name_new") or "-"),
            "country": str(row.get("country") or "-"),
            "detail": "；".join(labels) if labels else "未触发预警",
            "keyword": str(row.get("seller_sku_adj") or ""),
            "priority": to_int(row.get("priority")),
            "has_alert": bool(row.get("has_alert")),
            "sales_trend": str(row.get("sales_trend") or "stable"),
            "rank_trend": str(row.get("rank_trend") or "stable"),
            "margin_status": str(row.get("margin_status") or "normal"),
            "stock_status": str(row.get("stock_status") or "normal"),
            "recent_qty": round(recent_qty, 2),
            "previous_qty": round(previous_qty, 2),
            "recent_daily_sales": round(recent_daily_sales, 2),
            "previous_daily_sales": round(previous_daily_sales, 2),
            "sales_change_rate": round(sales_change, 4),
            "sales_amount": round(to_float(row.get("recent_sales_amount")), 2),
            "recent_sales_amount": round(to_float(row.get("recent_sales_amount")), 2),
            "previous_sales_amount": round(to_float(row.get("previous_sales_amount")), 2),
            "recent_daily_sales_amount": round(to_float(row.get("recent_daily_sales_amount")), 2),
            "previous_daily_sales_amount": round(to_float(row.get("previous_daily_sales_amount")), 2),
            "previous_rank": previous_rank,
            "recent_rank": recent_rank,
            "rank_delta": round(to_float(row.get("rank_delta")), 2),
            "previous_margin": round(previous_margin, 4) if previous_margin is not None else None,
            "recent_margin": round(recent_margin, 4) if recent_margin is not None else None,
            "previous_margin_layer": self._margin_layer(previous_margin),
            "recent_margin_layer": self._margin_layer(recent_margin),
            "previous_rank_layer": self._rank_layer(previous_rank),
            "recent_rank_layer": self._rank_layer(recent_rank),
            "sellable_days": round(sellable_days, 1),
            "daily_sales": round(daily_sales, 2),
            "comparison_type": comparison_type,
            "sales_text": sales_text,
            "rank_text": f"{previous_rank or '—'} -> {recent_rank or '—'}",
            "margin_text": f"{(recent_margin or 0):.1%} / {compact_amount(to_float(row.get('recent_sales_amount')))}",
            "stock_text": f"{sellable_days:.1f} 天 / 日销 {daily_sales:.1f}" if sellable_days or daily_sales else "—",
        }

    def _alert_analysis_focus_type(
        self,
        alert_type: str,
        sales_trend: str,
        rank_trend: str,
        margin_status: str,
        stock_status: str,
    ) -> str:
        if alert_type in {"sales_drop", "margin_low", "rank_drop", "stock_short"}:
            return alert_type
        if sales_trend == "down":
            return "sales_drop"
        if rank_trend == "down":
            return "rank_drop"
        if margin_status == "low":
            return "margin_low"
        if stock_status == "short":
            return "stock_short"
        return "all"

    def _alert_combo_distribution(
        self,
        items: list[dict[str, Any]],
        selected_alert_type: str,
        labels: dict[str, str],
    ) -> list[dict[str, Any]]:
        grouped: dict[tuple[str, ...], int] = {}
        ordered_types = ("sales_drop", "margin_low", "rank_drop", "stock_short")
        for item in items:
            types = tuple(key for key in ordered_types if key in item.get("alert_types", []))
            if selected_alert_type not in types:
                continue
            grouped[types] = grouped.get(types, 0) + 1

        denominator = max(sum(grouped.values()), 1)
        rows = []
        for types, count in grouped.items():
            other_types = [key for key in types if key != selected_alert_type]
            label = "\u4ec5" + labels.get(selected_alert_type, selected_alert_type) if not other_types else " + ".join(labels.get(key, key) for key in types)
            rows.append(
                {
                    "key": "combo:" + ",".join(types),
                    "label": label,
                    "count": count,
                    "share": round(count / denominator, 4),
                }
            )
        return sorted(rows, key=lambda row: (-row["count"], row["label"]))

    def _build_alert_analysis(self, items: list[dict[str, Any]], summary: dict[str, int], selected_alert_type: str = "all") -> dict[str, Any]:
        alert_labels = {
            "sales_drop": "\u9500\u91cf\u4e0b\u6ed1",
            "margin_low": "\u4f4e\u6bdb\u5229",
            "rank_drop": "\u6392\u540d\u4e0b\u6ed1",
            "stock_short": "\u5e93\u5b58\u504f\u4f4e",
        }
        sales_states = [("down", "\u9500\u91cf\u4e0b\u964d"), ("stable", "\u9500\u91cf\u7a33\u5b9a"), ("up", "\u9500\u91cf\u4e0a\u6da8")]
        rank_states = [("down", "\u6392\u540d\u4e0b\u964d"), ("stable", "\u6392\u540d\u7a33\u5b9a"), ("up", "\u6392\u540d\u4e0a\u6da8")]
        matrix = []
        for sales_key, sales_label in sales_states:
            for rank_key, rank_label in rank_states:
                count = sum(1 for item in items if item.get("sales_trend") == sales_key and item.get("rank_trend") == rank_key)
                matrix.append({"sales_trend": sales_key, "rank_trend": rank_key, "label": f"{sales_label} / {rank_label}", "count": count})

        margin_layers = MARGIN_TRANSITION_LAYERS
        rank_layers = ["\u65e0\u6392\u540d", "1-50", "51-100", "101-200", "201-500", ">500"]
        return {
            "type_distribution": self._alert_combo_distribution(items, selected_alert_type, alert_labels)
            if selected_alert_type in alert_labels
            else self._type_distribution(summary, alert_labels, len(items)),
            "type_distribution_mode": "combo" if selected_alert_type in alert_labels else "type",
            "site_ranking": self._top_dimension(items, "country"),
            "store_ranking": self._top_dimension(items, "store"),
            "margin_transition": self._transition_analysis(items, "previous_margin_layer", "recent_margin_layer", margin_layers, margin_layers),
            "rank_transition": self._transition_analysis(items, "previous_rank_layer", "recent_rank_layer", rank_layers, list(reversed(rank_layers))),
            "risk_matrix": matrix,
            "risk_scatter": [
                {
                    "name": item.get("title"),
                    "type": item.get("type"),
                    "type_label": item.get("label"),
                    "sales_change_rate": item.get("sales_change_rate", 0),
                    "rank_delta": item.get("rank_delta", 0),
                    "sales_amount": item.get("sales_amount", 0),
                }
                for item in items[:1000]
            ],
        }

    def _build_alert_metric_item(self, row: dict[str, Any], compare_days: int) -> dict[str, Any]:
        previous_qty = to_float(row.get("previous_sales_qty"))
        recent_qty = to_float(row.get("recent_sales_qty"))
        sales_change = (recent_qty - previous_qty) / previous_qty if previous_qty else (1 if recent_qty > 0 else 0)
        sales_down = previous_qty >= 10 and recent_qty <= previous_qty * 0.7
        sales_up = recent_qty >= 10 and recent_qty >= previous_qty * 1.3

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
        rank_down = (
            previous_rank is not None
            and recent_rank is not None
            and recent_rank >= previous_rank + 5
            and recent_rank >= previous_rank * 1.2
        )
        rank_up = (
            previous_rank is not None
            and recent_rank is not None
            and recent_rank <= max(previous_rank - 5, previous_rank * 0.8)
        )

        sales_amount = to_float(row.get("sales_amount"))
        margin = to_float(row.get("order_gross_margin"))
        margin_low = sales_amount >= 1000 and margin < 0.08

        daily_sales = to_float(row.get("daily_sales"))
        sellable_days = to_float(row.get("sellable_days"))
        has_sales_signal = daily_sales > 0 or previous_qty > 0 or recent_qty > 0
        stock_short = has_sales_signal and sellable_days < 14

        alert_types: list[str] = []
        labels: list[str] = []
        if sales_down:
            alert_types.append("sales_drop")
            labels.append("销量下滑")
        if margin_low:
            alert_types.append("margin_low")
            labels.append("低毛利")
        if rank_down:
            alert_types.append("rank_drop")
            labels.append("排名下滑")
        if stock_short:
            alert_types.append("stock_short")
            labels.append("库存偏低")

        priority_map = {"sales_drop": 0, "margin_low": 1, "rank_drop": 2, "stock_short": 3}
        priority = min((priority_map[key] for key in alert_types), default=9)
        primary_type = min(alert_types, key=lambda key: priority_map.get(key, 9)) if alert_types else "observe"
        tone = "negative" if sales_down or stock_short else "warning"
        return {
            "type": primary_type,
            "alert_types": alert_types,
            "label": " / ".join(labels) if labels else "观察",
            "labels": labels,
            "tone": tone,
            "title": str(row.get("seller_sku_adj") or "-"),
            "subtitle": f"{row.get('seller_name_new') or '-'} / {row.get('country') or '-'}",
            "store": str(row.get("seller_name_new") or "-"),
            "country": str(row.get("country") or "-"),
            "detail": "；".join(labels) if labels else "未触发预警",
            "keyword": str(row.get("seller_sku_adj") or ""),
            "priority": priority,
            "has_alert": bool(alert_types),
            "sales_trend": "down" if sales_down else "up" if sales_up else "stable",
            "rank_trend": "down" if rank_down else "up" if rank_up else "stable",
            "margin_status": "low" if margin_low else "normal",
            "stock_status": "short" if stock_short else "normal",
            "recent_qty": round(recent_qty, 2),
            "previous_qty": round(previous_qty, 2),
            "sales_change_rate": round(sales_change, 4),
            "sales_amount": round(sales_amount, 2),
            "previous_rank": previous_rank,
            "recent_rank": recent_rank,
            "rank_delta": (previous_rank - recent_rank) if previous_rank is not None and recent_rank is not None else 0,
            "previous_margin": round(previous_margin, 4) if previous_margin is not None else None,
            "recent_margin": round(recent_margin, 4) if recent_margin is not None else None,
            "previous_margin_layer": self._margin_layer(previous_margin),
            "recent_margin_layer": self._margin_layer(recent_margin),
            "previous_rank_layer": self._rank_layer(previous_rank),
            "recent_rank_layer": self._rank_layer(recent_rank),
            "sellable_days": round(sellable_days, 1),
            "daily_sales": round(daily_sales, 2),
            "sales_text": f"近{compare_days}天 {recent_qty:.0f} / 前{compare_days}天 {previous_qty:.0f}（{sales_change:+.1%}）",
            "rank_text": f"{previous_rank or '—'} -> {recent_rank or '—'}",
            "margin_text": f"{margin:.1%} / {compact_amount(sales_amount)}",
            "stock_text": f"{sellable_days:.1f} 天 / 日销 {daily_sales:.1f}" if stock_short or daily_sales else "—",
        }

    def _alert_item_matches(
        self,
        item: dict[str, Any],
        alert_type: str,
        sales_trend: str,
        rank_trend: str,
        margin_status: str,
        stock_status: str,
    ) -> bool:
        if alert_type != "all" and alert_type not in item.get("alert_types", []):
            return False
        if sales_trend in {"down", "up", "stable"} and item.get("sales_trend") != sales_trend:
            return False
        if rank_trend in {"down", "up", "stable"} and item.get("rank_trend") != rank_trend:
            return False
        if margin_status in {"low", "normal"} and item.get("margin_status") != margin_status:
            return False
        if stock_status in {"short", "normal"} and item.get("stock_status") != stock_status:
            return False
        return True

    def _build_alert_item(
        self,
        alert_type: str,
        label: str,
        row: dict[str, Any],
        detail: str,
        tone: str,
    ) -> dict[str, Any]:
        return {
            "type": alert_type,
            "label": label,
            "tone": tone,
            "title": str(row.get("seller_sku_adj") or "-"),
            "subtitle": f"{row.get('seller_name_new') or '-'} / {row.get('country') or '-'}",
            "store": str(row.get("seller_name_new") or "-"),
            "country": str(row.get("country") or "-"),
            "detail": detail,
            "keyword": str(row.get("seller_sku_adj") or ""),
        }
