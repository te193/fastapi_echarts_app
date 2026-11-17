from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Event
from unittest.mock import MagicMock, Mock, patch

import pytest

from app.services.query_cache import QueryCache
from app.services.replenishment_data import ReplenishmentDataService
from app.services.replenishment_capacity import ReplenishmentCapacityService


def test_cache_isolates_keys_copies_values_expires_and_bounds_memory():
    clock = [0]
    cache = QueryCache(ttl=60, max_entries=2, clock=lambda: clock[0])
    loader = Mock(return_value={"items": [{"qty": 10}]})
    cache.get("a", loader)["items"][0]["qty"] = 99
    assert cache.get("a", loader)["items"][0]["qty"] == 10
    assert loader.call_count == 1
    cache.get("b", loader)
    cache.get("c", loader)
    cache.get("a", loader)
    assert loader.call_count == 4
    clock[0] = 61
    cache.get("a", loader)
    assert loader.call_count == 5


def test_cache_does_not_store_failures():
    cache = QueryCache()
    loader = Mock(side_effect=[RuntimeError("offline"), [1]])
    with pytest.raises(RuntimeError):
        cache.get("a", loader)
    assert cache.get("a", loader) == [1]
    assert loader.call_count == 2


def test_cache_coalesces_concurrent_loaders_without_blocking_other_keys():
    cache = QueryCache()
    started, release = Event(), Event()
    def load():
        started.set()
        assert release.wait(5)
        return [1]
    loader = Mock(side_effect=load)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(cache.get, "a", loader)
        assert started.wait(5)
        second = pool.submit(cache.get, "a", loader)
        assert pool.submit(cache.get, "b", lambda: [2]).result(2) == [2]
        release.set()
        assert first.result(2) == second.result(2) == [1]
    assert loader.call_count == 1


def payload_service():
    service = ReplenishmentDataService()
    service.connect = MagicMock()
    service._data_revision = Mock(return_value=("v1",))
    service._latest_date = Mock(return_value=date(2026, 11, 2))
    service._summary = Mock(return_value={"replenish_qty": 10})
    service._level_summary = Mock(return_value=[{"level": "x"}])
    service._level_flow_summary = Mock(return_value={"dates": {}, "levels": {}})
    service._items = Mock(return_value=([{"replenish_qty": 10}], 100))
    service._capacity_demand_items = Mock(return_value=[{"replenish_qty": 10}])
    service._meta = Mock(return_value={})
    service._attach_product_tags = Mock()
    return service


def test_page_and_sort_reuse_summaries_but_filters_period_and_revision_are_isolated():
    service = payload_service()
    with patch.object(ReplenishmentCapacityService, "enrich"):
        first = service.get_payload(page=1)
        first["summary"]["replenish_qty"] = 999
        second = service.get_payload(page=2, sort_field="replenish_qty", sort_dir="desc")
        assert second["summary"]["replenish_qty"] == 10
        assert service._summary.call_count == 1
        assert service._level_flow_summary.call_count == 1
        assert service._items.call_count == 2
        service.get_payload(level="紧急补货")
        assert service._summary.call_count == 2
        assert service._level_flow_summary.call_count == 1
        service.get_payload(site="欧洲站")
        service.get_payload(category_period_days=7)
        service._data_revision.return_value = ("v2",)
        service.get_payload()
        assert service._summary.call_count == 5
        assert service._level_flow_summary.call_count == 4


def test_capacity_cache_is_per_service_query_and_arguments_and_returns_copies():
    conn = MagicMock()
    cursor = conn.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [{"value": 1}]
    service = ReplenishmentCapacityService(lambda: conn)
    first = service._query_source(("fees", "select value where month=%s", ("2026-11",)))
    first[1][0]["value"] = 2
    assert service._query_source(("fees", "select value where month=%s", ("2026-11",)))[1][0]["value"] == 1
    assert cursor.execute.call_count == 1
    service._query_source(("fees", "select value where month=%s", ("2026-10",)))
    assert cursor.execute.call_count == 2


def test_capacity_failed_query_is_retried_and_other_instances_cannot_share_results():
    conn = MagicMock()
    cursor = conn.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.execute.side_effect = [RuntimeError("offline"), None, None]
    cursor.fetchall.return_value = [{"value": 1}]
    job = ("fees", "select value", ())
    service = ReplenishmentCapacityService(lambda: conn)
    with pytest.raises(RuntimeError):
        service._query_source(job)
    assert service._query_source(job)[1] == [{"value": 1}]
    ReplenishmentCapacityService(lambda: conn)._query_source(job)
    assert cursor.execute.call_count == 3


def test_revision_changes_for_backfills_metrics_updates_and_previous_date_changes():
    service = ReplenishmentDataService()
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    service._previous_date = Mock(return_value=date(2026, 11, 1))
    cursor.fetchone.side_effect = [
        {"n": 10, "updated": "a"}, {"n": 20, "updated": "b"},
        {"n": 11, "updated": "a"}, {"n": 20, "updated": "b"},
        {"n": 11, "updated": "a"}, {"n": 20, "updated": "c"},
        {"n": 11, "updated": "a"}, {"n": 20, "updated": "c"},
    ]
    versions = [service._data_revision(conn, date(2026, 11, 2)) for _ in range(3)]
    service._previous_date.return_value = date(2026, 10, 31)
    versions.append(service._data_revision(conn, date(2026, 11, 2)))
    assert len(set(versions)) == 4
