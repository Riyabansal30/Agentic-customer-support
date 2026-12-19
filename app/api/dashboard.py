"""Read-only dashboard endpoints and the existing worker pause switch.

These routes assemble counts and stored records for Streamlit. They do not
investigate tickets or execute actions.
"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import ActionLog, Approval, Investigation, Ticket
from app.models.enums import ApprovalDecision, TicketStatus
from app.schemas.api import ActivityEvent, LabelCount, OperationsSummary, TicketRead, WorkerState
from worker.control import is_paused, set_paused

dashboard_router = APIRouter(tags=["dashboard"])

_INCOMING = (TicketStatus.NEW, TicketStatus.CLASSIFIED, TicketStatus.SCHEDULED)
_INVESTIGATING = (TicketStatus.INVESTIGATING, TicketStatus.EXECUTING, TicketStatus.RETRY_SCHEDULED)
_PRIORITY_ORDER = ("critical", "high", "medium", "low", "unset")
_CATEGORY_ORDER = ("payments", "orders", "delivery", "refunds", "unset")


@dashboard_router.get("/operations/summary", response_model=OperationsSummary)
def operations_summary(session: Session = Depends(get_db)) -> OperationsSummary:
    recent = list(
        session.scalars(
            select(Ticket).order_by(Ticket.updated_at.desc(), Ticket.ticket_id.desc()).limit(8)
        )
    )
    return OperationsSummary(
        total_tickets=_count(session),
        incoming_tickets=_count(session, Ticket.status.in_(_INCOMING)),
        investigating_tickets=_count(session, Ticket.status.in_(_INVESTIGATING)),
        pending_approvals=session.scalar(
            select(func.count()).select_from(Approval).where(Approval.decision == ApprovalDecision.PENDING)
        )
        or 0,
        resolved_tickets=_count(session, Ticket.status == TicketStatus.RESOLVED),
        escalated_tickets=_count(session, Ticket.status == TicketStatus.ESCALATED),
        by_priority=_grouped(session, Ticket.priority, _PRIORITY_ORDER),
        by_category=_grouped(session, Ticket.category, _CATEGORY_ORDER),
        recent_tickets=[TicketRead.model_validate(ticket) for ticket in recent],
    )


@dashboard_router.get("/activity", response_model=list[ActivityEvent])
def activity(
    limit: int = Query(default=40, ge=1, le=100),
    session: Session = Depends(get_db),
) -> list[ActivityEvent]:
    events: list[ActivityEvent] = []
    tickets = session.scalars(select(Ticket).order_by(Ticket.updated_at.desc()).limit(limit)).all()
    for ticket in tickets:
        events.append(
            ActivityEvent(
                occurred_at=ticket.created_at,
                ticket_id=ticket.ticket_id,
                kind="ticket_opened",
                summary="Ticket opened",
                detail=_short(ticket.issue_description),
            )
        )
        if ticket.updated_at > ticket.created_at:
            events.append(
                ActivityEvent(
                    occurred_at=ticket.updated_at,
                    ticket_id=ticket.ticket_id,
                    kind="ticket_updated",
                    summary=f"Ticket updated. Current status is {ticket.status.value}",
                    detail=None,
                )
            )
    investigations = session.scalars(
        select(Investigation).order_by(Investigation.started_at.desc()).limit(limit)
    ).all()
    for investigation in investigations:
        events.append(
            ActivityEvent(
                occurred_at=investigation.started_at,
                ticket_id=investigation.ticket_id,
                kind="investigation_started",
                summary="Investigation started",
                detail=None,
            )
        )
        if investigation.completed_at is not None:
            result = investigation.investigation_result if isinstance(investigation.investigation_result, dict) else {}
            events.append(
                ActivityEvent(
                    occurred_at=investigation.completed_at,
                    ticket_id=investigation.ticket_id,
                    kind="investigation_completed",
                    summary=f"Investigation {result.get('investigation_status') or investigation.workflow_status.value}",
                    detail=_outcome_detail(result),
                )
            )
    approvals = session.scalars(select(Approval).order_by(Approval.created_at.desc()).limit(limit)).all()
    for approval in approvals:
        events.append(
            ActivityEvent(
                occurred_at=approval.created_at,
                ticket_id=approval.ticket_id,
                kind="approval_requested",
                summary=f"Approval requested for {approval.proposed_action}",
                detail=None,
            )
        )
        if approval.decided_at is not None:
            reviewer = approval.reviewer or "unknown reviewer"
            events.append(
                ActivityEvent(
                    occurred_at=approval.decided_at,
                    ticket_id=approval.ticket_id,
                    kind="approval_decided",
                    summary=f"Approval {approval.decision.value} by {reviewer}",
                    detail=approval.proposed_action,
                )
            )
    actions = session.scalars(select(ActionLog).order_by(ActionLog.created_at.desc()).limit(limit)).all()
    for action in actions:
        events.append(
            ActivityEvent(
                occurred_at=action.created_at,
                ticket_id=action.ticket_id,
                kind="action_recorded",
                summary=f"Action {action.action_type} {action.execution_status.value}",
                detail=None,
            )
        )
    events.sort(key=lambda item: item.occurred_at, reverse=True)
    return events[:limit]


@dashboard_router.get("/worker", response_model=WorkerState)
def worker_status() -> WorkerState:
    return _worker_state()


@dashboard_router.post("/worker/pause", response_model=WorkerState)
def pause_worker() -> WorkerState:
    set_paused(True)
    return _worker_state()


@dashboard_router.post("/worker/resume", response_model=WorkerState)
def resume_worker() -> WorkerState:
    set_paused(False)
    return _worker_state()


def _worker_state() -> WorkerState:
    paused = is_paused(fresh=True)
    return WorkerState(paused=paused, state="paused" if paused else "running")


def _count(session: Session, *conditions) -> int:
    return session.scalar(select(func.count()).select_from(Ticket).where(*conditions)) or 0


def _grouped(session: Session, column, order: tuple[str, ...]) -> list[LabelCount]:
    rows = session.execute(select(column, func.count()).group_by(column)).all()
    counts = {_label(value): count for value, count in rows}
    return [LabelCount(label=label, count=counts[label]) for label in order if counts.get(label)]


def _label(value: object) -> str:
    if value is None:
        return "unset"
    return value.value if hasattr(value, "value") else str(value)


def _short(text: str) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= 160:
        return cleaned
    return cleaned[:157] + "..."


def _outcome_detail(result: dict) -> str | None:
    parts = []
    execution = result.get("execution") if isinstance(result.get("execution"), dict) else None
    verification = result.get("verification") if isinstance(result.get("verification"), dict) else None
    if execution and execution.get("result"):
        parts.append(f"Execution: {execution['result']}")
    if verification and verification.get("verified") is not None:
        state = "passed" if verification.get("verified") else "failed"
        detail = verification.get("detail") or ""
        parts.append(f"Verification {state}. {detail}".strip())
    final_status = result.get("final_ticket_status")
    if final_status:
        parts.append(f"Final ticket status {final_status}.")
    text = " ".join(part for part in parts if part)
    return text or None
