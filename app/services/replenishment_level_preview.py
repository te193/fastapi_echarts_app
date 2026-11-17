"""Read-only, same-snapshot comparison. Never used by procurement or ETL."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from math import ceil

from .replenishment_data import replenishment_service


LEVELS = ('紧急补货', '建议补货', '计划补货', '库存充足', '日销为0', '无法计算')
GROUP_UNAVAILABLE = '该日期缺少完整的组可售库存和组加权日销，暂时无法可靠计算。不能用链接日销相加替代组日销。'


def number(value):
    if value is None:
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def display(value, digits=2):
    value = number(value)
    return float(round(value, digits)) if value is not None else None


def load_zero_stock_group_evidence(cursor, rows):
    """Prove zero days without reconstructing an unavailable group daily rate.

    Read all members, irrespective of page/store filters, and require matching
    dated inventory rows. ETL writes merged inventory_support_days only when
    group_daily_avg_sales > 0; its presence proves the denominator's sign, not
    its value. No rounded support value is inverted and no link sales are added.
    """
    keys = sorted({(r['country_category'], r['max_asin']) for r in rows
                   if r.get('asin_merge_flag') == 1 and r.get('max_asin')
                   and (r.get('group_fulfillable_quantity') is None or r.get('group_daily_avg_sales') is None)})
    dates = {str(r.get('cur_date')) for r in rows}
    if not keys or len(dates) != 1:
        return {}
    snapshot_date = next(iter(dates))
    params = {'snapshot_date': snapshot_date}
    predicates = []
    for n, (country, asin) in enumerate(keys):
        predicates.append(f'(r.country_category=%(country_{n})s and r.max_asin=%(asin_{n})s)')
        params.update({f'country_{n}': country, f'asin_{n}': asin})
    cursor.execute(f'''select r.country_category, r.max_asin, r.seller_name_new,
        r.seller_sku_adj, r.asin_merge_flag, r.afn_fulfillable_quantity,
        r.inventory_support_days, i.afn_fulfillable_quantity as inventory_fulfillable_qty
        from dashboard_pur_plan_replenish_data r
        left join dashboard_inventory_daily_snapshot i
          on i.snapshot_date=r.cur_date and i.country_category=r.country_category
         and i.seller_name_new=r.seller_name_new and i.seller_sku_adj=r.seller_sku_adj
        where r.cur_date=%(snapshot_date)s and ({' or '.join(predicates)})''', params)
    groups = defaultdict(list)
    for member in cursor.fetchall():
        groups[(member['country_category'], member['max_asin'])].append(member)
    evidence = {}
    for key, members in groups.items():
        identities = {(m['seller_name_new'], m['seller_sku_adj']) for m in members}
        if len(members) < 2 or len(identities) != len(members):
            continue
        if all(m['asin_merge_flag'] == 1
               and number(m['afn_fulfillable_quantity']) == 0
               and number(m['inventory_fulfillable_qty']) == 0
               and number(m['inventory_support_days']) is not None
               and number(m['inventory_support_days']) >= 0 for m in members):
            evidence[key] = dict(snapshot_date=snapshot_date, complete=True,
                                 fulfillable_qty=0, daily_sales_positive=True,
                                 source='同日完整ASIN组补货及库存快照：零可售库存、正组日销')
    return evidence


def build_preview_rows(rows, group_metrics=None):
    """Group evidence must describe the complete original group on this exact date.

    New result snapshots preserve the ETL group numerator and denominator together.
    For legacy snapshots, the caller must not reconstruct
    group sales by summing inherited sales, invert rounded support days, or use
    undated mutable ETL work tables. Verified zero stock plus evidence of a positive
    group rate is sufficient for exactly zero days, without inventing that rate.
    Other missing evidence deliberately remains unknown.
    """
    items = []
    for row in rows:
        merged = row.get('asin_merge_flag') == 1
        qty = number(row.get('afn_fulfillable_quantity'))
        daily = number(row.get('daily_avg_sales'))
        reason = ''
        evidence = None
        proven_zero_days = False
        if merged:
            evidence = (group_metrics or {}).get((row.get('country_category'), row.get('max_asin')))
            if (row.get('group_fulfillable_quantity') is not None
                    and row.get('group_daily_avg_sales') is not None):
                evidence = dict(snapshot_date=row.get('cur_date'), complete=True,
                                fulfillable_qty=row['group_fulfillable_quantity'],
                                daily_sales=row['group_daily_avg_sales'],
                                source='同日补货结果快照：与总库存支撑天数共用组日销')
            if (not evidence or not evidence.get('complete') or not evidence.get('source')
                    or str(evidence.get('snapshot_date')) != str(row.get('cur_date'))):
                qty = daily = None
                reason = GROUP_UNAVAILABLE
            else:
                qty, daily = number(evidence.get('fulfillable_qty')), number(evidence.get('daily_sales'))
                proven_zero_days = (qty == 0 and daily is None
                                    and evidence.get('daily_sales_positive') is True)
                if qty is None or (daily is None and not proven_zero_days):
                    reason = GROUP_UNAVAILABLE
        days = None
        if reason:
            level = '无法计算'
        elif proven_zero_days:
            days = Decimal(0)
            level = '紧急补货'
        elif daily is None or daily <= 0:
            level = '日销为0'
        elif qty is None or qty < 0:
            level = '无法计算'
            reason = '当前可售库存缺失或为负数，请核对快照库存。'
        else:
            days = qty / daily
            level = '紧急补货' if days <= 35 else '建议补货' if days <= 65 else '计划补货' if days <= 90 else '库存充足'
        old_level = row.get('original_level') or row.get('support_replenish_level') or '未分层'
        original_qty = number(row.get('original_replenish_qty')) or Decimal(0)
        states = []
        if row.get('moq_status') == 'below_minimum':
            states.append('低于最小起订量')
        if row.get('history_recovery_flag') == 1:
            states.append('历史兜底标记')
        for field in ('replenish_block_reason', 'asin_merge_reason'):
            if row.get(field) and row[field] not in states:
                states.append(row[field])
        items.append({
            'country': row.get('country_category') or '', 'store': row.get('seller_name_new') or '',
            'msku': row.get('seller_sku_adj') or '', 'sku': row.get('max_sku') or '',
            'asin': row.get('max_asin') or '', 'product_name': row.get('max_local_name') or '',
            'original_level': old_level, 'new_level': level, 'new_level_sort': LEVELS.index(level) + 1,
            'level_changed': (level != old_level) if level != '无法计算' else None,
            'urgent_zero_qty': level == '紧急补货' and original_qty == 0,
            'preview_fulfillable_qty': display(qty), 'preview_daily_sales': display(daily, 6),
            'preview_support_days': display(days), 'original_support_days': display(row.get('inventory_support_days')),
            'link_fulfillable_qty': display(row.get('afn_fulfillable_quantity')),
            'link_daily_sales': display(row.get('daily_avg_sales'), 6),
            'stock_up_num': display(row.get('stock_up_num')), 'local_quantity': display(row.get('local_quantity')),
            'purchase_lead_days': display(row.get('effective_purchase_lead_days')),
            'original_replenish_qty': display(original_qty),
            'calculated_replenish_qty': display(row.get('calculated_replenish_qty')),
            'calculation_scope': '同ASIN产品组' if merged else '当前链接',
            'calculation_reason': reason,
            'calculation_source': (evidence or {}).get('source', '') if merged and not reason else ('结果快照' if not merged else ''),
            'special_states': states,
        })
    return items


def build_payload(items, *, dates, snapshot_date, country='all', store='all', keyword='',
                  new_level='all', changed_only=False, urgent_zero_only=False, page=1, page_size=50):
    keyword = keyword.strip().casefold()
    countries = sorted({i['country'] for i in items if i['country']})
    stores = sorted({i['store'] for i in items if i['store'] and (country == 'all' or i['country'] == country)})
    scoped = [i for i in items if (country == 'all' or i['country'] == country)
              and (store == 'all' or i['store'] == store)
              and (not keyword or keyword in i['msku'].casefold() or keyword in i['sku'].casefold())]
    counts = Counter(i['new_level'] for i in scoped)
    selected = [i for i in scoped if (new_level == 'all' or i['new_level'] == new_level)
                and (not changed_only or i['level_changed'] is True)
                and (not urgent_zero_only or i['urgent_zero_qty'])]
    selected.sort(key=lambda i: (i['new_level_sort'], i['preview_support_days'] if i['preview_support_days'] is not None else float('inf'),
                                  i['country'], i['store'], i['msku']))
    page_size = min(200, max(1, page_size))
    pages = max(1, ceil(len(selected) / page_size))
    page = min(pages, max(1, page))
    return {
        'snapshot_date': snapshot_date, 'dates': dates, 'countries': countries, 'stores': stores,
        'summary': {'total': len(scoped), 'levels': {level: counts[level] for level in LEVELS},
                    'changed': sum(i['level_changed'] is True for i in scoped),
                    'urgent_zero_qty': sum(i['urgent_zero_qty'] for i in scoped)},
        'items': selected[(page - 1) * page_size:page * page_size], 'total': len(selected),
        'page': page, 'page_size': page_size, 'pages': pages,
        'notice': '只读测试：当前可售库存 ÷ 当前加权日销，不扣采购交期。原补货量保持不变；未考虑在途到货时间。',
        'summary_scope': '统计当前国家类别、店铺、关键词范围内的全部明细行；点击卡片筛选表格。',
        'group_notice': GROUP_UNAVAILABLE if any(i['calculation_reason'] == GROUP_UNAVAILABLE for i in scoped) else '',
    }


class ReplenishmentLevelPreviewService:
    def __init__(self, source=None):
        self.source = source or replenishment_service

    def get_payload(self, snapshot_date='', **filters):
        selected = date.fromisoformat(snapshot_date) if snapshot_date else None
        with self.source.connect() as conn:
            try:
                with conn.cursor() as cursor:
                    # Server-enforced read-only transaction, stable across date and row reads.
                    cursor.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
                    cursor.execute('select distinct cur_date from dashboard_pur_plan_replenish_data order by cur_date desc')
                    dates = [str(r['cur_date']) for r in cursor.fetchall()]
                    if selected and str(selected) not in dates:
                        raise ValueError('该日期没有补货快照')
                    if not dates:
                        return build_payload([], dates=[], snapshot_date=None, **filters)
                    selected = selected or date.fromisoformat(dates[0])
                    params = self.source._with_display_level_params({'snapshot_date': selected})
                    cursor.execute(f'''select r.cur_date, r.country_category, r.seller_name_new,
                        r.seller_sku_adj, r.max_sku, r.max_asin, r.max_local_name,
                        r.afn_fulfillable_quantity, r.daily_avg_sales, r.inventory_support_days,
                        r.group_fulfillable_quantity, r.group_daily_avg_sales,
                        r.stock_up_num, r.local_quantity, r.effective_purchase_lead_days,
                        r.asin_merge_flag, r.asin_merge_reason, r.history_recovery_flag,
                        r.moq_status, r.replenish_block_reason, r.calculated_replenish_qty,
                        {self.source._display_level_expr('r')} as original_level,
                        {self.source._display_replenish_qty_expr('r')} as original_replenish_qty
                        from dashboard_pur_plan_replenish_data r
                        where r.cur_date = %(snapshot_date)s''', params)
                    rows = cursor.fetchall()
                    group_evidence = load_zero_stock_group_evidence(cursor, rows)
                return build_payload(build_preview_rows(rows, group_evidence), dates=dates, snapshot_date=str(selected), **filters)
            finally:
                conn.rollback()


preview_service = ReplenishmentLevelPreviewService()
