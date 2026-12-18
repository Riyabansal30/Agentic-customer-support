"""Return-refund and refund-status proposals. These tests do not touch Neon."""

import importlib.util
from pathlib import Path

from agent.actions import build_proposal

ROOT = Path(__file__).resolve().parents[1]


def _ticket(issue_type: str, description: str = "Can I get a refund?", created_at: str | None = None) -> dict:
    ticket = {
        "ticket_id": 9,
        "issue_type": issue_type,
        "issue_description": description,
    }
    if created_at is not None:
        ticket["created_at"] = created_at
    return ticket


def _order(**overrides) -> dict:
    order = {
        "order_id": 4,
        "order_amount": "40.00",
        "order_status": "delivered",
        "order_date": "2025-12-01T00:00:00+00:00",
        "delivery_date": "2026-01-01T00:00:00+00:00",
    }
    order.update(overrides)
    return order


def _evidence(issue_type: str, **overrides) -> dict:
    evidence = {
        "ticket": _ticket(issue_type, created_at="2026-01-31T00:00:00+00:00"),
        "order": _order(),
        "payments": [
            {"payment_id": 7, "order_id": 4, "payment_status": "succeeded", "amount": "40.00"}
        ],
        "refunds": [],
        "conflicts": [],
    }
    evidence.update(overrides)
    return evidence


def test_duplicate_payment_refund_is_unchanged():
    evidence = _evidence(
        "duplicate_payment",
        ticket=_ticket("duplicate_payment", "I was charged twice.", "2026-01-10T00:00:00+00:00"),
        payments=[
            {"payment_id": 7, "order_id": 4, "payment_status": "succeeded", "amount": "40.00"},
            {"payment_id": 8, "order_id": 4, "payment_status": "succeeded", "amount": "40.00"},
        ],
    )
    proposal = build_proposal(evidence, {"recommended_action": "decline_refund"})
    assert proposal["action"] == "refund_extra_charge"
    assert proposal["parameters"] == {"payment_id": 8, "order_id": 4, "amount": "40.00"}


def test_missing_delivery_date_asks_for_information():
    evidence = _evidence("refund_eligibility", order=_order(delivery_date=None))
    proposal = build_proposal(evidence, {"recommended_action": "decline_refund"})
    assert proposal["action"] == "request_more_information"
    assert "delivery date" in proposal["parameters"]["message"]
    assert "payment_id" not in proposal["parameters"]


def test_request_on_day_30_is_not_declined():
    evidence = _evidence(
        "refund_eligibility",
        ticket=_ticket("refund_eligibility", created_at="2026-01-31T00:00:00+00:00"),
    )
    proposal = build_proposal(evidence, {"recommended_action": "decline_refund"})
    assert proposal["action"] == "request_more_information"
    assert proposal["action"] != "refund_extra_charge"


def test_request_on_day_31_is_declined_from_the_recorded_dates():
    evidence = _evidence(
        "refund_eligibility",
        ticket=_ticket("refund_eligibility", created_at="2026-02-01T00:00:00+00:00"),
    )
    proposal = build_proposal(evidence, {"recommended_action": "request_more_information"})
    assert proposal["action"] == "decline_refund"
    assert "outside the 30-day" in proposal["parameters"]["message"]
    assert "processed" in proposal["parameters"]["message"]


def test_missing_or_conflicting_evidence_is_not_declined():
    missing_order = _evidence("refund_eligibility", order=None)
    assert build_proposal(missing_order, None)["action"] == "request_more_information"

    withheld = _evidence("refund_eligibility", order={"order_id": 4, "withheld": True})
    assert build_proposal(withheld, None)["action"] == "request_more_information"

    before_delivery = _evidence(
        "refund_eligibility",
        ticket=_ticket("refund_eligibility", created_at="2025-12-31T00:00:00+00:00"),
    )
    assert build_proposal(before_delivery, None)["action"] == "request_more_information"

    conflict = _evidence(
        "refund_eligibility",
        conflicts=[{"code": "refund_exceeds_payment"}],
    )
    assert build_proposal(conflict, None)["action"] == "request_more_information"


def test_failed_payment_inside_the_window_is_declined_from_the_payment_record():
    evidence = _evidence(
        "refund_eligibility",
        payments=[{"payment_id": 7, "order_id": 4, "payment_status": "failed", "amount": "40.00"}],
    )
    proposal = build_proposal(evidence, None)
    assert proposal["action"] == "decline_refund"
    assert "succeeded payment" in proposal["parameters"]["message"]


def test_non_refundable_item_with_a_delivery_date_is_declined():
    evidence = _evidence(
        "refund_eligibility",
        ticket=_ticket(
            "refund_eligibility",
            "Can I get a refund for a gift card purchase?",
            "2026-01-10T00:00:00+00:00",
        ),
    )
    proposal = build_proposal(evidence, None)
    assert proposal["action"] == "decline_refund"


def test_model_cannot_turn_a_return_into_a_duplicate_refund():
    evidence = _evidence("refund_eligibility")
    proposal = build_proposal(evidence, {"recommended_action": "refund_extra_charge"})
    assert proposal["action"] != "refund_extra_charge"


def test_refund_status_uses_stored_refund_rows():
    evidence = _evidence(
        "refund_status",
        refunds=[{"refund_id": 3, "payment_id": 7, "amount": "40.00", "refund_status": "processed"}],
    )
    proposal = build_proposal(evidence, {"recommended_action": "decline_refund"})
    assert proposal["action"] == "no_action"
    assert "refund 3 is processed" in proposal["parameters"]["message"]
    assert "No new refund" in proposal["parameters"]["message"]


def test_refund_status_without_a_record_asks_for_information():
    proposal = build_proposal(_evidence("refund_status"), {"recommended_action": "decline_refund"})
    assert proposal["action"] == "request_more_information"


def test_delivery_date_migration_links_to_the_initial_revision():
    initial = _load_revision("20261216_0001_initial_schema.py")
    added = _load_revision("20261218_0002_add_order_delivery_date.py")
    assert added.down_revision == initial.revision == "0001_initial_schema"
    assert added.revision == "20261218_0002"


def _load_revision(name: str):
    path = ROOT / "alembic" / "versions" / name
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
