"""Support API routes."""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from agent.report import CaseReport, parse_case_report
from app.database import get_db
from app.models import Customer, Investigation, Order, Payment, Refund, Ticket
from app.models.enums import TicketCategory, TicketPriority, TicketStatus
from app.schemas.api import (
    CustomerCreate,
    CustomerRead,
    OrderCreate,
    OrderRead,
    PaymentCreate,
    PaymentRead,
    RefundRead,
    TicketCreate,
    TicketDetail,
    TicketPage,
    TicketRead,
)

health_router = APIRouter(tags=["health"])
customer_router = APIRouter(prefix="/customers", tags=["customers"])
order_router = APIRouter(prefix="/orders", tags=["orders"])
payment_router = APIRouter(prefix="/payments", tags=["payments"])
refund_router = APIRouter(prefix="/refunds", tags=["refunds"])
ticket_router = APIRouter(prefix="/tickets", tags=["tickets"])


@health_router.get("/health")
def health(session: Session = Depends(get_db)) -> dict[str, str]:
    database_name = session.scalar(select(func.current_database()))
    if database_name != "neondb":
        raise HTTPException(status_code=503, detail="Database connection failed.")
    return {"status": "ok", "database": database_name}


@customer_router.post("", response_model=CustomerRead, status_code=201)
def create_customer(body: CustomerCreate, session: Session = Depends(get_db)) -> Customer:
    customer = Customer(name=body.name, email=body.email)
    session.add(customer)
    session.flush()
    return customer


@customer_router.get("", response_model=list[CustomerRead])
def list_customers(
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=20, ge=1, le=50),
    session: Session = Depends(get_db),
) -> list[Customer]:
    statement = select(Customer).order_by(Customer.name.asc(), Customer.customer_id.asc())
    term = _search_term(q)
    if term:
        like = f"%{term}%"
        statement = statement.where(
            or_(func.lower(Customer.name).like(like), func.lower(Customer.email).like(like))
        )
    return list(session.scalars(statement.limit(limit)))


@customer_router.get("/{customer_id}/orders", response_model=list[OrderRead])
def list_customer_orders(customer_id: int, session: Session = Depends(get_db)) -> list[Order]:
    if session.get(Customer, customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer was not found.")
    return list(
        session.scalars(
            select(Order)
            .where(Order.customer_id == customer_id)
            .options(selectinload(Order.payments))
            .order_by(Order.order_id.desc())
        )
    )


@customer_router.get("/{customer_id}", response_model=CustomerRead)
def get_customer(customer_id: int, session: Session = Depends(get_db)) -> Customer:
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer was not found.")
    return customer


@order_router.post("", response_model=OrderRead, status_code=201)
def create_order(body: OrderCreate, session: Session = Depends(get_db)) -> Order:
    if session.get(Customer, body.customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer was not found.")
    order = Order(
        customer_id=body.customer_id,
        order_amount=body.order_amount,
        order_status=body.order_status,
        order_date=body.order_date,
        delivery_date=body.delivery_date,
    )
    session.add(order)
    session.flush()
    order.payments = []
    return order


@order_router.get("/{order_id}", response_model=OrderRead)
def get_order(order_id: int, session: Session = Depends(get_db)) -> Order:
    order = session.scalar(
        select(Order).where(Order.order_id == order_id).options(selectinload(Order.payments))
    )
    if order is None:
        raise HTTPException(status_code=404, detail="Order was not found.")
    return order


@order_router.get("/{order_id}/payments", response_model=list[PaymentRead])
def list_order_payments(order_id: int, session: Session = Depends(get_db)) -> list[Payment]:
    if session.get(Order, order_id) is None:
        raise HTTPException(status_code=404, detail="Order was not found.")
    return list(
        session.scalars(
            select(Payment).where(Payment.order_id == order_id).order_by(Payment.payment_id)
        )
    )


@payment_router.post("", response_model=PaymentRead, status_code=201)
def create_payment(body: PaymentCreate, session: Session = Depends(get_db)) -> Payment:
    if session.get(Order, body.order_id) is None:
        raise HTTPException(status_code=404, detail="Order was not found.")
    payment = Payment(
        order_id=body.order_id,
        amount=body.amount,
        payment_status=body.payment_status,
        transaction_date=body.transaction_date,
    )
    session.add(payment)
    session.flush()
    return payment


@refund_router.get("/{refund_id}", response_model=RefundRead)
def get_refund(refund_id: int, session: Session = Depends(get_db)) -> Refund:
    refund = session.get(Refund, refund_id)
    if refund is None:
        raise HTTPException(status_code=404, detail="Refund was not found.")
    return refund


@ticket_router.post("", response_model=TicketRead, status_code=201)
def create_ticket(body: TicketCreate, session: Session = Depends(get_db)) -> Ticket:
    if session.get(Customer, body.customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer was not found.")
    if body.order_id is not None:
        order = session.get(Order, body.order_id)
        if order is None:
            raise HTTPException(status_code=404, detail="Order was not found.")
        if order.customer_id != body.customer_id:
            raise HTTPException(status_code=409, detail="Order does not belong to this customer.")
    ticket = Ticket(
        customer_id=body.customer_id,
        order_id=body.order_id,
        issue_description=body.issue_description,
        category=body.category,
        issue_type=body.issue_type,
        priority=body.priority,
        status=body.status,
        source=body.source,
    )
    session.add(ticket)
    session.flush()
    return ticket


@ticket_router.get("", response_model=TicketPage)
def list_tickets(
    status: TicketStatus | None = None,
    category: TicketCategory | None = None,
    priority: TicketPriority | None = None,
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> TicketPage:
    filters = []
    term = _search_term(q)
    if term:
        clauses = [Ticket.issue_description.ilike(f"%{term}%")]
        if term.isdigit() and len(term) <= 18:
            clauses.append(Ticket.ticket_id == int(term))
        filters.append(or_(*clauses))
    if status is not None:
        filters.append(Ticket.status == status)
    if category is not None:
        filters.append(Ticket.category == category)
    if priority is not None:
        filters.append(Ticket.priority == priority)
    total = session.scalar(select(func.count()).select_from(Ticket).where(*filters)) or 0
    items = list(
        session.scalars(
            select(Ticket)
            .where(*filters)
            .order_by(Ticket.created_at.desc(), Ticket.ticket_id.desc())
            .limit(limit)
            .offset(offset)
        )
    )
    return TicketPage(items=items, total=total, limit=limit, offset=offset)


@ticket_router.get("/{ticket_id}/report", response_model=CaseReport)
def get_ticket_report(ticket_id: int, session: Session = Depends(get_db)) -> CaseReport:
    if session.get(Ticket, ticket_id) is None:
        raise HTTPException(status_code=404, detail="Ticket was not found.")
    report = _latest_case_report(session, ticket_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Investigation report was not found.")
    return report


@ticket_router.get("/{ticket_id}", response_model=TicketDetail)
def get_ticket(ticket_id: int, session: Session = Depends(get_db)) -> TicketDetail:
    ticket = session.scalar(
        select(Ticket)
        .where(Ticket.ticket_id == ticket_id)
        .options(
            selectinload(Ticket.customer),
            selectinload(Ticket.order).selectinload(Order.payments),
        )
    )
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket was not found.")
    detail = TicketDetail.model_validate(ticket)
    detail.report = _latest_case_report(session, ticket_id)
    return detail


def _search_term(value: str | None) -> str:
    if not value:
        return ""
    return value.strip().replace("%", "").replace("_", "").lower()


def _latest_case_report(session: Session, ticket_id: int) -> CaseReport | None:
    investigation = session.scalar(
        select(Investigation)
        .where(Investigation.ticket_id == ticket_id)
        .order_by(Investigation.investigation_id.desc())
        .limit(1)
    )
    if investigation is None:
        return None
    return parse_case_report(investigation.investigation_result)
