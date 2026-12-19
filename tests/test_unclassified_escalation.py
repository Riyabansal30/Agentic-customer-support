"""Unclassified tickets wait for escalation approval. These tests do not touch Neon."""

from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker

from agent.actions import (
    ApprovalServiceError,
    build_proposal,
    execute_approved_action,
    record_decision,
    verify_recorded_outcome,
)
from agent.report import (
    ClaimKind,
    Confidence,
    Finding,
    InvestigationReport,
    RecommendedAction,
    apply_proposal,
    ground_model_report,
    parse_case_report,
)
from agent.runtime import persist_terminal
from app.database import session_scope
from app.models import ActionLog, Approval, Base, Customer, Investigation, Ticket
from app.models.enums import (
    ApprovalDecision,
    InvestigationStatus,
    TicketPriority,
    TicketSource,
    TicketStatus,
)
from app.services.classification import build_classifier
from worker.intake import classify_next_new, schedule_next_classified

NOW = datetime(2026, 1, 10, tzinfo=timezone.utc)
UNMATCHED = "The colour of the box is not the shade I expected."
AMBIGUOUS = "Please cancel my order and can I get a refund?"
CLASSIFIED = "Please cancel my order."


def test_unclassified_report_generation_accepts_a_missing_category():
    evidence = {
        "ticket": {
            "ticket_id": 30,
            "category": None,
            "priority": "medium",
            "issue_type": "unclassified",
            "issue_description": UNMATCHED,
        },
        "customer": {"customer_id": 1, "name": "Ada"},
        "order": None,
        "payments": [],
        "refunds": [],
        "gaps": [{"field": "order", "detail": "The ticket is not linked to an order."}],
        "conflicts": [],
        "sources": ["ticket:30", "customer:1"],
    }
    report = InvestigationReport(
        ticket_id=30,
        issue_summary="The ticket could not be classified.",
        findings=[
            Finding(
                statement="The ticket is unclassified.",
                kind=ClaimKind.INTERPRETATION,
                source="analysis",
            )
        ],
        root_cause="The description does not match one support category.",
        supporting_evidence=[],
        policy_references=[],
        recommended_action=RecommendedAction.REQUEST_MORE_INFORMATION,
        explanation="A specialist should review the unclassified ticket.",
        confidence=Confidence.MEDIUM,
        missing_information=[],
        unresolved_concerns=[],
    )
    grounded, _problems = ground_model_report(report, evidence, [])
    parsed = parse_case_report(grounded)
    assert grounded["category"] is None
    assert parsed is not None
    assert parsed.category is None
    assert parsed.ticket_id == 30


def test_build_proposal_escalates_an_unclassified_ticket():
    evidence = {
        "ticket": {
            "ticket_id": 30,
            "category": None,
            "issue_type": "unclassified",
            "issue_description": UNMATCHED,
        }
    }
    proposal = build_proposal(evidence, {"recommended_action": "request_more_information"})
    assert proposal["action"] == "escalate_for_review"
    assert proposal["parameters"] == {"reason": UNMATCHED}


def test_build_proposal_leaves_a_classified_cancellation_unchanged():
    evidence = {
        "ticket": {
            "ticket_id": 31,
            "category": "orders",
            "issue_type": "cancellation_request",
            "issue_description": CLASSIFIED,
        },
        "order": {
            "order_id": 10,
            "order_amount": "40.00",
            "order_status": "pending",
        },
        "payments": [
            {"payment_id": 20, "order_id": 10, "payment_status": "failed", "amount": "40.00"}
        ],
        "refunds": [],
        "conflicts": [],
    }
    proposal = build_proposal(evidence, {"recommended_action": "request_more_information"})
    assert proposal["action"] == "cancel_order"
    assert proposal["parameters"] == {"order_id": 10, "expected_status": "pending"}


def test_apply_proposal_keeps_unclassified_escalation_without_policy():
    evidence = {
        "ticket": {
            "ticket_id": 30,
            "category": None,
            "issue_type": "unclassified",
            "issue_description": UNMATCHED,
        }
    }
    proposal = build_proposal(evidence, {"recommended_action": "no_action"})
    report, attached = apply_proposal(
        {
            "recommended_action": "request_more_information",
            "explanation": "The ticket needs a specialist.",
            "policy_references": [],
            "missing_information": [],
        },
        proposal,
        [],
        evidence,
    )
    assert attached["action"] == "escalate_for_review"
    assert attached["parameters"] == {"reason": UNMATCHED}
    assert report["recommended_action"] == "escalate_for_review"
    assert report["action_parameters"] == {"reason": UNMATCHED}


def test_apply_proposal_still_downgrades_a_classified_escalation_without_policy():
    evidence = {
        "ticket": {
            "ticket_id": 32,
            "category": "payments",
            "issue_type": "duplicate_payment",
            "issue_description": "I was charged twice and this is fraud.",
        }
    }
    report, attached = apply_proposal(
        {
            "recommended_action": "escalate_for_review",
            "explanation": "Fraud wording.",
            "policy_references": [],
            "missing_information": [],
        },
        {"action": "escalate_for_review", "parameters": {"reason": "I was charged twice and this is fraud."}},
        [],
        evidence,
    )
    assert attached["action"] == "request_more_information"
    assert report["recommended_action"] == "request_more_information"


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        if "CREATE" in statement.upper():
            statement = (
                statement.replace("JSONB", "JSON")
                .replace("::jsonb", "")
                .replace("BIGINT", "INTEGER")
            )
        return statement, parameters

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    @contextmanager
    def scoped(session_factory=None):
        with session_scope(factory) as session:
            yield session

    monkeypatch.setattr("agent.actions.session_scope", scoped)
    monkeypatch.setattr("agent.runtime.session_scope", scoped)
    monkeypatch.setattr("worker.intake.session_scope", scoped)
    yield factory
    engine.dispose()


def _add_ticket(factory, ticket_id: int, description: str, status=TicketStatus.NEW) -> None:
    with session_scope(factory) as session:
        if session.get(Customer, 1) is None:
            session.add(Customer(customer_id=1, name="Ada", email="ada-unclassified@example.com"))
        session.add(
            Ticket(
                ticket_id=ticket_id,
                customer_id=1,
                issue_description=description,
                status=status,
                source=TicketSource.MANUAL,
                created_at=NOW,
            )
        )


def _ticket(factory, ticket_id: int) -> Ticket:
    with session_scope(factory) as session:
        ticket = session.get(Ticket, ticket_id)
        session.expunge(ticket)
        return ticket


def _approval_count(factory) -> int:
    with session_scope(factory) as session:
        return int(session.scalar(select(func.count()).select_from(Approval)) or 0)


def test_unmatched_ticket_is_classified_not_escalated(db):
    _add_ticket(db, 30, UNMATCHED)
    result = classify_next_new()
    ticket = _ticket(db, 30)
    assert result is not None
    assert result.status == TicketStatus.CLASSIFIED
    assert ticket.status == TicketStatus.CLASSIFIED
    assert ticket.status != TicketStatus.ESCALATED
    assert ticket.category is None
    assert ticket.issue_type == "unclassified"
    assert ticket.priority == TicketPriority.MEDIUM
    assert _approval_count(db) == 0


def test_ambiguous_ticket_is_classified_not_escalated(db):
    assert build_classifier().classify(AMBIGUOUS) is None
    _add_ticket(db, 31, AMBIGUOUS)
    result = classify_next_new()
    ticket = _ticket(db, 31)
    assert result is not None
    assert ticket.status == TicketStatus.CLASSIFIED
    assert ticket.category is None
    assert ticket.issue_type == "unclassified"
    assert ticket.priority == TicketPriority.MEDIUM
    assert _approval_count(db) == 0


def test_normal_classification_is_unchanged(db):
    _add_ticket(db, 32, CLASSIFIED)
    result = classify_next_new()
    ticket = _ticket(db, 32)
    assert result is not None
    assert ticket.status == TicketStatus.CLASSIFIED
    assert ticket.category.value == "orders"
    assert ticket.issue_type == "cancellation_request"
    assert ticket.priority == TicketPriority.MEDIUM


def test_unclassified_ticket_can_be_scheduled(db):
    _add_ticket(db, 30, UNMATCHED)
    classify_next_new()
    scheduled = schedule_next_classified()
    ticket = _ticket(db, 30)
    assert scheduled is not None
    assert scheduled.status == TicketStatus.SCHEDULED
    assert ticket.status == TicketStatus.SCHEDULED
    assert ticket.category is None
    assert ticket.issue_type == "unclassified"


def _seed_escalation(factory, decision: ApprovalDecision):
    parameters = {"reason": UNMATCHED}
    with session_scope(factory) as session:
        if session.get(Customer, 1) is None:
            session.add(Customer(customer_id=1, name="Ada", email="ada-unclassified@example.com"))
        session.add(
            Ticket(
                ticket_id=30,
                customer_id=1,
                issue_description=UNMATCHED,
                category=None,
                issue_type="unclassified",
                priority=TicketPriority.MEDIUM,
                status=TicketStatus.AWAITING_APPROVAL,
                source=TicketSource.MANUAL,
            )
        )
        session.add(
            Investigation(
                investigation_id=50,
                ticket_id=30,
                workflow_status=InvestigationStatus.AWAITING_APPROVAL,
                investigation_result={"ticket_id": 30, "issue_summary": "Unclassified ticket."},
            )
        )
        session.add(
            Approval(
                approval_id=40,
                ticket_id=30,
                proposed_action="escalate_for_review",
                action_parameters=parameters,
                decision=decision,
                reviewer="Avery",
                decided_at=NOW,
            )
        )
    return {
        "ticket_id": 30,
        "investigation_id": 50,
        "approval_id": 40,
        "proposal": {"action": "escalate_for_review", "parameters": parameters},
        "report": {"ticket_id": 30, "issue_summary": "Unclassified ticket."},
        "policies": [],
    }


def test_approved_escalation_executes_and_verifies_before_escalated(db):
    state = _seed_escalation(db, ApprovalDecision.APPROVED)
    ticket = _ticket(db, 30)
    assert ticket.status != TicketStatus.ESCALATED
    outcome = execute_approved_action(state)
    assert outcome["executed"] is True
    assert outcome["action"] == "escalate_for_review"
    assert outcome["status"] == "escalated"
    ticket = _ticket(db, 30)
    assert ticket.status != TicketStatus.ESCALATED
    assert verify_recorded_outcome(state, outcome) is True
    outcome["verified"] = True
    persist_terminal(30, 50, {**state, "outcome": outcome})
    ticket = _ticket(db, 30)
    assert ticket.status == TicketStatus.ESCALATED
    with session_scope(db) as session:
        logs = session.scalars(select(ActionLog)).all()
        assert len(logs) == 1
        assert logs[0].execution_status.value == "succeeded"


def test_rejected_escalation_does_not_execute(db):
    state = _seed_escalation(db, ApprovalDecision.REJECTED)
    outcome = execute_approved_action(state)
    assert outcome["executed"] is False
    assert outcome["status"] == "approval_rejected"
    assert verify_recorded_outcome(state, outcome) is True
    ticket = _ticket(db, 30)
    assert ticket.status != TicketStatus.ESCALATED
    with session_scope(db) as session:
        logs = session.scalars(select(ActionLog)).all()
        assert logs == []


def test_exact_parameter_mismatch_is_rejected(db):
    _seed_escalation(db, ApprovalDecision.PENDING)
    with pytest.raises(ApprovalServiceError) as caught:
        record_decision(
            40,
            ApprovalDecision.APPROVED,
            "Avery",
            "escalate_for_review",
            {"reason": "a different reason"},
        )
    assert caught.value.status_code == 409
    with session_scope(db) as session:
        approval = session.get(Approval, 40)
        assert approval.decision == ApprovalDecision.PENDING
    ticket = _ticket(db, 30)
    assert ticket.status != TicketStatus.ESCALATED
