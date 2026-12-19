"""Claim new tickets, classify them, and schedule the ones that are understood.

Each database change is its own short transaction. Row locks use
FOR UPDATE SKIP LOCKED so a second worker skips a ticket already being claimed.
"""

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import session_scope
from app.models import Ticket
from app.models.enums import TicketCategory, TicketPriority, TicketSource, TicketStatus
from app.services.classification import build_classifier
from app.services.priority import assign_priority
from app.services.queue import priority_rank

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IntakeResult:
    ticket_id: int
    status: TicketStatus
    category: TicketCategory | None
    issue_type: str | None
    priority: TicketPriority | None
    source: TicketSource


def _snapshot(ticket: Ticket) -> IntakeResult:
    return IntakeResult(
        ticket_id=ticket.ticket_id,
        status=ticket.status,
        category=ticket.category,
        issue_type=ticket.issue_type,
        priority=ticket.priority,
        source=ticket.source,
    )


def _lock_oldest(session: Session, status: TicketStatus) -> Ticket | None:
    return session.scalar(
        select(Ticket)
        .where(Ticket.status == status)
        .order_by(Ticket.created_at.asc(), Ticket.ticket_id.asc())
        .limit(1)
        .with_for_update(skip_locked=True)
    )


def classify_next_new() -> IntakeResult | None:
    """Claim one new ticket. Schedule is a separate transaction."""
    classifier = build_classifier()
    with session_scope() as session:
        ticket = _lock_oldest(session, TicketStatus.NEW)
        if ticket is None:
            return None
        classification = classifier.classify(ticket.issue_description)
        if classification is None:
            ticket.category = None
            ticket.issue_type = "unclassified"
            ticket.priority = assign_priority(
                issue_type="unclassified",
                description=ticket.issue_description,
            )
            ticket.status = TicketStatus.CLASSIFIED
            logger.info(
                "ticket %s source %s could not be classified and was queued for escalation approval",
                ticket.ticket_id,
                ticket.source.value,
            )
            return _snapshot(ticket)
        ticket.category = classification.category
        ticket.issue_type = classification.issue_type
        ticket.priority = assign_priority(
            issue_type=classification.issue_type,
            description=ticket.issue_description,
        )
        ticket.status = TicketStatus.CLASSIFIED
        logger.info(
            "ticket %s source %s classified category=%s issue_type=%s priority=%s",
            ticket.ticket_id,
            ticket.source.value,
            ticket.category.value,
            ticket.issue_type,
            ticket.priority.value,
        )
        return _snapshot(ticket)


def schedule_next_classified() -> IntakeResult | None:
    """Claim one classified ticket and mark it scheduled.

    Issue type and priority are already stored, so this does not classify the
    ticket again. Category may be empty for an unclassified ticket. Locks use
    FOR UPDATE SKIP LOCKED. Claim order matches the scheduled queue: critical,
    high, medium, low, then oldest.
    """
    with session_scope() as session:
        ticket = session.scalar(
            select(Ticket)
            .where(
                Ticket.status == TicketStatus.CLASSIFIED,
                Ticket.priority.is_not(None),
                Ticket.issue_type.is_not(None),
            )
            .order_by(priority_rank().asc(), Ticket.created_at.asc(), Ticket.ticket_id.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if ticket is None:
            return None
        ticket.status = TicketStatus.SCHEDULED
        logger.info(
            "ticket %s scheduled from classified priority=%s",
            ticket.ticket_id,
            ticket.priority.value,
        )
        return _snapshot(ticket)
