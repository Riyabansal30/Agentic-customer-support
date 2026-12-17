"""Ticket claims and workflow status updates shared by the worker and the API.

The API records a decision and then claims the ticket. The worker claims the
same rows when a decision was saved but the graph was not resumed. Neither path
executes an action itself.
"""

from datetime import datetime, timezone

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from agent.report import apply_terminal_outcome, attach_approval
from app.config import get_settings
from app.database import session_scope
from app.models import Approval, Investigation, Ticket
from app.models.enums import ApprovalDecision, InvestigationStatus, TicketStatus
from app.services.queue import priority_rank

_ACTIVE = {
    TicketStatus.INVESTIGATING,
    TicketStatus.EXECUTING,
    TicketStatus.AWAITING_APPROVAL,
    TicketStatus.RETRY_SCHEDULED,
}
_TERMINAL = {
    "resolved": TicketStatus.RESOLVED,
    "escalated": TicketStatus.ESCALATED,
    "approval_rejected": TicketStatus.APPROVAL_REJECTED,
    "execution_failed": TicketStatus.EXECUTION_FAILED,
}


def claim_execution(ticket_id: int | None = None) -> tuple[int, int] | None:
    """Mark one decided or stale workflow as executing and return its ids."""
    stale_seconds = get_settings().worker_investigation_stale_seconds
    now = datetime.now(timezone.utc)
    with session_scope() as session:
        ticket = _lock_execution_candidate(session, ticket_id, stale_seconds)
        if ticket is None:
            return None
        investigation = session.scalar(
            select(Investigation)
            .where(Investigation.ticket_id == ticket.ticket_id)
            .order_by(Investigation.investigation_id.desc())
            .limit(1)
        )
        if investigation is None:
            return None
        ticket.status = TicketStatus.EXECUTING
        ticket.updated_at = now
        return ticket.ticket_id, investigation.investigation_id


def mark_paused(ticket_id: int, investigation_id: int, values: dict) -> None:
    report = values.get("report")
    with session_scope() as session:
        ticket = session.get(Ticket, ticket_id)
        investigation = session.get(Investigation, investigation_id)
        if ticket is not None and ticket.status in {
            TicketStatus.INVESTIGATING,
            TicketStatus.EXECUTING,
        }:
            ticket.status = TicketStatus.AWAITING_APPROVAL
            ticket.updated_at = datetime.now(timezone.utc)
        if investigation is not None and investigation.workflow_status == InvestigationStatus.RUNNING:
            investigation.workflow_status = InvestigationStatus.AWAITING_APPROVAL
            if isinstance(report, dict):
                approval = session.scalar(
                    select(Approval)
                    .where(Approval.ticket_id == ticket_id)
                    .order_by(Approval.approval_id.desc())
                    .limit(1)
                )
                investigation.investigation_result = attach_approval(report, _approval_payload(approval))


def persist_terminal(ticket_id: int, investigation_id: int, values: dict) -> None:
    """Set the ticket status only from a verified workflow outcome."""
    outcome = dict(values.get("outcome") or {})
    if outcome.get("status") in {"resolved", "escalated"} and not outcome.get("verified"):
        outcome["status"] = "execution_failed"
        outcome["detail"] = outcome.get("detail") or "The action was not verified."
    if outcome.get("status") == "approval_rejected" and not outcome.get("verified"):
        outcome["status"] = "execution_failed"
    ticket_status = _TERMINAL.get(outcome.get("status"), TicketStatus.EXECUTION_FAILED)
    report = dict(values.get("report") or {})
    workflow = (
        InvestigationStatus.FAILED
        if ticket_status == TicketStatus.EXECUTION_FAILED
        else InvestigationStatus.COMPLETED
    )
    now = datetime.now(timezone.utc)
    with session_scope() as session:
        ticket = session.get(Ticket, ticket_id)
        investigation = session.get(Investigation, investigation_id)
        if ticket is not None and ticket.status in _ACTIVE:
            ticket.status = ticket_status
            ticket.updated_at = now
        if investigation is not None:
            approval = None
            approval_id = values.get("approval_id")
            if approval_id is not None:
                approval = session.get(Approval, int(approval_id))
            if approval is None:
                approval = session.scalar(
                    select(Approval)
                    .where(Approval.ticket_id == ticket_id)
                    .order_by(Approval.approval_id.desc())
                    .limit(1)
                )
            investigation.investigation_result = apply_terminal_outcome(
                report,
                outcome,
                _approval_payload(approval),
                ticket_status.value,
            )
            investigation.workflow_status = workflow
            investigation.completed_at = now


def _approval_payload(approval: Approval | None) -> dict | None:
    if approval is None:
        return None
    return {
        "approval_id": approval.approval_id,
        "status": approval.decision.value,
        "proposed_action": approval.proposed_action,
        "action_parameters": dict(approval.action_parameters or {}),
        "reviewer": approval.reviewer,
        "decided_at": approval.decided_at.isoformat() if approval.decided_at else None,
    }


def _lock_execution_candidate(
    session: Session, ticket_id: int | None, stale_seconds: int
) -> Ticket | None:
    from sqlalchemy import func

    stale_before = func.now() - func.make_interval(0, 0, 0, 0, 0, 0, stale_seconds)
    decided = (
        select(Approval.ticket_id)
        .where(Approval.decision != ApprovalDecision.PENDING)
        .scalar_subquery()
    )
    ready = or_(
        and_(Ticket.status == TicketStatus.AWAITING_APPROVAL, Ticket.ticket_id.in_(decided)),
        and_(Ticket.status == TicketStatus.EXECUTING, Ticket.updated_at < stale_before),
    )
    statement = select(Ticket).where(ready)
    if ticket_id is None:
        statement = (
            statement.order_by(priority_rank().asc(), Ticket.created_at.asc(), Ticket.ticket_id.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
    else:
        statement = statement.where(Ticket.ticket_id == ticket_id).with_for_update()
    return session.scalar(statement)
