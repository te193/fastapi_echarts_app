"""Local explicit holds are independent of the refreshed remote clearance list."""
import json
import re
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parents[1] / 'config' / 'replenishment_manual_holds.json'


def load_holds(path=CONFIG_PATH):
    records = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(records, list):
        raise ValueError('临时禁补配置必须为列表')
    holds = []
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get('enabled'), bool):
            raise ValueError('临时禁补配置缺少有效enabled状态')
        if not record['enabled']:
            continue
        item = {key: str(record.get(key) or '').strip() for key in ('country_category', 'store', 'msku')}
        if not all(item.values()) or item['store'] == '全部':
            raise ValueError('临时禁补必须明确国家类别、具体店铺和MSKU')
        item['store'] = item['store'].lower()
        holds.append(item)
    return holds


def manual_hold_condition(alias, holds=None):
    if not re.fullmatch(r'[a-zA-Z_][a-zA-Z_0-9]*', alias):
        raise ValueError('Invalid SQL alias')
    quote = lambda value: "'" + value.replace('\\', '\\\\').replace("'", "''") + "'"
    conditions = []
    for item in load_holds() if holds is None else holds:
        conditions.append(f"({alias}.country_category={quote(item['country_category'])} "
            f"and lower(trim({alias}.seller_name_new))={quote(item['store'])} "
            f"and trim({alias}.seller_sku_adj)={quote(item['msku'])})")
    return '(' + ' or '.join(conditions) + ')' if conditions else '(0=1)'
