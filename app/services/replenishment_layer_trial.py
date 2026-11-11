"""Original replenishment service with display-layer-only overrides on the trial branch."""
from .replenishment_data import ReplenishmentDataService, parse_day
from .replenishment_level_preview import build_preview_rows


class ReplenishmentLayerTrialService(ReplenishmentDataService):
    def connect(self):
        conn = super().connect()
        try:
            with conn.cursor() as cursor:
                cursor.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        except Exception:
            conn.close()
            raise
        return conn

    def _tight_no_purchase_condition(self, alias=''):
        p = f'{alias}.' if alias else ''
        original = ReplenishmentDataService._display_level_expr(self, alias)
        return (
            f"({original}) = '库存充足' and coalesce({p}asin_merge_flag,0)=0 "
            f"and not ({self._followed_block_display_condition(alias)}) "
            f"and ({self._display_replenish_qty_expr(alias)})=0 "
            f"and ({self._calculated_replenish_qty_expr(alias)})<=0 "
            f"and {p}daily_avg_sales>0 and {p}afn_fulfillable_quantity>=0 "
            f"and {p}afn_fulfillable_quantity/{p}daily_avg_sales<=35"
        )

    def _display_level_expr(self, alias=''):
        original = ReplenishmentDataService._display_level_expr(self, alias)
        return (f"case when {self._tight_no_purchase_condition(alias)} "
                f"then '可售紧张，暂不新增补货' else ({original}) end")

    def _display_level_sort_expr(self, alias=''):
        original = ReplenishmentDataService._display_level_sort_expr(self, alias)
        return f'case when {self._tight_no_purchase_condition(alias)} then 8 else ({original}) end'

    def _meta(self, conn):
        meta = super()._meta(conn)
        meta['levels'].append({'key':'可售紧张，暂不新增补货','label':'可售紧张，暂不新增补货'})
        return meta

    def _items(self, conn, filters, params, sort_field, sort_dir, page, page_size, period_metrics=None):
        items, total = super()._items(conn, filters, params, sort_field, sort_dir, page, page_size, period_metrics)
        if not items:
            return items, total
        # Reuse the original displayed quantity/level expressions for the comparison.
        # The original procurement expressions, support days and quantities are not overridden.
        predicates = []
        query_params = self._with_display_level_params(dict(params))
        for n, item in enumerate(items):
            predicates.append(f'(r.country_category=%(country_{n})s and r.seller_name_new=%(store_{n})s and r.seller_sku_adj=%(msku_{n})s)')
            query_params.update({f'country_{n}': item['country'], f'store_{n}': item['store'], f'msku_{n}': item['msku']})
        original_level = ReplenishmentDataService._display_level_expr(self, 'r')
        with conn.cursor() as cursor:
            cursor.execute(f'''select r.cur_date, r.country_category, r.seller_name_new, r.seller_sku_adj,
                r.afn_fulfillable_quantity, r.daily_avg_sales, r.asin_merge_flag,
                r.history_recovery_flag, r.moq_status, r.replenish_block_reason, r.asin_merge_reason,
                case when r.daily_avg_sales>0 and r.afn_fulfillable_quantity>=0
                and r.afn_fulfillable_quantity/r.daily_avg_sales<=35 then 1 else 0 end as sale_tight,
                {original_level} as original_level,
                {self._display_replenish_qty_expr('r')} as original_replenish_qty
                from dashboard_pur_plan_replenish_data r where r.cur_date=%(snapshot_date)s
                and ({' or '.join(predicates)})''', query_params)
            raw_rows = cursor.fetchall()
            tight = {(r['country_category'], r['seller_name_new'], r['seller_sku_adj']): r['sale_tight'] for r in raw_rows}
            preview = {(i['country'], i['store'], i['msku']): i for i in build_preview_rows(raw_rows)}
        for item in items:
            info = preview[(item['country'], item['store'], item['msku'])]
            item.update({key: info[key] for key in ('original_level', 'preview_support_days',
                        'preview_fulfillable_qty', 'preview_daily_sales', 'calculation_reason', 'calculation_scope', 'special_states')})
            item['fulfillment_risk_label'] = ('可售紧张' if tight[(item['country'], item['store'], item['msku'])]
                and item['level'] not in ('紧急补货', '建议补货', '计划补货', '无法计算') else '')
        return items, total


trial_service = ReplenishmentLayerTrialService()
