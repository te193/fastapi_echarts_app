from datetime import date
from unittest.mock import MagicMock, patch

from app.services.replenishment_data import ReplenishmentDataService


def test_dated_trial_evidence_is_scoped_cached_and_does_not_change_snapshot():
    service = ReplenishmentDataService()
    service.connect_source = MagicMock()
    day = date(2026, 12, 24)
    item = dict(country="欧洲站", store="A", msku="M", replenish_qty=0,
                replenish_block_reason="新品期无有效采购建议")
    regular = dict(item, regular_rule_version="v1")
    advice = dict(country_category="欧洲站", store="a", msku="m", stage_id=1,
                  stage_name="首批试销", first_sellable_date=date(2026, 12, 17),
                  prerequisite_met=0, recommended_purchase_qty=None, purchase_status="not_eligible",
                  reason="7天合计11件，日均未超过2件")
    other = dict(item, store="B")
    with patch("app.services.replenishment_trial_export.load_trial_advice", return_value=[advice]) as fetch:
        service._attach_trial_decisions([regular], day)
        fetch.assert_not_called()
        service._attach_trial_decisions([item, other], day)
        service._attach_trial_decisions([dict(item)], day)
        assert fetch.call_count == 1 and fetch.call_args.args[1] == date(2026, 12, 23)
    assert item["trial_advice"]["reason"] == advice["reason"]
    assert item["trial_advice"]["first_sellable_date"] == "2026-12-17"
    assert item["replenish_qty"] == 0 and item["replenish_block_reason"] == "新品期无有效采购建议"
    assert not other.get("trial_advice") and "trial_advice" not in regular


def test_optional_source_outage_preserves_snapshot_and_retries():
    service = ReplenishmentDataService()
    service.connect_source = MagicMock(side_effect=OSError("offline"))
    item = dict(country="欧洲站", store="A", msku="M", replenish_qty=0,
                replenish_block_reason="新品期无有效采购建议")
    for _ in range(2):
        service._attach_trial_decisions([item], date(2026, 12, 24))
    assert service.connect_source.call_count == 2
    assert item["replenish_block_reason"] == "新品期无有效采购建议"
    assert not item.get("trial_advice")
