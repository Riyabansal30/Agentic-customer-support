from pathlib import Path

import pytest
from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    create_engine,
    text,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateTable

from app.models import (
    ActionLog,
    Approval,
    Base,
    Customer,
    Investigation,
    Order,
    Payment,
    Refund,
    Ticket,
    WorkerControl,
)
from app.models.enums import TicketCategory, TicketPriority, TicketStatus


EXPECTED_TABLES = {
    "customers",
    "orders",
    "payments",
    "refunds",
    "tickets",
    "approvals",
    "action_logs",
    "investigations",
    "worker_control",
}


def test_models_import_and_register_tables():
    assert set(Base.metadata.tables) == EXPECTED_TABLES
    assert Customer.__tablename__ == "customers"
    assert Ticket.__tablename__ == "tickets"
    assert WorkerControl.__tablename__ == "worker_control"


def test_foreign_keys_link_commerce_and_workflow_records():
    assert _fk_targets(Order) == {"customers.customer_id"}
    assert _fk_targets(Payment) == {"orders.order_id"}
    assert _fk_targets(Refund) == {"payments.payment_id"}
    assert _fk_targets(Ticket) == {"customers.customer_id", "orders.order_id"}
    assert _fk_targets(Approval) == {"tickets.ticket_id"}
    assert _fk_targets(ActionLog) == {"tickets.ticket_id"}
    assert _fk_targets(Investigation) == {"tickets.ticket_id"}


def test_relationships_are_bidirectional():
    assert Order.customer.property.back_populates == "orders"
    assert Ticket.customer.property.back_populates == "tickets"
    assert Ticket.order.property.back_populates == "tickets"
    assert Payment.order.property.back_populates == "payments"
    assert Refund.payment.property.back_populates == "refunds"
    assert Approval.ticket.property.back_populates == "approvals"
    assert ActionLog.ticket.property.back_populates == "action_logs"
    assert Investigation.ticket.property.back_populates == "investigations"


def test_required_fields_and_constraints():
    assert _non_nullable(Customer) >= {"customer_id", "name", "email", "created_at"}
    assert _non_nullable(Ticket) >= {
        "ticket_id",
        "customer_id",
        "issue_description",
        "status",
        "source",
        "created_at",
        "updated_at",
    }
    assert Ticket.__table__.c.category.nullable is True
    assert Ticket.__table__.c.priority.nullable is True
    assert Ticket.__table__.c.order_id.nullable is True

    assert _has_unique(Customer.__table__.c.email)
    assert _has_unique(ActionLog.__table__.c.idempotency_key)
    assert "order_amount >= 0" in _check_sql(Order)
    assert "amount >= 0" in _check_sql(Payment)
    assert "amount >= 0" in _check_sql(Refund)

    assert isinstance(Approval.__table__.c.action_parameters.type, JSONB)
    assert isinstance(Investigation.__table__.c.investigation_result.type, JSONB)

    category_values = set(Ticket.__table__.c.category.type.enums)
    assert category_values == {item.value for item in TicketCategory}
    assert set(Ticket.__table__.c.status.type.enums) == {item.value for item in TicketStatus}
    assert set(Ticket.__table__.c.priority.type.enums) == {item.value for item in TicketPriority}
    assert "product_defect" not in category_values


def test_approval_action_parameters_reject_null_and_accept_empty_object():
    column = Approval.__table__.c.action_parameters
    assert column.nullable is False
    assert isinstance(column.type, JSONB)
    assert str(column.server_default.arg) == "'{}'::jsonb"
    assert column.default.arg(None) == {}
    assert column.default.arg(None) is not column.default.arg(None)

    clause = "action_parameters JSONB DEFAULT '{}'::jsonb NOT NULL"
    compiled = str(
        CreateTable(Approval.__table__).compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    migration = Path("alembic/versions/20261216_0001_initial_schema.py").read_text(encoding="utf-8")
    assert clause in compiled
    assert clause in migration

    explicit = Approval(ticket_id=1, proposed_action="issue_refund", action_parameters={})
    assert explicit.action_parameters == {}

    engine = create_engine("sqlite://")
    metadata = MetaData()
    table = Table(
        "approvals",
        metadata,
        Column("approval_id", Integer, primary_key=True),
        Column("ticket_id", Integer, nullable=False),
        Column("proposed_action", String(64), nullable=False),
        Column(
            "action_parameters",
            JSON(none_as_null=True),
            nullable=column.nullable,
            default=column.default.arg,
        ),
    )
    metadata.create_all(engine)

    with engine.begin() as connection:
        connection.execute(
            table.insert().values(ticket_id=1, proposed_action="issue_refund", action_parameters={})
        )
        connection.execute(table.insert().values(ticket_id=2, proposed_action="escalate"))
        stored = connection.execute(
            text("SELECT action_parameters FROM approvals ORDER BY approval_id")
        ).scalars().all()
    assert stored == ["{}", "{}"]

    with engine.begin() as connection:
        with pytest.raises(IntegrityError):
            connection.execute(
                table.insert().values(
                    ticket_id=3,
                    proposed_action="issue_refund",
                    action_parameters=None,
                )
            )


def test_queue_index_includes_status_and_priority():
    index_columns = {
        index.name: tuple(column.name for column in index.columns)
        for index in Ticket.__table__.indexes
    }
    assert index_columns["ix_tickets_queue"] == ("status", "priority", "created_at")


def _fk_targets(model) -> set[str]:
    return {fk.target_fullname for fk in model.__table__.foreign_keys}


def _non_nullable(model) -> set[str]:
    return {column.name for column in model.__table__.columns if not column.nullable}


def _has_unique(column) -> bool:
    if column.unique:
        return True
    return any(
        isinstance(constraint, UniqueConstraint)
        and column.name in {item.name for item in constraint.columns}
        for constraint in column.table.constraints
    )


def _check_sql(model) -> set[str]:
    return {
        str(constraint.sqltext)
        for constraint in model.__table__.constraints
        if isinstance(constraint, CheckConstraint)
    }
