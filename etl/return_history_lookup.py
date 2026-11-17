"""Native-column covering index for unchanged inventory history reads."""
import re

INDEX='idx_return_strategy_history'
COLUMNS=('country_category','seller_name_new','seller_sku_adj','snapshot_date','afn_fulfillable_quantity')


def _read(cursor,schema=None):
    scope='table_schema=%s' if schema else 'table_schema=database()'
    cursor.execute(f'''select column_name as column_name,non_unique as non_unique,sub_part as sub_part,collation as direction
        from information_schema.statistics where {scope}
        and table_name='dashboard_inventory_daily_snapshot' and index_name='{INDEX}'
        order by seq_in_index''',(schema,) if schema else None)
    return cursor.fetchall()


def _matches(rows):
    return (tuple(r.get('column_name') for r in rows)==COLUMNS
            and all(r.get('non_unique')==1 and r.get('sub_part') is None and r.get('direction')=='A' for r in rows))


def ensure_index(cursor,schema):
    if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]{0,63}',schema):raise ValueError('invalid schema')
    rows=_read(cursor,schema)
    if rows:
        if not _matches(rows):raise RuntimeError('inventory history index definition changed')
        return
    fields=','.join('`'+c+'`' for c in COLUMNS)
    cursor.execute(f'alter table `{schema}`.`dashboard_inventory_daily_snapshot` add key `{INDEX}` ({fields})')


def read_index(cursor):
    # Standalone/dry-run strategy calls still work on a schema not yet migrated.
    return INDEX if _matches(_read(cursor)) else 'idx_sku'
