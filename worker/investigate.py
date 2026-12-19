"""Claim one scheduled ticket and run or resume its workflow.

Row locks use FOR UPDATE SKIP LOCKED. The graph runs after the claim
transaction commits, so a database connection is not held during the Gemini
call. A ticket left in `investigating` is claimed again only after it is stale,
which covers a worker crash without letting a second worker join a live run.
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from agent.runtime import claim_execution
from app.config import get_settings
from app.database import redact_secrets, session_scope
from app.models import Investigation, Ticket
from app.models.enums import InvestigationStatus, TicketStatus
from app.services.queue import priority_rank

logger = logging.getLogger(__name__)
_missing_key_announced = False


def _log_failure(stage: str, ticket_id: int, exc: Exception) -> None:
    """Log a useful failure without connection strings or API keys."""
    logger.error(
        "ticket %s %s failed (%s): %s",
        ticket_id,
        stage,
        type(exc).__name__,
        redact_secrets(str(exc))[:400],
    )


def investigate_next() -> bool:
    """Investigate one ticket. Returns false when the queue has nothing ready."""
    global _missing_key_announced
    if not get_settings().gemini_api_key.strip():
        if not _missing_key_announced:
            logger.error("GEMINI_API_KEY is not configured. Scheduled tickets were left unchanged.")
            _missing_key_announced = True
        return False
    claimed = _claim_ticket()
    if claimed is None:
        return False
    ticket_id, investigation_id = claimed
    from agent.graph import InvestigationFailure, advance_workflow

    try:
        outcome = advance_workflow(ticket_id, investigation_id, resume=False)
    except InvestigationFailure as exc:
        _record_failure(ticket_id, investigation_id, str(exc), retryable=exc.retryable)
        _log_failure("investigation", ticket_id, exc)
        return True
    except Exception as exc:
        _record_failure(
            ticket_id,
            investigation_id,
            redact_secrets(str(exc))[:400],
            retryable=True,
        )
        _log_failure("investigation", ticket_id, exc)
        return True
    logger.info("ticket %s workflow %s", ticket_id, outcome)
    return True


def resume_decided_workflows() -> bool:
    """Resume one approved or rejected workflow, including one left executing."""
    claimed = claim_execution(None)
    if claimed is None:
        return False
    ticket_id, investigation_id = claimed
    from agent.graph import InvestigationFailure, advance_workflow

    try:
        outcome = advance_workflow(ticket_id, investigation_id, resume=True)
    except InvestigationFailure as exc:
        _record_failure(ticket_id, investigation_id, str(exc), retryable=exc.retryable)
        _log_failure("resume", ticket_id, exc)
        return True
    except Exception as exc:
        _record_failure(
            ticket_id,
            investigation_id,
            redact_secrets(str(exc))[:400],
            retryable=True,
        )
        _log_failure("resume", ticket_id, exc)
        return True
    logger.info("ticket %s resume %s", ticket_id, outcome)
    return True


def _claim_ticket() -> tuple[int, int] | None:
    stale_seconds = get_settings().worker_investigation_stale_seconds
    stale_before = func.now() - func.make_interval(0, 0, 0, 0, 0, 0, stale_seconds)
    with session_scope() as session:
        ticket = session.scalar(
            select(Ticket)
            .where(
                Ticket.priority.is_not(None),
                or_(
                    Ticket.status.in_((TicketStatus.SCHEDULED, TicketStatus.RETRY_SCHEDULED)),
                    and_(Ticket.status == TicketStatus.INVESTIGATING, Ticket.updated_at < stale_before),
                ),
            )
            .order_by(priority_rank().asc(), Ticket.created_at.asc(), Ticket.ticket_id.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if ticket is None:
            return None
        if ticket.status == TicketStatus.RETRY_SCHEDULED:
            latest = _latest_investigation(session, ticket.ticket_id)
            if latest is not None and latest.workflow_status != InvestigationStatus.FAILED:
                ticket.status = TicketStatus.INVESTIGATING
                ticket.updated_at = datetime.now(timezone.utc)
                logger.info("ticket %s resumed after retry", ticket.ticket_id)
                return ticket.ticket_id, latest.investigation_id
        investigation = _open_investigation(session, ticket.ticket_id)
        if ticket.status != TicketStatus.INVESTIGATING or investigation is None:
            ticket.status = TicketStatus.INVESTIGATING
            investigation = Investigation(
                ticket_id=ticket.ticket_id,
                workflow_status=InvestigationStatus.RUNNING,
            )
            session.add(investigation)
            session.flush()
        ticket.updated_at = datetime.now(timezone.utc)
        logger.info("ticket %s claimed for investigation priority=%s", ticket.ticket_id, ticket.priority.value)
        return ticket.ticket_id, investigation.investigation_id


def _latest_investigation(session: Session, ticket_id: int) -> Investigation | None:
    return session.scalar(
        select(Investigation)
        .where(Investigation.ticket_id == ticket_id)
        .order_by(Investigation.investigation_id.desc())
        .limit(1)
    )


def _open_investigation(session: Session, ticket_id: int) -> Investigation | None:
    return session.scalar(
        select(Investigation)
        .where(
            Investigation.ticket_id == ticket_id,
            Investigation.workflow_status == InvestigationStatus.RUNNING,
            Investigation.investigation_result.is_(None),
        )
        .order_by(Investigation.investigation_id.desc())
        .limit(1)
    )


def _record_failure(ticket_id: int, investigation_id: int, message: str, *, retryable: bool) -> None:
    safe_message = redact_secrets(message)[:400]
    with session_scope() as session:
        ticket = session.get(Ticket, ticket_id)
        investigation = session.get(Investigation, investigation_id)
        if investigation is not None and investigation.workflow_status == InvestigationStatus.RUNNING:
            investigation.workflow_status = InvestigationStatus.FAILED
            investigation.investigation_result = {"failure": safe_message, "retryable": retryable}
            investigation.completed_at = datetime.now(timezone.utc)
        if ticket is None or ticket.status not in {
            TicketStatus.INVESTIGATING,
            TicketStatus.EXECUTING,
        }:
            return
        if ticket.status == TicketStatus.EXECUTING:
            ticket.status = (
                TicketStatus.RETRY_SCHEDULED if retryable else TicketStatus.EXECUTION_FAILED
            )
            if not retryable and investigation is not None:
                investigation.workflow_status = InvestigationStatus.FAILED
            return
        prior_failures = session.scalar(
            select(func.count())
            .select_from(Investigation)
            .where(
                Investigation.ticket_id == ticket_id,
                Investigation.workflow_status == InvestigationStatus.FAILED,
                Investigation.investigation_id != investigation_id,
            )
        )
        if retryable and not prior_failures:
            ticket.status = TicketStatus.RETRY_SCHEDULED
            return
        ticket.status = TicketStatus.INVESTIGATION_FAILED
