"""Grounding checks that do not call Gemini or the database."""

from agent.report import (
    ClaimKind,
    Confidence,
    Finding,
    InvestigationReport,
    PolicyReference,
    RecommendedAction,
    apply_proposal,
    apply_terminal_outcome,
    downgrade_report,
    ground_model_report,
    needs_regeneration,
)


def _evidence():
    return {
        "ticket": {
            "ticket_id": 1,
            "category": "payments",
            "priority": "high",
            "issue_type": "duplicate_payment",
            "issue_description": "I was charged twice.",
        },
        "customer": {"customer_id": 2, "name": "Ada"},
        "order": {"order_id": 3, "order_status": "confirmed", "order_amount": "40.00"},
        "payments": [
            {"payment_id": 4, "payment_status": "succeeded", "amount": "40.00"},
            {"payment_id": 5, "payment_status": "succeeded", "amount": "40.00"},
        ],
        "refunds": [],
        "gaps": [],
        "conflicts": [
            {
                "code": "duplicate_succeeded_payments",
                "detail": "The order has more than one succeeded payment.",
                "sources": ["payment:4", "payment:5"],
            }
        ],
        "sources": ["ticket:1", "customer:2", "order:3", "payment:4", "payment:5"],
    }


def _policies():
    return [
        {
            "source_document": "duplicate-payment-procedure.md",
            "section_title": "Refund the extra charge",
            "chunk_id": "duplicate#refund#00",
            "text": "Refund only the extra succeeded charge after human approval.",
        }
    ]


def _model_report():
    return InvestigationReport(
        ticket_id=99,
        issue_summary="Two succeeded payments.",
        findings=[
            Finding(statement="A payment that does not exist succeeded.", kind=ClaimKind.CONFIRMED, source="payment:999"),
            Finding(statement="The records show two charges.", kind=ClaimKind.INTERPRETATION, source="analysis"),
        ],
        root_cause="The customer was charged twice.",
        supporting_evidence=[
            Finding(statement="Invented support.", kind=ClaimKind.CONFIRMED, source="refund:8"),
        ],
        policy_references=[
            PolicyReference(source_document="missing.md", section_title="Missing", chunk_id="not-retrieved"),
        ],
        recommended_action=RecommendedAction.REFUND_EXTRA_CHARGE,
        explanation="The extra charge can be refunded.",
        confidence=Confidence.HIGH,
        missing_information=[],
        unresolved_concerns=[],
    )


def test_invented_citations_are_removed_and_conflicts_stay_visible():
    grounded, problems = ground_model_report(_model_report(), _evidence(), _policies())

    assert needs_regeneration(problems)
    assert grounded["ticket_id"] == 1
    assert all(item["source"] != "payment:999" for item in grounded["findings"])
    assert all(item["source"] != "refund:8" for item in grounded["supporting_evidence"])
    assert all(item["chunk_id"] != "not-retrieved" for item in grounded["policy_references"])
    assert any(item["source"] == "payment:4" for item in grounded["supporting_evidence"])
    assert "The order has more than one succeeded payment." in grounded["unresolved_concerns"]
    assert grounded["confidence"] == "medium"
    assert grounded["root_cause_kind"] == "interpretation"


def test_ungrounded_policy_action_is_not_proposed():
    grounded, _problems = ground_model_report(_model_report(), _evidence(), [])
    report, proposal = apply_proposal(
        grounded,
        {"action": "refund_extra_charge", "parameters": {"payment_id": 5, "amount": "40.00", "order_id": 3}},
        [],
        _evidence(),
    )

    assert proposal["action"] == "request_more_information"
    assert report["inconclusive"] is True
    assert report["recommended_action"] == "request_more_information"
    assert "payment_id" not in report["action_parameters"]


def test_terminal_outcome_preserves_the_original_findings():
    grounded, _problems = ground_model_report(_model_report(), _evidence(), _policies())
    report, _proposal = apply_proposal(
        grounded,
        {"action": "refund_extra_charge", "parameters": {"payment_id": 5, "amount": "40.00", "order_id": 3}},
        _policies(),
        _evidence(),
    )
    original_findings = list(report["findings"])
    finished = apply_terminal_outcome(
        report,
        {
            "status": "resolved",
            "verified": True,
            "executed": True,
            "detail": "Refund 9 recorded.",
            "action": "refund_extra_charge",
            "refund_id": 9,
        },
        {
            "approval_id": 4,
            "status": "approved",
            "proposed_action": "refund_extra_charge",
            "action_parameters": {"payment_id": 5, "amount": "40.00", "order_id": 3},
            "reviewer": "Avery",
            "decided_at": None,
        },
        "resolved",
    )

    assert finished["findings"] == original_findings
    assert finished["original_investigation"]["findings"] == original_findings
    assert finished["approval"]["status"] == "approved"
    assert finished["execution"]["refund_id"] == 9
    assert finished["verification"]["verified"] is True
    assert finished["final_ticket_status"] == "resolved"
    assert "duplicate#refund#00" in {item["chunk_id"] for item in finished["policy_references"]}


def test_downgrade_drops_uncited_conclusions():
    grounded, problems = ground_model_report(_model_report(), _evidence(), _policies())
    downgraded = downgrade_report(grounded, problems)

    assert downgraded["inconclusive"] is True
    assert downgraded["confidence"] == "low"
    assert all(item["source"] != "payment:999" for item in downgraded["findings"])

def test_paid_cancellation_removes_stale_recommendation_note():
    report = {
        "ticket_id": 101,
        "recommended_action": "refund_extra_charge",
        "missing_information": [
            "The recommendation was changed from refund_extra_charge to request_more_information because the payment records do not support the original action.",
            "The customer has not provided a preferred cancellation reason.",
        ],
        "policy_references": [],
        "explanation": "Original explanation.",
    }
    policies = [
        {
            "source_document": "order-cancellation-policy.md",
            "section_title": "How to handle the request",
            "chunk_id": "cancellation#refund#01",
            "text": "Cancel confirmed orders and refund successful payments.",
        }
    ]
    evidence = {
        "ticket": {"ticket_id": 101},
    }
    proposal = {
        "action": "cancel_order_and_refund",
        "parameters": {
            "order_id": 66,
            "payment_id": 78,
            "amount": "1500.00",
            "expected_status": "confirmed",
        },
    }

    updated, _ = apply_proposal(report, proposal, policies, evidence)

    assert updated["recommended_action"] == "cancel_order_and_refund"
    assert updated["missing_information"] == [
        "The customer has not provided a preferred cancellation reason."
    ]
