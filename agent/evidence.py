"""Read only the business records that belong to the ticket under investigation."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Customer, Order, Payment, Refund, Ticket


def _value(item: object) -> str:
    if hasattr(item, "value"):
        return str(item.value)
    return str(item)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat()


def _money(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value, "f")


def get_ticket(session: Session, ticket_id: int) -> dict | None:
    ticket = session.get(Ticket, ticket_id)
    if ticket is None:
        return None
    return {
        "ticket_id": ticket.ticket_id,
        "customer_id": ticket.customer_id,
        "order_id": ticket.order_id,
        "issue_description": ticket.issue_description,
        "category": _value(ticket.category) if ticket.category else None,
        "issue_type": ticket.issue_type,
        "priority": _value(ticket.priority) if ticket.priority else None,
        "status": _value(ticket.status),
        "source": _value(ticket.source),
        "created_at": _iso(ticket.created_at),
    }


def get_customer(session: Session, customer_id: int) -> dict | None:
    customer = session.get(Customer, customer_id)
    if customer is None:
        return None
    return {
        "customer_id": customer.customer_id,
        "name": customer.name,
        "email": customer.email,
    }


def get_order(session: Session, order_id: int) -> dict | None:
    order = session.get(Order, order_id)
    if order is None:
        return None
    return {
        "order_id": order.order_id,
        "customer_id": order.customer_id,
        "order_amount": _money(order.order_amount),
        "order_status": _value(order.order_status),
        "order_date": _iso(order.order_date),
        "delivery_date": _iso(order.delivery_date),
    }


def get_payments(session: Session, order_id: int) -> list[dict]:
    rows = session.scalars(
        select(Payment).where(Payment.order_id == order_id).order_by(Payment.payment_id.asc())
    )
    return [
        {
            "payment_id": row.payment_id,
            "order_id": row.order_id,
            "amount": _money(row.amount),
            "payment_status": _value(row.payment_status),
            "transaction_date": _iso(row.transaction_date),
        }
        for row in rows
    ]


def get_refunds(session: Session, payment_ids: list[int]) -> list[dict]:
    if not payment_ids:
        return []
    rows = session.scalars(
        select(Refund)
        .where(Refund.payment_id.in_(payment_ids))
        .order_by(Refund.refund_id.asc())
    )
    return [
        {
            "refund_id": row.refund_id,
            "payment_id": row.payment_id,
            "amount": _money(row.amount),
            "refund_status": _value(row.refund_status),
            "created_at": _iso(row.created_at),
        }
        for row in rows
    ]


def gather_ticket_evidence(session: Session, ticket_id: int) -> dict:
    """Collect the ticket, its own customer, and that order's payments and refunds.

    Records for a different customer are not included. Gaps and conflicts are
    stated from the rows that were read. Nothing is filled in.
    """
    ticket = get_ticket(session, ticket_id)
    if ticket is None:
        return {
            "ticket": None,
            "customer": None,
            "order": None,
            "payments": [],
            "refunds": [],
            "gaps": [{"field": "ticket", "detail": "The ticket record was not found."}],
            "conflicts": [],
            "sources": [],
        }

    sources = [f"ticket:{ticket['ticket_id']}"]
    gaps: list[dict[str, str]] = []
    conflicts: list[dict] = []
    customer = get_customer(session, ticket["customer_id"])
    if customer is None:
        gaps.append(
            {
                "field": "customer",
                "detail": "No customer record was found for this ticket.",
                "source": f"ticket:{ticket['ticket_id']}",
            }
        )
    else:
        sources.append(f"customer:{customer['customer_id']}")

    order = None
    payments: list[dict] = []
    refunds: list[dict] = []
    if ticket["order_id"] is None:
        gaps.append(
            {
                "field": "order",
                "detail": "The ticket is not linked to an order.",
                "source": f"ticket:{ticket['ticket_id']}",
            }
        )
    else:
        order = get_order(session, ticket["order_id"])
        if order is None:
            gaps.append(
                {
                    "field": "order",
                    "detail": "The linked order record was not found.",
                    "source": f"ticket:{ticket['ticket_id']}",
                }
            )
        elif customer is not None and order["customer_id"] != customer["customer_id"]:
            conflicts.append(
                {
                    "code": "order_customer_mismatch",
                    "detail": "The linked order belongs to a different customer. Its payment details were withheld.",
                    "sources": [f"ticket:{ticket['ticket_id']}", f"order:{order['order_id']}"],
                }
            )
            order = {
                "order_id": order["order_id"],
                "customer_id": order["customer_id"],
                "withheld": True,
            }
            sources.append(f"order:{order['order_id']}")
        else:
            sources.append(f"order:{order['order_id']}")
            payments = get_payments(session, order["order_id"])
            if not payments:
                gaps.append(
                    {
                        "field": "payments",
                        "detail": "The order has no payment records.",
                        "source": f"order:{order['order_id']}",
                    }
                )
            else:
                sources.extend(f"payment:{row['payment_id']}" for row in payments)
                refunds = get_refunds(session, [row["payment_id"] for row in payments])
                sources.extend(f"refund:{row['refund_id']}" for row in refunds)
                _payment_conflicts(order, payments, refunds, conflicts)

    return {
        "ticket": ticket,
        "customer": customer,
        "order": order,
        "payments": payments,
        "refunds": refunds,
        "gaps": gaps,
        "conflicts": conflicts,
        "sources": sources,
    }


def _payment_conflicts(order: dict, payments: list[dict], refunds: list[dict], conflicts: list[dict]) -> None:
    succeeded = [row for row in payments if row["payment_status"] == "succeeded"]
    if len(succeeded) > 1:
        conflicts.append(
            {
                "code": "duplicate_succeeded_payments",
                "detail": "The order has more than one succeeded payment.",
                "sources": [f"payment:{row['payment_id']}" for row in succeeded],
            }
        )
    if succeeded and order.get("order_amount") is not None:
        paid = sum(Decimal(row["amount"]) for row in succeeded)
        if paid != Decimal(order["order_amount"]):
            conflicts.append(
                {
                    "code": "succeeded_total_differs_from_order",
                    "detail": "The succeeded payment total does not equal the order amount.",
                    "sources": [f"order:{order['order_id']}"]
                    + [f"payment:{row['payment_id']}" for row in succeeded],
                }
            )
    refund_totals: dict[int, Decimal] = {}
    for refund in refunds:
        refund_totals[refund["payment_id"]] = refund_totals.get(refund["payment_id"], Decimal("0")) + Decimal(
            refund["amount"]
        )
    amounts = {row["payment_id"]: Decimal(row["amount"]) for row in payments}
    statuses = {row["payment_id"]: row["payment_status"] for row in payments}
    for payment_id, total in refund_totals.items():
        if total > amounts.get(payment_id, Decimal("0")):
            conflicts.append(
                {
                    "code": "refund_exceeds_payment",
                    "detail": "Refund amounts for a payment are greater than that payment.",
                    "sources": [f"payment:{payment_id}"],
                }
            )
        if statuses.get(payment_id) == "failed":
            conflicts.append(
                {
                    "code": "refund_on_failed_payment",
                    "detail": "A refund record exists for a failed payment.",
                    "sources": [f"payment:{payment_id}"],
                }
            )
