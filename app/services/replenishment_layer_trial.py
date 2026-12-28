"""Original replenishment service with display-layer-only overrides on the trial branch."""
from .replenishment_data import MAX_PAGE_SIZE, ReplenishmentDataService, parse_day
from .replenishment_level_preview import build_preview_rows, load_zero_stock_group_evidence
from dashboard_core.replenishment_roles import expression_period, role_aggregate_sql
import re


class ReplenishmentLayerTrialService(ReplenishmentDataService):
    def connect(self):
        conn = super().connect()
        try:
            with conn.cursor() as cursor:
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                cursor.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        except Exception:
            conn.close()
            raise
        return conn

    def _with_display_level_params(self, params):
        result = super()._with_display_level_params(params)
        result['zero_group_prev_date'] = params.get('prev_date', params.get('snapshot_date'))
        # Expression-only callers may have no selected date; their group set is empty.
        result.setdefault('snapshot_date', None)
        return result

    def _zero_group_sale_condition(self, alias=''):
        """Use the same complete dated stock evidence as the zero-days column.

        The bounded, uncorrelated group query can be materialized once per SQL
        statement, including both dates when calculating movements between layers.
        Store, keyword and page filters must never restrict the group members.
        """
        p = f'{alias}.' if alias else ''
        original = ReplenishmentDataService._display_level_sort_expr(self, alias)
        return f'''coalesce({p}asin_merge_flag,0)=1 and {p}group_daily_avg_sales is null
            and ({original}) in (1,2,3)
            and ({p}cur_date,{p}country_category,{p}max_asin) in (
                select verified.cur_date,verified.country_category,verified.max_asin from (
                select g.cur_date,g.country_category,g.max_asin
                from dashboard_pur_plan_replenish_data g
                left join dashboard_inventory_daily_snapshot i
                  on i.snapshot_date=g.cur_date and i.country_category=g.country_category
                 and i.seller_name_new=g.seller_name_new and i.seller_sku_adj=g.seller_sku_adj
                where g.cur_date in (%(snapshot_date)s,%(zero_group_prev_date)s)
                  and g.max_asin is not null and g.max_asin<>''
                group by g.cur_date,g.country_category,g.max_asin
                having count(*)>1
                   and count(*)=count(distinct concat(length(g.seller_name_new),':',
                                                      g.seller_name_new,g.seller_sku_adj))
                   and sum(case when g.asin_merge_flag=1
                                     and g.afn_fulfillable_quantity=0
                                     and i.afn_fulfillable_quantity=0
                                     and g.inventory_support_days>=0
                                then 1 else 0 end)=count(*)
                ) verified
            )'''

    def _tight_no_purchase_condition(self, alias=''):
        p = f'{alias}.' if alias else ''
        original = ReplenishmentDataService._display_level_expr(self, alias)
        return (
            f"({original}) = '库存充足' "
            f"and (coalesce({p}asin_merge_flag,0)=1 or not ({self._followed_block_display_condition(alias)})) "
            f"and ({self._display_replenish_qty_expr(alias)})=0 "
            f"and ({self._calculated_replenish_qty_expr(alias)})<=0 "
            f"and ({self._sale_days_expr(alias)})>=0 and ({self._sale_days_expr(alias)})<=35"
        )

    def _merged_sale_condition(self, alias=''):
        p = f'{alias}.' if alias else ''
        original = ReplenishmentDataService._display_level_sort_expr(self, alias)
        return (f'coalesce({p}asin_merge_flag,0)=1 and ({original}) in (1,2,3) '
                f'and {p}group_daily_avg_sales>0 and {p}group_fulfillable_quantity>=0')

    def _display_level_expr(self, alias=''):
        original = ReplenishmentDataService._display_level_expr(self, alias)
        return (f"case when {self._merged_sale_condition(alias)} then "
                f"case when ({self._sale_days_expr(alias)})<=35 then '紧急补货' "
                f"when ({self._sale_days_expr(alias)})<=65 then '建议补货' "
                f"when ({self._sale_days_expr(alias)})<=90 then '计划补货' else '库存充足' end "
                f"when {self._zero_group_sale_condition(alias)} then '紧急补货' "
                f"when {self._tight_no_purchase_condition(alias)} "
                f"then '可售紧张，暂不新增补货' when {self._active_sale_condition(alias)} then "
                f"case when ({self._sale_days_expr(alias)})<=35 then '紧急补货' "
                f"when ({self._sale_days_expr(alias)})<=65 then '建议补货' else '计划补货' end "
                f"else ({original}) end")

    def _display_level_sort_expr(self, alias=''):
        original = ReplenishmentDataService._display_level_sort_expr(self, alias)
        return (f'case when {self._merged_sale_condition(alias)} then case '
                f'when ({self._sale_days_expr(alias)})<=35 then 1 '
                f'when ({self._sale_days_expr(alias)})<=65 then 2 '
                f'when ({self._sale_days_expr(alias)})<=90 then 3 else 4 end '
                f'when {self._zero_group_sale_condition(alias)} then 1 '
                f'when {self._tight_no_purchase_condition(alias)} then 8 '
                f'when {self._active_sale_condition(alias)} then case '
                f'when ({self._sale_days_expr(alias)})<=35 then 1 '
                f'when ({self._sale_days_expr(alias)})<=65 then 2 else 3 end else ({original}) end')

    def _sale_days_expr(self, alias=''):
        p=f'{alias}.' if alias else ''
        return (f'case when coalesce({p}asin_merge_flag,0)=1 then '
                f'{p}group_fulfillable_quantity/nullif({p}group_daily_avg_sales,0) '
                f'else {p}afn_fulfillable_quantity/nullif({p}daily_avg_sales,0) end')

    def _active_sale_condition(self, alias=''):
        p=f'{alias}.' if alias else ''
        original=ReplenishmentDataService._display_level_sort_expr(self,alias)
        return (f'({original}) in (1,2,3) and ({self._display_replenish_qty_expr(alias)})>0 '
                f'and coalesce({p}asin_merge_flag,0)=0 and {p}daily_avg_sales>0 '
                f'and {p}afn_fulfillable_quantity>=0')

    def _meta(self, conn):
        meta = super()._meta(conn)
        meta['levels'].append({'key':'可售紧张，暂不新增补货','label':'可售紧张，暂不新增补货'})
        return meta

    @staticmethod
    def _pair_flow_rows(rows, selected_date, prev_date, category, keyword=''):
        keys=('country_category','seller_name_new','seller_sku_adj')
        identity=lambda r:tuple(str(r.get(k) or '').casefold() for k in keys)
        previous={identity(r):r for r in rows if str(r['cur_date'])==str(prev_date)}
        current={identity(r):r for r in rows if str(r['cur_date'])==str(selected_date)}
        columns={'flow_level':'level','flow_sort':'level_sort','role_category':'category',
            **{k:k for k in ('replenish_qty','replenish_cost','inventory_support_days','support_inventory_qty',
                            'available_total','stock_up_num','local_quantity','daily_avg_sales')},
            'sc_quantity_purchase_plan':'purchase_plan_quantity','final_sales_30d':'sales_30d'}
        result=[]
        for key in current.keys()|previous.keys():
            before=previous.get(key,{})
            after=current.get(key,{})
            if category and category!='all' and all((r.get('role_category') or '未分类')!=category for r in (before,after)):
                continue
            row={k:after.get(k) if after.get(k) is not None else before.get(k) for k in keys}
            row['max_sku']=after.get('max_sku') if after.get('max_sku') is not None else before.get('max_sku')
            for prefix,source in [('prev',before),('cur',after)]:
                row.update({f'{prefix}_{target}':source.get(column) for column,target in columns.items()})
            result.append(row)
        if keyword:
            # Original filtering runs after COALESCE of the paired SKU. Preserve
            # both dates when SKU changes, and retain SQL LIKE wildcard behavior.
            pattern=[]; chars=iter(keyword.strip())
            for char in chars:
                if char=='\\': pattern.append(re.escape(next(chars,'\\')))
                else: pattern.append('.*' if char=='%' else '.' if char=='_' else re.escape(char))
            regex=re.compile(''.join(pattern),re.IGNORECASE|re.DOTALL)
            result=[r for r in result if any(regex.search(str(r.get(k) or '')) for k in
                    ('seller_sku_adj','seller_name_new','country_category','max_sku'))]
        return sorted(result,key=lambda r:(r['cur_level_sort'] or r['prev_level_sort'] or 99,r['seller_sku_adj']))

    def _level_flow_rows(self, conn, selected_date, prev_date, category, site, store, keyword,
                         category_expr, level, flow_type, regular_fields=False):
        # Read each dated snapshot once; avoid joining two repeated role subqueries.
        params=self._with_display_level_params({'snapshot_date':selected_date,'prev_date':prev_date,
                                                'role_period_days':expression_period(category_expr)})
        clauses=['r.cur_date in (%(snapshot_date)s,%(prev_date)s)', "trim(r.seller_sku_adj) not in ('', '-')"]
        flow_level, flow_sort = self._snapshot_levels(regular_fields, 'r')
        for name,column,value in [('site','country_category',site),('store','seller_name_new',store)]:
            if value and value!='all':
                clauses.append(f'r.{column}=%({name})s');params[name]=value
        with conn.cursor() as cursor:
            cursor.execute(f'''select r.cur_date,r.country_category,r.seller_name_new,r.seller_sku_adj,r.max_sku,
                {flow_level} flow_level,{flow_sort} flow_sort,
                r.replenish_qty,r.replenish_cost,r.inventory_support_days,
                r.support_inventory_qty,r.available_total,r.stock_up_num,r.local_quantity,
                r.sc_quantity_purchase_plan,r.daily_avg_sales,r.final_sales_30d,r.asin_merge_flag
                from dashboard_pur_plan_replenish_data r where {' and '.join(clauses)}''',params)
            rows=cursor.fetchall()
            # Join the small aggregate by identity in memory instead of a database
            # collation-converting join which scans the aggregate for every row.
            aggregate=role_aggregate_sql(expression_period(category_expr),('snapshot_date','prev_date'))
            cursor.execute(f'select snapshot_date,country_category,seller_name_new,seller_sku_adj, '
                           f'{category_expr} role_category from ({aggregate}) metrics',params)
            key=lambda r,day:tuple(str(r.get(k) or '').casefold() for k in (day,'country_category','seller_name_new','seller_sku_adj'))
            roles={key(r,'snapshot_date'):r['role_category'] for r in cursor.fetchall()}
            for row in rows:
                row['role_category']=roles.get(key(row,'cur_date'))
                if (expression_period(category_expr)==30 and key(row,'cur_date') not in roles
                        and row.get('asin_merge_flag')==1
                        and row.get('final_sales_30d')==0 and row.get('daily_avg_sales')==0):
                    row['role_category']='问题产品'
        return self._pair_flow_rows(rows,selected_date,prev_date,category,keyword)

    def _items(self, conn, filters, params, sort_field, sort_dir, page, page_size, period_metrics=None):
        items, total = super()._items(conn, filters, params, sort_field, sort_dir, page, page_size, period_metrics)
        if not items:
            return items, total
        # Reuse the original displayed quantity/level expressions for the comparison.
        # The original procurement expressions, support days and quantities are not overridden.
        # Read the date once on large selections, then keep only requested links.
        full_date = len(items) > MAX_PAGE_SIZE
        predicates = ["1=1"] if full_date else []
        query_params = self._with_display_level_params(dict(params))
        for n, item in enumerate(() if full_date else items):
            predicates.append(f'(r.country_category=%(country_{n})s and r.seller_name_new=%(store_{n})s and r.seller_sku_adj=%(msku_{n})s)')
            query_params.update({f'country_{n}': item['country'], f'store_{n}': item['store'], f'msku_{n}': item['msku']})
        original_level = ReplenishmentDataService._display_level_expr(self, 'r')
        with conn.cursor() as cursor:
            cursor.execute(f'''select r.cur_date, r.country_category, r.seller_name_new, r.seller_sku_adj,
                r.afn_fulfillable_quantity, r.daily_avg_sales, r.asin_merge_flag, r.max_asin,
                r.group_fulfillable_quantity, r.group_daily_avg_sales,
                r.history_recovery_flag, r.moq_status, r.replenish_block_reason, r.asin_merge_reason,
                case when r.daily_avg_sales>0 and r.afn_fulfillable_quantity>=0
                and r.afn_fulfillable_quantity/r.daily_avg_sales<=35 then 1 else 0 end as sale_tight,
                {original_level} as original_level,
                {self._display_replenish_qty_expr('r')} as original_replenish_qty
                from dashboard_pur_plan_replenish_data r where r.cur_date=%(snapshot_date)s
                and ({' or '.join(predicates)})''', query_params)
            raw_rows = cursor.fetchall()
            if full_date:
                keys = {(i['country'], i['store'], i['msku']) for i in items}
                raw_rows = [r for r in raw_rows if
                            (r['country_category'], r['seller_name_new'], r['seller_sku_adj']) in keys]
            tight = {(r['country_category'], r['seller_name_new'], r['seller_sku_adj']): r['sale_tight'] for r in raw_rows}
            group_evidence = load_zero_stock_group_evidence(cursor, raw_rows)
            preview = {(i['country'], i['store'], i['msku']): i
                       for i in build_preview_rows(raw_rows, group_evidence)}
        for item in items:
            info = preview[(item['country'], item['store'], item['msku'])]
            item.update({key: info[key] for key in ('original_level', 'preview_support_days',
                        'preview_fulfillable_qty', 'preview_daily_sales', 'calculation_reason', 'calculation_scope', 'special_states')})
            if item['original_level'] == '未取得日销':
                item['original_level'] = item['level']
            item['fulfillment_risk_label'] = ('可售紧张' if tight[(item['country'], item['store'], item['msku'])]
                and item['level'] not in ('紧急补货', '建议补货', '计划补货', '无法计算') else '')
        return items, total


trial_service = ReplenishmentLayerTrialService()
