"""Approval records and simulated business actions.

Every sensitive action is executed only after the resumed graph reloads the
approval and checks the ticket, action, and parameters. Writes use the
action log idempotency key so a retry does not repeat a completed action.
"""

import json
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import session_scope
from app.models import ActionLog, Approval, Order, Payment, Refund, Ticket
from app.models.enums import (
    ActionExecutionStatus,
    ApprovalDecision,
    OrderStatus,
    PaymentStatus,
    RefundStatus,
)

REFUND = "refund_extra_charge"
CANCEL = "cancel_order"
CANCEL_AND_REFUND = "cancel_order_and_refund"
ESCALATE = "escalate_for_review"
CUSTOMER_ACTIONS = {
    "decline_refund",
    "explain_failed_payment",
    "offer_delay_options",
    "request_more_information",
    "no_action",
}


class ApprovalServiceError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def canonical(parameters: dict) -> str:
    return json.dumps(parameters, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def money(value: object) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


def idempotency_key(approval_id: int) -> str:
    return f"approval-{approval_id}"


def build_proposal(evidence: dict, report: dict | None) -> dict:
    """Choose the action and its exact parameters from the stored records."""
    ticket = evidence.get("ticket") or {}
    issue = ticket.get("issue_type") or ""
    description = (ticket.get("issue_description") or "").casefold()
    recommended = (report or {}).get("recommended_action") or "request_more_information"
    fraud = any(
        word in description
        for word in ("fraud", "unauthorized", "unauthorised", "lawyer", "chargeback", "legal")
    )
    if fraud:
        return {"action": ESCALATE, "parameters": _reason(ticket)}
    if issue == "unclassified" or ("category" in ticket and not ticket.get("category")):
        return {"action": ESCALATE, "parameters": _reason(ticket)}

    refund = _refund_parameters(evidence)
    cancel = _cancel_parameters(evidence)
    paid_cancel = _paid_cancel_parameters(evidence)
    if issue == "duplicate_payment" and refund is not None:
        return {"action": REFUND, "parameters": refund}
    if issue == "cancellation_request" and cancel is not None:
        return {"action": CANCEL, "parameters": cancel}
    if issue == "cancellation_request" and paid_cancel is not None:
        return {"action": CANCEL_AND_REFUND, "parameters": paid_cancel}
    if issue == "cancellation_request":
        return _ask(ticket, _cancellation_block_reason(evidence))
    if issue == "failed_payment":
        return {"action": "explain_failed_payment", "parameters": _message(ticket, "explain_failed_payment")}
    if issue == "refund_eligibility":
        return _return_refund_proposal(evidence)
    if issue == "refund_status":
        return _refund_status_proposal(evidence)
    if recommended == REFUND and refund is not None:
        return {"action": REFUND, "parameters": refund}
    if recommended == ESCALATE:
        return {"action": ESCALATE, "parameters": _reason(ticket)}
    if recommended not in CUSTOMER_ACTIONS:
        recommended = "request_more_information"
    return {"action": recommended, "parameters": _message(ticket, recommended)}


def ensure_approval(session: Session, ticket_id: int, action: str, parameters: dict) -> Approval:
    """Return the one approval for this ticket, action, and parameter set.

    The ticket row is locked so a resumed node cannot insert a second pending
    approval for the same proposal.
    """
    session.scalar(select(Ticket).where(Ticket.ticket_id == ticket_id).with_for_update())
    wanted = canonical(parameters)
    rows = session.scalars(
        select(Approval)
        .where(Approval.ticket_id == ticket_id, Approval.proposed_action == action)
        .order_by(Approval.approval_id.asc())
    ).all()
    for row in rows:
        if canonical(row.action_parameters or {}) == wanted:
            return row
    pending = [row for row in rows if row.decision == ApprovalDecision.PENDING]
    if pending:
        raise ApprovalServiceError(
            409,
            "A different pending approval already exists for this action.",
        )
    approval = Approval(
        ticket_id=ticket_id,
        proposed_action=action,
        action_parameters=parameters,
        decision=ApprovalDecision.PENDING,
    )
    session.add(approval)
    session.flush()
    return approval


def record_decision(
    approval_id: int,
    decision: ApprovalDecision,
    reviewer: str,
    proposed_action: str,
    action_parameters: dict,
) -> dict:
    """Record one decision. A second or mismatched decision does not change the row."""
    cleaned_reviewer = reviewer.strip()
    if not cleaned_reviewer or len(cleaned_reviewer) > 200:
        raise ApprovalServiceError(422, "Reviewer is required.")
    with session_scope() as session:
        approval = session.scalar(
            select(Approval).where(Approval.approval_id == approval_id).with_for_update()
        )
        if approval is None:
            raise ApprovalServiceError(404, "Approval was not found.")
        if approval.decision != ApprovalDecision.PENDING:
            raise ApprovalServiceError(409, "This approval has already been decided.")
        if approval.proposed_action != proposed_action or canonical(
            approval.action_parameters or {}
        ) != canonical(action_parameters):
            raise ApprovalServiceError(
                409,
                "The decision does not match the proposed action and parameters.",
            )
        approval.decision = decision
        approval.reviewer = cleaned_reviewer
        approval.decided_at = datetime.now(timezone.utc)
        return {
            "approval_id": approval.approval_id,
            "ticket_id": approval.ticket_id,
            "decision": decision.value,
        }


def execute_approved_action(state: dict) -> dict:
    """Reload the approval and apply it, or refuse when the records no longer match."""
    try:
        with session_scope() as session:
            return _execute(session, state)
    except IntegrityError:
        return _existing_success(state) or _failed(
            "A concurrent execution already recorded this action.",
            retryable=False,
        )
    except RuntimeError as exc:
        return _failed(str(exc)[:300], retryable=False)


def verify_recorded_outcome(state: dict, outcome: dict) -> bool:
    """Read the committed rows and confirm they match the execution outcome."""
    status = outcome.get("status")
    approval_id = state.get("approval_id")
    if not isinstance(approval_id, int):
        return False
    with session_scope() as session:
        log = session.scalar(
            select(ActionLog).where(ActionLog.idempotency_key == idempotency_key(approval_id))
        )
        if status == "approval_rejected":
            return log is None or log.execution_status != ActionExecutionStatus.SUCCEEDED
        if log is None or log.execution_status != ActionExecutionStatus.SUCCEEDED:
            return False
        if log.ticket_id != state["ticket_id"] or log.action_type != outcome.get("action"):
            return False
        action = outcome.get("action")
        if action == REFUND:
            return _refund_visible(session, outcome)
        if action == CANCEL:
            order = session.get(Order, int(outcome["order_id"]))
            return order is not None and order.order_status == OrderStatus.CANCELLED
        if action == CANCEL_AND_REFUND:
            return _cancel_refund_visible(session, outcome)
        if action == ESCALATE:
            return True
        return bool(outcome.get("message"))


def _execute(session: Session, state: dict) -> dict:
    proposal = state.get("proposal") or {}
    action = proposal.get("action")
    parameters = proposal.get("parameters") or {}
    ticket_id = int(state["ticket_id"])
    approval_id = int(state["approval_id"])
    approval = session.scalar(
        select(Approval).where(Approval.approval_id == approval_id).with_for_update()
    )
    ticket = session.scalar(select(Ticket).where(Ticket.ticket_id == ticket_id).with_for_update())
    if approval is None or ticket is None:
        return _failed("The approval or ticket was not found.", retryable=False)
    if approval.ticket_id != ticket_id or approval.proposed_action != action:
        return _failed("The approval is not bound to this ticket and action.", retryable=False)
    if canonical(approval.action_parameters or {}) != canonical(parameters):
        return _failed("The approval parameters do not match the proposed action.", retryable=False)
    if approval.decision == ApprovalDecision.REJECTED:
        return {
            "status": "approval_rejected",
            "verified": False,
            "executed": False,
            "retryable": False,
            "action": action,
            "detail": "The reviewer rejected the proposed action.",
        }
    if approval.decision != ApprovalDecision.APPROVED:
        return _failed("The approval is not approved.", retryable=False)

    existing = session.scalar(
        select(ActionLog).where(ActionLog.idempotency_key == idempotency_key(approval_id))
    )
    if existing is not None and existing.execution_status == ActionExecutionStatus.SUCCEEDED:
        return _success_from_log(session, existing, parameters)

    if action == REFUND:
        return _refund(session, ticket_id, approval_id, parameters, state.get("policies") or [])
    if action == CANCEL:
        return _cancel(session, ticket_id, approval_id, parameters, state.get("policies") or [])
    if action == CANCEL_AND_REFUND:
        return _cancel_and_refund(session, ticket_id, approval_id, parameters, state.get("policies") or [])
    if action == ESCALATE:
        return _record_only(
            session,
            ticket_id,
            approval_id,
            ESCALATE,
            status="escalated",
            detail=str(parameters.get("reason") or ""),
        )
    if action in CUSTOMER_ACTIONS:
        message = parameters.get("message")
        if not isinstance(message, str) or not message.strip():
            return _failed("The customer response has no message.", retryable=False)
        outcome = _record_only(
            session,
            ticket_id,
            approval_id,
            action,
            status="resolved",
            detail="The customer response was recorded.",
        )
        outcome["message"] = message
        return outcome
    return _failed("The proposed action is not supported.", retryable=False)


def _refund(session: Session, ticket_id: int, approval_id: int, parameters: dict, policies: list) -> dict:
    if not _policy_mentions(policies, "refund"):
        return _failed("No retrieved policy excerpt permits this refund.", retryable=False)
    payment_id = int(parameters["payment_id"])
    order_id = int(parameters["order_id"])
    amount = money(parameters["amount"])
    if amount <= 0:
        return _failed("The refund amount must be greater than zero.", retryable=False)

    order = session.scalar(select(Order).where(Order.order_id == order_id).with_for_update())
    payments = session.scalars(
        select(Payment).where(Payment.order_id == order_id).with_for_update()
    ).all()
    payment = next((row for row in payments if row.payment_id == payment_id), None)
    if order is None or payment is None:
        return _failed("The approved payment or order was not found.", retryable=False)
    refund_rows = session.scalars(
        select(Refund).where(Refund.payment_id.in_([row.payment_id for row in payments]))
    ).all()
    eligible = eligible_duplicate_refund(order.order_amount, payments, refund_rows)
    if (
        eligible is None
        or int(eligible["payment_id"]) != payment_id
        or money(eligible["amount"]) != amount
    ):
        return _failed(
            "The payment is no longer eligible for the approved refund amount.",
            retryable=False,
        )

    log = _pending_log(session, ticket_id, approval_id, REFUND)
    refund = Refund(payment_id=payment_id, amount=amount, refund_status=RefundStatus.PROCESSED)
    session.add(refund)
    session.flush()
    refunded = _refunded_total(refund_rows + [refund], payment_id)
    if refunded > payment.amount:
        raise RuntimeError("The refund would exceed the payment amount.")
    payment.payment_status = (
        PaymentStatus.REFUNDED if refunded == payment.amount else PaymentStatus.PARTIALLY_REFUNDED
    )
    session.flush()
    log.execution_status = ActionExecutionStatus.SUCCEEDED
    return {
        "status": "resolved",
        "verified": False,
        "executed": True,
        "retryable": False,
        "action": REFUND,
        "detail": f"Refund {refund.refund_id} recorded.",
        "refund_id": refund.refund_id,
        "payment_id": payment_id,
        "amount": format(amount, "f"),
    }


def _cancel(session: Session, ticket_id: int, approval_id: int, parameters: dict, policies: list) -> dict:
    if not _policy_mentions(policies, "cancel"):
        return _failed("No retrieved policy excerpt permits this cancellation.", retryable=False)
    order_id = int(parameters["order_id"])
    expected = str(parameters["expected_status"])
    order = session.scalar(select(Order).where(Order.order_id == order_id).with_for_update())
    if order is None:
        return _failed("The approved order was not found.", retryable=False)
    if order.order_status.value != expected or order.order_status not in {
        OrderStatus.PENDING,
        OrderStatus.CONFIRMED,
    }:
        return _failed("The order is no longer eligible for cancellation.", retryable=False)
    payments = session.scalars(select(Payment).where(Payment.order_id == order_id)).all()
    if any(row.payment_status == PaymentStatus.SUCCEEDED for row in payments):
        return _failed(
            "A paid order was not cancelled because this approval does not include its refund.",
            retryable=False,
        )
    log = _pending_log(session, ticket_id, approval_id, CANCEL)
    order.order_status = OrderStatus.CANCELLED
    session.flush()
    log.execution_status = ActionExecutionStatus.SUCCEEDED
    return {
        "status": "resolved",
        "verified": False,
        "executed": True,
        "retryable": False,
        "action": CANCEL,
        "detail": f"Order {order_id} cancelled.",
        "order_id": order_id,
    }


def _cancel_and_refund(
    session: Session, ticket_id: int, approval_id: int, parameters: dict, policies: list
) -> dict:
    if not _policy_mentions(policies, "cancel") or not _policy_mentions(policies, "refund"):
        return _failed(
            "No retrieved policy excerpt permits this cancellation and refund.",
            retryable=False,
        )
    order_id = int(parameters["order_id"])
    payment_id = int(parameters["payment_id"])
    amount = money(parameters["amount"])
    expected = str(parameters["expected_status"])
    if amount <= 0:
        return _failed("The refund amount must be greater than zero.", retryable=False)

    order = session.scalar(select(Order).where(Order.order_id == order_id).with_for_update())
    payments = session.scalars(
        select(Payment).where(Payment.order_id == order_id).with_for_update()
    ).all()
    if order is None:
        return _failed("The approved order was not found.", retryable=False)
    if order.order_status.value != expected or order.order_status not in {
        OrderStatus.PENDING,
        OrderStatus.CONFIRMED,
    }:
        return _failed("The order is no longer eligible for cancellation.", retryable=False)
    succeeded = [row for row in payments if row.payment_status == PaymentStatus.SUCCEEDED]
    payment = next((row for row in succeeded if row.payment_id == payment_id), None)
    if len(succeeded) != 1 or payment is None:
        return _failed("The order does not have exactly one succeeded payment.", retryable=False)
    if money(payment.amount) != amount or money(order.order_amount) != amount:
        return _failed("The payment amount does not match the approved order refund.", retryable=False)
    refund_rows = session.scalars(
        select(Refund).where(Refund.payment_id == payment_id).with_for_update()
    ).all()
    if any(row.refund_status != RefundStatus.FAILED for row in refund_rows):
        return _failed("A refund already exists for this payment.", retryable=False)

    log = _pending_log(session, ticket_id, approval_id, CANCEL_AND_REFUND)
    refund = Refund(payment_id=payment_id, amount=amount, refund_status=RefundStatus.PROCESSED)
    session.add(refund)
    session.flush()
    refunded = _refunded_total(refund_rows + [refund], payment_id)
    if refunded != amount:
        raise RuntimeError("The cancellation refund does not match the payment.")
    payment.payment_status = PaymentStatus.REFUNDED
    order.order_status = OrderStatus.CANCELLED
    session.flush()
    log.execution_status = ActionExecutionStatus.SUCCEEDED
    return {
        "status": "resolved",
        "verified": False,
        "executed": True,
        "retryable": False,
        "action": CANCEL_AND_REFUND,
        "detail": f"Order {order_id} cancelled and refund {refund.refund_id} recorded.",
        "refund_id": refund.refund_id,
        "payment_id": payment_id,
        "order_id": order_id,
        "amount": format(amount, "f"),
    }


def _record_only(
    session: Session,
    ticket_id: int,
    approval_id: int,
    action: str,
    *,
    status: str,
    detail: str,
) -> dict:
    log = _pending_log(session, ticket_id, approval_id, action)
    log.execution_status = ActionExecutionStatus.SUCCEEDED
    session.flush()
    return {
        "status": status,
        "verified": False,
        "executed": True,
        "retryable": False,
        "action": action,
        "detail": detail,
    }


def _pending_log(session: Session, ticket_id: int, approval_id: int, action: str) -> ActionLog:
    log = ActionLog(
        ticket_id=ticket_id,
        action_type=action,
        execution_status=ActionExecutionStatus.PENDING,
        idempotency_key=idempotency_key(approval_id),
    )
    session.add(log)
    session.flush()
    return log


def _success_from_log(session: Session, log: ActionLog, parameters: dict) -> dict:
    action = log.action_type
    outcome = {
        "status": "escalated" if action == ESCALATE else "resolved",
        "verified": False,
        "executed": True,
        "retryable": False,
        "action": action,
        "detail": "This action was already recorded.",
    }
    if action == REFUND:
        refund = session.scalar(
            select(Refund)
            .where(
                Refund.payment_id == int(parameters["payment_id"]),
                Refund.amount == money(parameters["amount"]),
                Refund.refund_status == RefundStatus.PROCESSED,
            )
            .order_by(Refund.refund_id.desc())
        )
        if refund is None:
            return _failed("The earlier refund record could not be verified.", retryable=False)
        outcome["refund_id"] = refund.refund_id
        outcome["payment_id"] = refund.payment_id
        outcome["amount"] = format(refund.amount, "f")
    elif action == CANCEL_AND_REFUND:
        refund = session.scalar(
            select(Refund)
            .where(
                Refund.payment_id == int(parameters["payment_id"]),
                Refund.amount == money(parameters["amount"]),
                Refund.refund_status == RefundStatus.PROCESSED,
            )
            .order_by(Refund.refund_id.desc())
        )
        if refund is None:
            return _failed("The earlier cancellation refund could not be verified.", retryable=False)
        outcome["refund_id"] = refund.refund_id
        outcome["payment_id"] = refund.payment_id
        outcome["order_id"] = int(parameters["order_id"])
        outcome["amount"] = format(refund.amount, "f")
    elif action == CANCEL:
        outcome["order_id"] = int(parameters["order_id"])
    elif action in CUSTOMER_ACTIONS:
        outcome["message"] = parameters.get("message")
    elif action == ESCALATE:
        outcome["detail"] = str(parameters.get("reason") or outcome["detail"])
    return outcome


def _existing_success(state: dict) -> dict | None:
    approval_id = state.get("approval_id")
    parameters = (state.get("proposal") or {}).get("parameters") or {}
    if not isinstance(approval_id, int):
        return None
    with session_scope() as session:
        log = session.scalar(
            select(ActionLog).where(ActionLog.idempotency_key == idempotency_key(approval_id))
        )
        if log is None or log.execution_status != ActionExecutionStatus.SUCCEEDED:
            return None
        return _success_from_log(session, log, parameters)


def _refund_visible(session: Session, outcome: dict) -> bool:
    refund = session.get(Refund, int(outcome.get("refund_id") or 0))
    if refund is None or refund.refund_status != RefundStatus.PROCESSED:
        return False
    if format(refund.amount, "f") != outcome.get("amount"):
        return False
    payment = session.get(Payment, refund.payment_id)
    if payment is None or payment.payment_status not in {
        PaymentStatus.REFUNDED,
        PaymentStatus.PARTIALLY_REFUNDED,
    }:
        return False
    return _refunded_total(
        session.scalars(select(Refund).where(Refund.payment_id == payment.payment_id)).all(),
        payment.payment_id,
    ) <= payment.amount


def _cancel_refund_visible(session: Session, outcome: dict) -> bool:
    order = session.get(Order, int(outcome.get("order_id") or 0))
    payment = session.get(Payment, int(outcome.get("payment_id") or 0))
    refund = session.get(Refund, int(outcome.get("refund_id") or 0))
    if order is None or payment is None or refund is None:
        return False
    if order.order_status != OrderStatus.CANCELLED or payment.payment_status != PaymentStatus.REFUNDED:
        return False
    if refund.payment_id != payment.payment_id or refund.refund_status != RefundStatus.PROCESSED:
        return False
    if format(refund.amount, "f") != outcome.get("amount"):
        return False
    if money(refund.amount) != money(payment.amount) or money(payment.amount) != money(order.order_amount):
        return False
    active = [
        row
        for row in session.scalars(select(Refund).where(Refund.payment_id == payment.payment_id)).all()
        if row.refund_status != RefundStatus.FAILED
    ]
    return len(active) == 1


def eligible_duplicate_refund(order_amount: Decimal, payments: list, refunds: list) -> dict | None:
    """Refund only the extra succeeded charge, and never more than its remaining balance."""
    succeeded = [row for row in payments if _status(row) == "succeeded"]
    if len(succeeded) < 2:
        return None
    extra = money(sum((_amount(row) for row in succeeded), Decimal("0")) - Decimal(order_amount))
    if extra <= 0:
        return None
    for payment in sorted(succeeded, key=_identity, reverse=True):
        remaining = _amount(payment) - _refunded_total(refunds, _identity(payment))
        if remaining >= extra:
            return {
                "payment_id": _identity(payment),
                "order_id": _order_id(payment),
                "amount": format(extra, "f"),
            }
    return None


def _refund_parameters(evidence: dict) -> dict | None:
    order = evidence.get("order") or {}
    if not order or order.get("withheld") or order.get("order_amount") is None:
        return None
    blocking = {"refund_exceeds_payment", "refund_on_failed_payment", "order_customer_mismatch"}
    if any(item.get("code") in blocking for item in evidence.get("conflicts") or []):
        return None
    return eligible_duplicate_refund(
        Decimal(order["order_amount"]),
        evidence.get("payments") or [],
        evidence.get("refunds") or [],
    )


def _cancel_parameters(evidence: dict) -> dict | None:
    order = evidence.get("order") or {}
    if not order or order.get("withheld"):
        return None
    if order.get("order_status") not in {"pending", "confirmed"}:
        return None
    if any(
        row.get("payment_status") == "succeeded" for row in evidence.get("payments") or []
    ):
        return None
    return {"order_id": order["order_id"], "expected_status": order["order_status"]}


def _paid_cancel_parameters(evidence: dict) -> dict | None:
    """Full refund of one succeeded payment on an order that has not shipped."""
    order = evidence.get("order") or {}
    if not order or order.get("withheld") or order.get("order_id") is None or order.get("order_amount") is None:
        return None
    if order.get("order_status") not in {"pending", "confirmed"}:
        return None
    blocking = {
        "order_customer_mismatch",
        "duplicate_succeeded_payments",
        "refund_exceeds_payment",
        "refund_on_failed_payment",
    }
    if any(item.get("code") in blocking for item in evidence.get("conflicts") or []):
        return None
    succeeded = [
        row for row in evidence.get("payments") or [] if row.get("payment_status") == "succeeded"
    ]
    if len(succeeded) != 1:
        return None
    payment = succeeded[0]
    if payment.get("payment_id") is None or money(payment.get("amount")) != money(order["order_amount"]):
        return None
    for refund in evidence.get("refunds") or []:
        if refund.get("payment_id") == payment["payment_id"] and refund.get("refund_status") != "failed":
            return None
    return {
        "order_id": order["order_id"],
        "payment_id": payment["payment_id"],
        "amount": format(money(order["order_amount"]), "f"),
        "expected_status": order["order_status"],
    }


def _cancellation_block_reason(evidence: dict) -> str:
    order = evidence.get("order") or {}
    if not order or order.get("withheld") or order.get("order_id") is None:
        return "The order is not available, so the cancellation cannot be checked."
    if order.get("order_status") not in {"pending", "confirmed"}:
        return "The order is not pending or confirmed, so it cannot be cancelled."
    payments = evidence.get("payments") or []
    if not payments:
        return "The order has no payment records, so the cancellation cannot be checked."
    succeeded = [row for row in payments if row.get("payment_status") == "succeeded"]
    if len(succeeded) > 1:
        return "The order has more than one succeeded payment, so the cancellation refund is not determined."
    if len(succeeded) != 1:
        return "The cancellation cannot be determined from the stored records."
    if (
        order.get("order_amount") is None
        or money(succeeded[0].get("amount")) != money(order["order_amount"])
    ):
        return "The succeeded payment amount does not match the order amount."
    if any(
        refund.get("payment_id") == succeeded[0].get("payment_id") and refund.get("refund_status") != "failed"
        for refund in evidence.get("refunds") or []
    ):
        return "A refund record already exists for the succeeded payment."
    if evidence.get("conflicts"):
        return "The payment records conflict, so the cancellation refund is not determined."
    return "The cancellation cannot be determined from the stored records."


_RETURN_WINDOW_DAYS = 30
_NON_REFUNDABLE_PHRASES = (
    "gift card",
    "store credit",
    "final sale",
    "perishable",
    "groceries",
    "grocery",
    "flowers",
)


def _return_refund_proposal(evidence: dict) -> dict:
    """Judge a return refund from stored dates. This never calls the duplicate-charge refund."""
    ticket = evidence.get("ticket") or {}
    order = evidence.get("order") or {}
    if not order or order.get("withheld") or order.get("order_id") is None:
        return _ask(ticket, "No linked order is available, so return eligibility cannot be decided.")
    delivered = _as_utc(order.get("delivery_date"))
    if delivered is None:
        return _ask(
            ticket,
            "The order has no recorded delivery date, so the 30-day return window cannot be calculated.",
        )
    requested = _as_utc(ticket.get("created_at"))
    if requested is None:
        return _ask(ticket, "The ticket has no request timestamp, so the return window cannot be calculated.")
    elapsed = (requested.date() - delivered.date()).days
    if elapsed < 0:
        return _ask(
            ticket,
            "The request timestamp is before the recorded delivery date, so eligibility is not established.",
        )
    description = (ticket.get("issue_description") or "").casefold()
    if any(phrase in description for phrase in _NON_REFUNDABLE_PHRASES):
        return _decline(ticket, "The request names a non-refundable item in the Harbor & Co. refund policy.")
    if elapsed > _RETURN_WINDOW_DAYS:
        return _decline(
            ticket,
            f"The request is {elapsed} days after the recorded delivery date, outside the 30-day return window.",
        )
    payments = evidence.get("payments") or []
    if not payments:
        return _ask(ticket, "The order has no payment records, so a return refund cannot be checked.")
    if not any(row.get("payment_status") == "succeeded" for row in payments):
        return _decline(ticket, "The order has no succeeded payment, so there is no captured amount to refund.")
    blocking = {"order_customer_mismatch", "refund_exceeds_payment", "refund_on_failed_payment"}
    if any(item.get("code") in blocking for item in evidence.get("conflicts") or []):
        return _ask(ticket, "The payment records conflict, so refund eligibility is not established.")
    return _ask(
        ticket,
        "The request is inside the 30-day window after the recorded delivery date. "
        "Item condition is not stored, so this does not approve or execute a return refund.",
    )


def _refund_status_proposal(evidence: dict) -> dict:
    """Answer from stored refund rows. A missing row is not treated as a denied refund."""
    ticket = evidence.get("ticket") or {}
    order = evidence.get("order") or {}
    if not order or order.get("withheld"):
        return _ask(ticket, "The order is not available, so the refund status cannot be read from records.")
    described = []
    for row in evidence.get("refunds") or []:
        refund_id = row.get("refund_id")
        status = row.get("refund_status")
        if refund_id is None or not status:
            continue
        described.append(f"refund {refund_id} is {status}")
    if not described:
        return _ask(
            ticket,
            "No complete refund record is linked to this order, so the status cannot be answered from stored refunds.",
        )
    return {
        "action": "no_action",
        "parameters": _notice(
            ticket,
            "Stored refund records: " + "; ".join(described) + ". No new refund is proposed.",
        ),
    }


def _ask(ticket: dict, detail: str) -> dict:
    return {"action": "request_more_information", "parameters": _notice(ticket, detail)}


def _decline(ticket: dict, detail: str) -> dict:
    return {"action": "decline_refund", "parameters": _notice(ticket, detail)}


def _notice(ticket: dict, detail: str) -> dict:
    ticket_id = ticket.get("ticket_id")
    return {
        "message": (
            f"Ticket {ticket_id}: {detail} "
            "This response is recorded internally and is not sent externally. "
            "It does not mean a refund has been processed."
        )
    }


def _as_utc(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _message(ticket: dict, action: str) -> dict:
    ticket_id = ticket.get("ticket_id")
    label = action.replace("_", " ")
    return {
        "message": (
            f"Ticket {ticket_id}: {label} is waiting for specialist approval. "
            "This response is recorded internally and is not sent externally."
        )
    }


def _reason(ticket: dict) -> dict:
    text = (ticket.get("issue_description") or "The ticket needs specialist review.")[:500]
    return {"reason": text}


def _failed(detail: str, *, retryable: bool) -> dict:
    return {
        "status": "execution_failed",
        "verified": False,
        "executed": False,
        "retryable": retryable,
        "detail": detail,
        "action": None,
    }


def _policy_mentions(policies: list, word: str) -> bool:
    for item in policies:
        text = f"{item.get('section_title', '')} {item.get('text', '')}".casefold()
        if word in text:
            return True
    return False


def _status(row: object) -> str:
    value = row.payment_status if hasattr(row, "payment_status") else row["payment_status"]
    return value.value if hasattr(value, "value") else str(value)


def _amount(row: object) -> Decimal:
    value = row.amount if hasattr(row, "amount") else row["amount"]
    return money(value)


def _order_id(row: object) -> int:
    if hasattr(row, "order_id"):
        return int(row.order_id)
    return int(row["order_id"])


def _identity(row: object) -> int:
    return int(row.payment_id if hasattr(row, "payment_id") else row["payment_id"])


def _refunded_total(refunds: list, payment_id: int) -> Decimal:
    total = Decimal("0.00")
    for row in refunds:
        row_payment = int(row.payment_id if hasattr(row, "payment_id") else row["payment_id"])
        if row_payment != payment_id:
            continue
        status = row.refund_status if hasattr(row, "refund_status") else row["refund_status"]
        status_value = status.value if hasattr(status, "value") else str(status)
        if status_value == "failed":
            continue
        total += _amount(row)
    return total
