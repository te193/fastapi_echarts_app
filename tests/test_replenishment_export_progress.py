"""Export progress reflects full detail rows only and lives for one request."""
from unittest.mock import patch

from fastapi.testclient import TestClient
from app import main


def test_progress_uses_full_detail_once_and_excludes_appendices():
    events = []
    payload = {
        "columns": [{"name": "seller_sku_adj", "label": "MSKU"}],
        "rows": [
            {"seller_sku_adj": "new", "replenish_qty": 100, "trial_fixed_replenish_qty": 100},
            {"seller_sku_adj": "old", "replenish_qty": 20, "support_replenish_level_sort": 2},
            {"seller_sku_adj": "zero", "replenish_qty": 0},
        ],
        "clearance_rows": [{"seller_sku_adj": "zero", "reference_qty": 5}],
    }
    content = main.build_replenishment_xlsx(payload, progress=lambda *args: events.append(args))
    assert content.startswith(b"PK")
    assert events == [
        ("preparing", 0, 3), ("writing", 1, 3), ("writing", 2, 3),
        ("writing", 3, 3), ("packing", 3, 3),
    ]


def test_active_counters_are_isolated_and_cleaned_on_failure_and_success():
    client = TestClient(main.app)
    url = "/api/replenishment/export"
    key = {"X-Export-Id": "a" * 32}

    def status(headers=key):
        response = client.get(url + "/progress", headers=headers)
        assert response.headers["cache-control"] == "no-store"
        return response.json()

    with main._track_export("a" * 32) as report:
        assert status() == {"stage": "querying"}
        report("writing", 2, 6)
        assert status() == {"stage": "writing", "rows": 2, "total": 6}
        assert status({"X-Export-Id": "b" * 32}) == {"stage": "unavailable"}
        assert client.get(url, headers=key).status_code == 409
    assert status() == {"stage": "unavailable"}

    with patch("app.replenishment_routes.replenishment_service") as service:
        service.get_export_payload.side_effect = RuntimeError("private database information")
        failed = client.get(url, headers=key)
        assert failed.status_code == 500 and "无法读取补货明细" in failed.json()["detail"]
        assert "private" not in failed.text
        assert status() == {"stage": "unavailable"}
        service.get_export_payload.side_effect = None
        service.get_export_payload.return_value = {"columns": [], "rows": []}
        result = client.get(url, headers=key)
        assert result.status_code == 200 and result.headers["X-Export-Rows"] == "0"
        assert status() == {"stage": "unavailable"}
