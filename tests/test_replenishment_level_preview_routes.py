from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import replenishment_level_preview_routes as routes


def client():
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def test_page_is_independent_and_has_read_only_label():
    response = client().get('/replenishment-level-preview')
    assert response.status_code == 200
    assert '补货分层测试' in response.text
    assert 'replenishment_level_preview.js' in response.text
    assert 'replenishment.js' not in response.text
    assert 'page_usage.js' not in response.text


def test_api_forwards_filters_and_validates_date_and_page(monkeypatch):
    service = Mock()
    service.get_payload.return_value = {'total': 0, 'items': []}
    monkeypatch.setattr(routes, 'preview_service', service)
    response = client().get('/api/replenishment-level-preview', params={
        'snapshot_date': '2026-10-28', 'keyword': 'JKM-012a', 'new_level': '紧急补货',
        'changed_only': 'true', 'urgent_zero_only': 'true', 'page': 2, 'page_size': 25,
    })
    assert response.status_code == 200
    args = service.get_payload.call_args.kwargs
    assert args['snapshot_date'] == '2026-10-28'
    assert args['changed_only'] is True and args['urgent_zero_only'] is True
    assert args['page'] == 2 and args['page_size'] == 25
    for params in ({'snapshot_date': '2026-02-30'}, {'page': 0}, {'page_size': 201}, {'new_level': 'invalid'}):
        assert client().get('/api/replenishment-level-preview', params=params).status_code == 422


def test_errors_do_not_leak_database_details(monkeypatch):
    service = Mock()
    monkeypatch.setattr(routes, 'preview_service', service)
    service.get_payload.side_effect = RuntimeError('secret database connection')
    response = client().get('/api/replenishment-level-preview')
    assert response.status_code == 503
    assert 'secret' not in response.text
    service.get_payload.side_effect = ValueError('该日期没有补货快照')
    assert client().get('/api/replenishment-level-preview', params={'snapshot_date': '2000-01-01'}).status_code == 404


def test_registered_alongside_original_routes():
    from app.main import app
    paths = {r.path: r.endpoint.__name__ for r in app.routes if hasattr(r, 'endpoint')}
    assert '/replenishment-level-preview' in paths
    assert '/api/replenishment-level-preview' in paths
    assert paths['/replenishment'] == 'replenishment_page'
    assert paths['/api/replenishment'] == 'api_replenishment'
