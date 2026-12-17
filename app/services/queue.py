"""Read scheduled tickets in business priority order.

Text order of the priority names is not the business order: low would sort
before medium. The rank below is critical, high, medium, then low. Older
tickets come first inside the same rank.
"""

from sqlalchemy import case, select
from sqlalchemy.orm import Session

from app.models import Ticket
from app.models.enums import TicketPriority, TicketStatus


def priority_rank():
    return case(
        (Ticket.priority == TicketPriority.CRITICAL, 0),
        (Ticket.priority == TicketPriority.HIGH, 1),
        (Ticket.priority == TicketPriority.MEDIUM, 2),
        (Ticket.priority == TicketPriority.LOW, 3),
        else_=4,
    )


def scheduled_tickets(session: Session, *, limit: int = 50) -> list[Ticket]:
    """Return scheduled tickets in the order the worker investigates them."""
    return list(
        session.scalars(
            select(Ticket)
            .where(Ticket.status == TicketStatus.SCHEDULED, Ticket.priority.is_not(None))
            .order_by(priority_rank().asc(), Ticket.created_at.asc(), Ticket.ticket_id.asc())
            .limit(limit)
        )
    )
