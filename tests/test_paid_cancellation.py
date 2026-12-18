"""Paid-order cancellation with refund. Execution tests use SQLite, not Neon."""

from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker

from agent.actions import (
    build_proposal,
    execute_approved_action,
    verify_recorded_outcome,
)
from agent.report import apply_proposal
from app.database import session_scope
from app.models import ActionLog, Approval, Base, Customer, Order, Payment, Refund, Ticket
from app.models.enums import (
    ApprovalDecision,
    OrderStatus,
    PaymentStatus,
    RefundStatus,
    TicketSource,
    TicketStatus,
)

NOW = datetime(2026, 1, 10, tzinfo=timezone.utc)
CANCEL_POLICIES = [
    {
        "source_document": "order-cancellation-policy.md",
        "section_title": "When cancellation is allowed",
        "chunk_id": "order-cancellation-policy#allowed#00",
        "text": (
            "A customer may cancel an order when the order status is pending or confirmed. "
            "If a payment has already succeeded, cancellation includes a refund of the amount paid."
        ),
    }
]
REFUND_POLICIES = [
    {
        "source_document": "duplicate-payment-procedure.md",
        "section_title": "Refund the extra charge",
        "chunk_id": "duplicate#refund#00",
        "text": "Refund only the extra succeeded charge after human approval.",
    }
]


def _ticket(issue_type: str = "cancellation_request") -> dict:
    return {
        "ticket_id": 30,
        "issue_type": issue_type,
        "issue_description": "Please cancel my order.",
    }


def _order(**overrides) -> dict:
    order = {
        "order_id": 10,
        "order_amount": "40.00",
        "order_status": "confirmed",
        "order_date": "2026-01-01T00:00:00+00:00",
        "delivery_date": None,
    }
    order.update(overrides)
    return order


def _evidence(**overrides) -> dict:
    evidence = {
        "ticket": _ticket(),
        "order": _order(),
        "payments": [
            {"payment_id": 20, "order_id": 10, "payment_status": "succeeded", "amount": "40.00"}
        ],
        "refunds": [],
        "conflicts": [],
        "gaps": [],
    }
    evidence.update(overrides)
    return evidence


def test_eligible_paid_order_proposes_cancel_and_refund():
    proposal = build_proposal(
        _evidence(),
        {"recommended_action": "request_more_information"},
    )
    assert proposal["action"] == "cancel_order_and_refund"
    assert proposal["parameters"] == {
        "order_id": 10,
        "payment_id": 20,
        "amount": "40.00",
        "expected_status": "confirmed",
    }


def test_report_keeps_eligible_action_when_the_model_asks_for_information():
    proposal = build_proposal(_evidence(), {"recommended_action": "request_more_information"})
    report, attached = apply_proposal(
        {
            "recommended_action": "request_more_information",
            "explanation": "More information is required before cancellation.",
            "policy_references": [],
            "missing_information": [],
        },
        proposal,
        CANCEL_POLICIES,
        _evidence(),
    )
    assert attached["action"] == "cancel_order_and_refund"
    assert report["recommended_action"] == "cancel_order_and_refund"
    assert report["action_parameters"]["payment_id"] == 20
    assert report["action_parameters"]["amount"] == "40.00"
    assert "cancel_order_and_refund" in report["explanation"]
    assert "order-cancellation-policy#allowed#00" in {
        item["chunk_id"] for item in report["policy_references"]
    }


def test_missing_payment_does_not_propose_a_paid_refund():
    proposal = build_proposal(
        _evidence(payments=[]),
        {"recommended_action": "cancel_order_and_refund"},
    )
    assert proposal["action"] != "cancel_order_and_refund"
    assert "payment_id" not in proposal["parameters"]


def test_duplicate_successful_payments_are_not_cancelled_with_a_refund():
    proposal = build_proposal(
        _evidence(
            payments=[
                {"payment_id": 20, "order_id": 10, "payment_status": "succeeded", "amount": "40.00"},
                {"payment_id": 21, "order_id": 10, "payment_status": "succeeded", "amount": "40.00"},
            ],
            conflicts=[
                {
                    "code": "duplicate_succeeded_payments",
                    "detail": "The order has more than one succeeded payment.",
                }
            ],
        ),
        {"recommended_action": "cancel_order_and_refund"},
    )
    assert proposal["action"] == "request_more_information"
    assert "more than one succeeded payment" in proposal["parameters"]["message"]


def test_payment_amount_mismatch_is_not_executed_as_a_proposal():
    proposal = build_proposal(
        _evidence(
            payments=[
                {"payment_id": 20, "order_id": 10, "payment_status": "succeeded", "amount": "35.00"}
            ]
        ),
        {"recommended_action": "cancel_order_and_refund"},
    )
    assert proposal["action"] == "request_more_information"
    assert "does not match the order amount" in proposal["parameters"]["message"]


def test_shipped_order_is_not_cancelled():
    proposal = build_proposal(
        _evidence(order=_order(order_status="shipped")),
        {"recommended_action": "cancel_order_and_refund"},
    )
    assert proposal["action"] == "request_more_information"
    assert proposal["action"] != "cancel_order"
    assert "not pending or confirmed" in proposal["parameters"]["message"]


def test_existing_refund_blocks_the_paid_cancellation():
    proposal = build_proposal(
        _evidence(
            refunds=[
                {
                    "refund_id": 5,
                    "payment_id": 20,
                    "amount": "40.00",
                    "refund_status": "processed",
                }
            ]
        ),
        {"recommended_action": "cancel_order_and_refund"},
    )
    assert proposal["action"] == "request_more_information"
    assert "refund record already exists" in proposal["parameters"]["message"]


def test_unpaid_cancellation_still_proposes_cancel_order():
    proposal = build_proposal(
        _evidence(
            order=_order(order_status="pending"),
            payments=[
                {"payment_id": 20, "order_id": 10, "payment_status": "failed", "amount": "40.00"}
            ],
        ),
        {"recommended_action": "request_more_information"},
    )
    assert proposal["action"] == "cancel_order"
    assert proposal["parameters"] == {"order_id": 10, "expected_status": "pending"}


def test_duplicate_payment_refund_still_proposes_the_extra_charge():
    proposal = build_proposal(
        _evidence(
            ticket=_ticket("duplicate_payment"),
            payments=[
                {"payment_id": 20, "order_id": 10, "payment_status": "succeeded", "amount": "40.00"},
                {"payment_id": 21, "order_id": 10, "payment_status": "succeeded", "amount": "40.00"},
            ],
        ),
        {"recommended_action": "decline_refund"},
    )
    assert proposal["action"] == "refund_extra_charge"
    assert proposal["parameters"] == {"payment_id": 21, "order_id": 10, "amount": "40.00"}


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
    yield factory
    engine.dispose()


def _seed(
    factory,
    *,
    order_status=OrderStatus.CONFIRMED,
    payments=None,
    refunds=None,
    decision=ApprovalDecision.APPROVED,
    action="cancel_order_and_refund",
    parameters=None,
):
    if payments is None:
        payments = [(20, Decimal("40.00"), PaymentStatus.SUCCEEDED)]
    if parameters is None:
        parameters = {
            "order_id": 10,
            "payment_id": 20,
            "amount": "40.00",
            "expected_status": order_status.value
            if order_status in {OrderStatus.PENDING, OrderStatus.CONFIRMED}
            else "confirmed",
        }
    with session_scope(factory) as session:
        session.add(Customer(customer_id=1, name="Ada", email="ada-cancel@example.com"))
        session.add(
            Order(
                order_id=10,
                customer_id=1,
                order_amount=Decimal("40.00"),
                order_status=order_status,
                order_date=NOW,
            )
        )
        for payment_id, amount, status in payments:
            session.add(
                Payment(
                    payment_id=payment_id,
                    order_id=10,
                    amount=amount,
                    payment_status=status,
                    transaction_date=NOW,
                )
            )
        for refund_id, payment_id, amount, status in refunds or []:
            session.add(
                Refund(
                    refund_id=refund_id,
                    payment_id=payment_id,
                    amount=amount,
                    refund_status=status,
                )
            )
        session.add(
            Ticket(
                ticket_id=30,
                customer_id=1,
                order_id=10,
                issue_description="Please cancel my order.",
                status=TicketStatus.AWAITING_APPROVAL,
                source=TicketSource.MANUAL,
            )
        )
        session.add(
            Approval(
                approval_id=40,
                ticket_id=30,
                proposed_action=action,
                action_parameters=parameters,
                decision=decision,
                reviewer="Avery",
                decided_at=NOW,
            )
        )
    return {
        "ticket_id": 30,
        "approval_id": 40,
        "proposal": {"action": action, "parameters": parameters},
        "policies": CANCEL_POLICIES if action != "refund_extra_charge" else REFUND_POLICIES,
    }


def _counts(factory):
    with session_scope(factory) as session:
        order = session.get(Order, 10)
        payment = session.get(Payment, 20)
        refunds = session.scalar(select(func.count()).select_from(Refund))
        logs = session.scalars(select(ActionLog)).all()
        return {
            "order_status": None if order is None else order.order_status,
            "payment_status": None if payment is None else payment.payment_status,
            "refunds": int(refunds or 0),
            "succeeded_logs": sum(
                1 for log in logs if log.execution_status.value == "succeeded"
            ),
        }


def test_successful_paid_cancellation_refunds_and_verifies(db):
    state = _seed(db)
    outcome = execute_approved_action(state)
    assert outcome["executed"] is True
    assert outcome["action"] == "cancel_order_and_refund"
    assert verify_recorded_outcome(state, outcome) is True
    counts = _counts(db)
    assert counts["order_status"] == OrderStatus.CANCELLED
    assert counts["payment_status"] == PaymentStatus.REFUNDED
    assert counts["refunds"] == 1
    assert counts["succeeded_logs"] == 1


def test_missing_payment_does_not_cancel_or_refund(db):
    state = _seed(db, payments=[])
    outcome = execute_approved_action(state)
    assert outcome["executed"] is False
    counts = _counts(db)
    assert counts["order_status"] == OrderStatus.CONFIRMED
    assert counts["refunds"] == 0
    assert counts["succeeded_logs"] == 0


def test_duplicate_successful_payments_do_not_execute(db):
    state = _seed(
        db,
        payments=[
            (20, Decimal("40.00"), PaymentStatus.SUCCEEDED),
            (21, Decimal("40.00"), PaymentStatus.SUCCEEDED),
        ],
    )
    outcome = execute_approved_action(state)
    assert outcome["executed"] is False
    counts = _counts(db)
    assert counts["order_status"] == OrderStatus.CONFIRMED
    assert counts["refunds"] == 0


def test_payment_amount_mismatch_does_not_execute(db):
    state = _seed(db, payments=[(20, Decimal("35.00"), PaymentStatus.SUCCEEDED)])
    outcome = execute_approved_action(state)
    assert outcome["executed"] is False
    counts = _counts(db)
    assert counts["order_status"] == OrderStatus.CONFIRMED
    assert counts["payment_status"] == PaymentStatus.SUCCEEDED
    assert counts["refunds"] == 0


def test_shipped_order_does_not_execute(db):
    state = _seed(db, order_status=OrderStatus.SHIPPED)
    outcome = execute_approved_action(state)
    assert outcome["executed"] is False
    counts = _counts(db)
    assert counts["order_status"] == OrderStatus.SHIPPED
    assert counts["refunds"] == 0


def test_existing_refund_does_not_execute(db):
    state = _seed(
        db,
        refunds=[(5, 20, Decimal("40.00"), RefundStatus.PROCESSED)],
    )
    outcome = execute_approved_action(state)
    assert outcome["executed"] is False
    counts = _counts(db)
    assert counts["order_status"] == OrderStatus.CONFIRMED
    assert counts["refunds"] == 1


def test_rejected_approval_never_executes(db):
    state = _seed(db, decision=ApprovalDecision.REJECTED)
    outcome = execute_approved_action(state)
    assert outcome["executed"] is False
    assert outcome["status"] == "approval_rejected"
    assert verify_recorded_outcome(state, outcome) is True
    counts = _counts(db)
    assert counts["order_status"] == OrderStatus.CONFIRMED
    assert counts["payment_status"] == PaymentStatus.SUCCEEDED
    assert counts["refunds"] == 0
    assert counts["succeeded_logs"] == 0


def test_repeated_execution_does_not_create_a_second_refund(db):
    state = _seed(db)
    first = execute_approved_action(state)
    second = execute_approved_action(state)
    assert first["executed"] is True
    assert second["executed"] is True
    assert second["refund_id"] == first["refund_id"]
    assert verify_recorded_outcome(state, second) is True
    counts = _counts(db)
    assert counts["refunds"] == 1
    assert counts["succeeded_logs"] == 1
    assert counts["order_status"] == OrderStatus.CANCELLED


def test_unpaid_order_cancellation_still_executes(db):
    state = _seed(
        db,
        order_status=OrderStatus.PENDING,
        payments=[(20, Decimal("40.00"), PaymentStatus.FAILED)],
        action="cancel_order",
        parameters={"order_id": 10, "expected_status": "pending"},
    )
    outcome = execute_approved_action(state)
    assert outcome["executed"] is True
    assert outcome["action"] == "cancel_order"
    assert verify_recorded_outcome(state, outcome) is True
    counts = _counts(db)
    assert counts["order_status"] == OrderStatus.CANCELLED
    assert counts["payment_status"] == PaymentStatus.FAILED
    assert counts["refunds"] == 0


def test_duplicate_payment_refund_still_executes(db):
    state = _seed(
        db,
        payments=[
            (20, Decimal("40.00"), PaymentStatus.SUCCEEDED),
            (21, Decimal("40.00"), PaymentStatus.SUCCEEDED),
        ],
        action="refund_extra_charge",
        parameters={"payment_id": 21, "order_id": 10, "amount": "40.00"},
    )
    outcome = execute_approved_action(state)
    assert outcome["executed"] is True
    assert outcome["action"] == "refund_extra_charge"
    assert verify_recorded_outcome(state, outcome) is True
    with session_scope(db) as session:
        order = session.get(Order, 10)
        original = session.get(Payment, 20)
        extra = session.get(Payment, 21)
        refunds = session.scalars(select(Refund)).all()
        assert order.order_status == OrderStatus.CONFIRMED
        assert original.payment_status == PaymentStatus.SUCCEEDED
        assert extra.payment_status == PaymentStatus.REFUNDED
        assert len(refunds) == 1
        assert refunds[0].payment_id == 21
