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

    def _fulfillment_stage_sort_expr(self, alias=''):
        p = f'{alias}.' if alias else ''
        return (
            f"case when {p}moq_status = 'below_minimum' then 7 "
            f'when coalesce({p}asin_merge_flag, 0) = 1 then 8 '
            f"when coalesce({p}replenish_block_reason, '') <> '' then 12 "
            f'when coalesce({p}daily_avg_sales, 0) <= 0 then 5 '
            f'when {p}afn_fulfillable_quantity is null or {p}afn_fulfillable_quantity < 0 then 8 '
            f'when ({self._display_replenish_qty_expr(alias)}) > 0 then '
            f'case when {p}afn_fulfillable_quantity / {p}daily_avg_sales <= 35 then 1 '
            f'when {p}afn_fulfillable_quantity / {p}daily_avg_sales <= 65 then 2 else 3 end '
            f'when ({self._calculated_replenish_qty_expr(alias)}) > 0 '
            f'or {p}support_replenish_level_sort in (1,2,3) then 12 '
            f'when {p}afn_fulfillable_quantity / {p}daily_avg_sales > 90 then 4 '
            f'when coalesce({p}stock_up_num, 0) > 0 then 9 '
            f'when coalesce({p}sc_quantity_local_valid, 0) > 0 then 10 '
            f'when coalesce({p}local_quantity, 0) > 0 then 11 else 12 end'
        )

    def _display_level_sort_expr(self, alias=''):
        return f'case ({self._fulfillment_stage_sort_expr(alias)}) when 9 then 12 when 10 then 12 when 11 then 12 else ({self._fulfillment_stage_sort_expr(alias)}) end'

    def _fulfillment_stage_label_expr(self, alias=''):
        return (f"case ({self._fulfillment_stage_sort_expr(alias)}) when 9 then '已补货待到货' "
                "when 10 then '待发货' when 11 then '采购待处理' else '' end")

    def _display_level_expr(self, alias=''):
        return (f"case ({self._display_level_sort_expr(alias)}) "
                "when 1 then '紧急补货' when 2 then '建议补货' when 3 then '计划补货' "
                "when 4 then '库存充足' when 5 then '日销为0' when 7 then '低于最小起订量' "
                "when 12 then '暂不补货' else '无法计算' end")

    def _meta(self, conn):
        meta = super()._meta(conn)
        meta['levels'] = [{'key': 'all', 'label': '全部'}] + [
            {'key': label, 'label': label}
            for label in ('紧急补货', '建议补货', '计划补货', '库存充足', '日销为0', '低于最小起订量',
                          '暂不补货', '无法计算')]
        return meta

    def _level_flow_summary(self, *args, **kwargs):
        # This trial compares rules within one snapshot, not historical transitions.
        return {'dates': {'prev_date': None, 'cur_date': None}, 'levels': {}}

    def get_level_flow(self, snapshot_date='', **kwargs):
        return self._empty_level_flow(None, parse_day(snapshot_date))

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
                {self._fulfillment_stage_label_expr('r')} as fulfillment_state_label,
                {self._display_replenish_qty_expr('r')} as original_replenish_qty
                from dashboard_pur_plan_replenish_data r where r.cur_date=%(snapshot_date)s
                and ({' or '.join(predicates)})''', query_params)
            raw_rows = cursor.fetchall()
            tight = {(r['country_category'], r['seller_name_new'], r['seller_sku_adj']): r['sale_tight'] for r in raw_rows}
            states = {(r['country_category'], r['seller_name_new'], r['seller_sku_adj']): r['fulfillment_state_label'] for r in raw_rows}
            preview = {(i['country'], i['store'], i['msku']): i for i in build_preview_rows(raw_rows)}
        for item in items:
            info = preview[(item['country'], item['store'], item['msku'])]
            item['fulfillment_state_label'] = states[(item['country'], item['store'], item['msku'])]
            item.update({key: info[key] for key in ('original_level', 'preview_support_days',
                        'preview_fulfillable_qty', 'preview_daily_sales', 'calculation_reason', 'calculation_scope', 'special_states')})
            item['fulfillment_risk_label'] = ('可售紧张' if tight[(item['country'], item['store'], item['msku'])]
                and item['level'] not in ('紧急补货', '建议补货', '计划补货', '无法计算') else '')
        return items, total


trial_service = ReplenishmentLayerTrialService()
