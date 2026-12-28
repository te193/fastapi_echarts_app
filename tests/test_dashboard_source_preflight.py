from datetime import date

import pytest

from etl.dashboard_daily_update import SchemaConfig
from etl.dashboard_source_preflight import SOURCE_READINESS_CHECKS, PreflightFailure, check_source_readiness


def test_source_preflight_rejects_missing_required_business_date():
    conn = FakePreflightConnection(
        {
            "product_performance_daily_source": 0,
            "regular_sales_role_source": (1, 1, 1),
            "restock_snapshot_source": 49804,
            "inventory_snapshot_source": 16575,
            "listing_price_snapshot_source": 61000,
            "limit_price_source_current": 3200,
            "dws_product_operation_status_daily": 100,
            "dws_product_new_product_purchase_advice": 3,
        }
    )

    with pytest.raises(PreflightFailure, match="product_performance_daily_source.*2026-06-26"):
        check_source_readiness(conn, schema_config(), preflight_params())


def test_source_preflight_returns_counts_when_all_required_sources_are_ready():
    conn = FakePreflightConnection(
        {
            "product_performance_daily_source": 18527,
            "regular_sales_role_source": (1, 1, 1),
            "restock_snapshot_source": 49804,
            "inventory_snapshot_source": 16575,
            "listing_price_snapshot_source": 61000,
            "limit_price_source_current": 3200,
            "dws_product_operation_status_daily": 100,
            "dws_product_new_product_purchase_advice": 3,
        }
    )

    results = check_source_readiness(conn, schema_config(), preflight_params())

    assert [result.name for result in results] == [
        "product_performance_daily_source",
        "restock_snapshot_source",
        "inventory_snapshot_source",
        "listing_price_snapshot_source",
        "limit_price_source_current",
        "dws_product_operation_status_daily",
        "dws_product_new_product_purchase_advice",
        "regular_sales_role_source",
    ]
    assert results[0].row_count == 18527
    assert all(call["params"]["biz_date"] == date(2026, 6, 26) for call in conn.calls)


def test_preflight_only_requires_regular_replenishment_roles_not_legacy_label_evidence():
    conn = FakePreflightConnection({
        "product_performance_daily_source": 10,
        "regular_sales_role_source": (1, 1, 1),
        "restock_snapshot_source": 10,
        "inventory_snapshot_source": 10,
        "listing_price_snapshot_source": 10,
        "limit_price_source_current": 10,
        "dws_product_operation_status_daily": 100,
        "dws_product_new_product_purchase_advice": 3,
    })
    results = check_source_readiness(conn, schema_config(), preflight_params())
    assert len(results) == 8
    assert results[-1].role_ready == (True, True, True)
    assert all("dws_标签详情表" not in call["sql"] for call in conn.calls)


def schema_config():
    return SchemaConfig(
        target_schema="etl_datasync_test",
        etl_source_schema="etl_datasync",
        dwd_source_schema="dwd_datasync",
        pricing_source_schema="temporary_dwd",
    )


def preflight_params():
    return {
        "biz_date": date(2026, 6, 26),
        "snapshot_date": date(2026, 6, 27),
        "next_snapshot_date": date(2026, 6, 28),
        "product_start_date": date(2026, 5, 8),
        "product_end_date": date(2026, 6, 26),
        "next_product_end_date": date(2026, 6, 27),
        "product_full_load": 0,
    }


class FakePreflightCursor:
    def __init__(self, conn):
        self.conn = conn
        self.current_name = ""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=None):
        for name in self.conn.counts:
            if "/* " + name + " */" in sql:
                self.current_name = name
                break
        self.conn.calls.append({"sql": sql, "params": params, "name": self.current_name})
        return 1

    def fetchone(self):
        rows = self.conn.counts[self.current_name]
        if self.current_name == "regular_sales_role_source":
            return dict(zip(("ready_90d", "ready_180d", "ready_365d"), rows))
        if self.current_name == "dws_product_new_product_purchase_advice":
            return {"row_count": rows, "expected_count": rows}
        return {"row_count": rows}


class FakePreflightConnection:
    def __init__(self, counts):
        self.counts = counts
        self.calls = []

    def cursor(self):
        return FakePreflightCursor(self)


@pytest.fixture
def trial_source():
    # Exercise the actual date predicate and joins without writing to the remote database.
    import sqlite3
    from contextlib import contextmanager

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        attach ':memory:' as dws_datasync;
        create table dws_datasync.dws_标签表汇总
            (data_date text, entity_type text, label_period text, label_id integer);
        create table dws_datasync.dws_product_operation_status_daily
            (data_date text, entity_type text, status_id int, country_category text, store text, msku text);
        create table dws_datasync.dws_product_new_product_purchase_advice
            (data_date text, country_category text, store text, msku text, recommended_purchase_qty int);
        insert into dws_datasync.dws_product_operation_status_daily values
            ('2026-06-27','sales_key',302,'欧洲站','店铺','A'),
            ('2026-06-26','product',302,'欧洲站','店铺','B');
    """)

    class Source:
        @contextmanager
        def cursor(self):
            yield self

        def execute(self, sql, params):
            self.result = db.execute(sql.replace("%(biz_date)s", ":biz_date"), {"biz_date": str(params["biz_date"])})

        def fetchone(self):
            return dict(self.result.fetchone())

    def check(*, roles=False):
        selected = tuple(c for c in SOURCE_READINESS_CHECKS if
                         (c.name == "regular_sales_role_source" if roles else c.name.startswith("dws_product_")))
        return check_source_readiness(Source(), schema_config(), preflight_params(), selected)

    try:
        yield db, check
    finally:
        db.close()


def test_status_requires_business_day_sales_keys_but_zero_trials_is_valid(trial_source, capsys):
    db, check = trial_source
    with pytest.raises(PreflightFailure, match="dws_product_operation_status_daily.*2026-06-26"):
        check()
    assert "[skipped] source_preflight dws_product_new_product_purchase_advice" in capsys.readouterr().out
    db.execute("insert into dws_datasync.dws_product_operation_status_daily values ('2026-06-26','sales_key',301,'欧洲站','店铺','A')")
    assert [r.row_count for r in check()] == [1, 0]


def test_advice_requires_exact_keys_and_not_a_positive_quantity(trial_source):
    db, check = trial_source
    db.executescript("""
        insert into dws_datasync.dws_product_operation_status_daily values
            ('2026-06-26','sales_key',302,'欧洲站','店铺','A'),
            ('2026-06-26','sales_key',302,'欧洲站','店铺','B');
        insert into dws_datasync.dws_product_new_product_purchase_advice values
            ('2026-06-27','欧洲站','店铺','A',100),
            ('2026-06-26','英国站','店铺','A',100),
            ('2026-06-26','欧洲站','其他','A',100),
            ('2026-06-26','欧洲站','店铺','C',100);
    """)
    with pytest.raises(PreflightFailure, match="dws_product_new_product_purchase_advice.*2026-06-26.*缺失=2"):
        check()
    add = "insert into dws_datasync.dws_product_new_product_purchase_advice values ('2026-06-26','欧洲站','店铺',?,?)"
    db.execute(add, ("A", None))
    with pytest.raises(PreflightFailure, match="缺失=1"):
        check()
    db.execute(add, ("A", 100))
    with pytest.raises(PreflightFailure, match="缺失=1.*重复=1"):
        check()
    db.execute("delete from dws_datasync.dws_product_new_product_purchase_advice where recommended_purchase_qty=100")
    db.execute(add, ("B", 0))
    assert [r.row_count for r in check()] == [2, 2]
    db.execute(add, ("B", 200))
    with pytest.raises(PreflightFailure, match="重复=1"):
        check()


def test_blank_trial_key_is_blocked_even_with_a_matching_row(trial_source):
    db, check = trial_source
    db.executescript("""
        insert into dws_datasync.dws_product_operation_status_daily values
            ('2026-06-26','sales_key',302,'欧洲站','店铺',' ');
        insert into dws_datasync.dws_product_new_product_purchase_advice values
            ('2026-06-26','欧洲站','店铺',' ',100);
    """)
    with pytest.raises(PreflightFailure, match="无效键=1"):
        check()


@pytest.mark.parametrize("missing", [(90,), (180,), (365,), (90, 180, 365), ()])
def test_regular_roles_require_each_period_for_the_right_day_entity_and_role(trial_source, missing):
    db, check = trial_source
    insert = "insert into dws_datasync.dws_标签表汇总 values (?,?,?,?)"
    for span in (90, 180, 365):
        period = f"{span}d"
        db.executemany(insert, [
            ("2026-06-25", "sales_key", period, 101),
            ("2026-06-26", "product", period, 102),
            ("2026-06-26", "sales_key", period, 302),
            ("2026-06-26", "sales_key", "30d", 101),
        ])
        if span not in missing:
            db.executemany(insert, [("2026-06-26", "sales_key", period, role)
                                    for role in (101, 102, 103, 104)])
    if missing:
        with pytest.raises(PreflightFailure) as failure:
            check(roles=True)
        assert "regular_sales_role_source required_date=2026-06-26" in str(failure.value)
        assert "缺失周期=" + ",".join(f"{n}天" for n in missing) in str(failure.value)
    else:
        result, = check(roles=True)
        assert result.ready and result.row_count is None
        assert "就绪周期=3/3" in result.counts()
