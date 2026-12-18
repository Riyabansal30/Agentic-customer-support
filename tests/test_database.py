from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import (
    DatabaseSettingsError,
    Settings,
    get_settings,
    normalize_database_url,
    require_direct_database_url,
)
from app.database import redact_secrets, session_scope
from app.models import Customer, Order, Payment, Ticket
from app.models.enums import OrderStatus, PaymentStatus, TicketSource, TicketStatus

POOLED = (
    "postgresql://owner:test-password@ep-example-pooler.c-5.ap-southeast-1.aws.neon.tech/neondb"
    "?sslmode=require&channel_binding=require"
)
DIRECT = (
    "postgresql://owner:test-password@ep-example.c-5.ap-southeast-1.aws.neon.tech/neondb"
    "?sslmode=require&channel_binding=require"
)


def test_database_url_uses_psycopg_and_keeps_query_parameters():
    normalized = normalize_database_url(POOLED)
    assert normalized.startswith("postgresql+psycopg://")
    assert "-pooler" in normalized
    assert "sslmode=require" in normalized
    assert "channel_binding=require" in normalized
    assert "test-password" in normalized


def test_settings_reject_a_direct_url_for_application_queries():
    with pytest.raises(DatabaseSettingsError, match="pooled hostname"):
        Settings(_env_file=None, database_url=DIRECT)


def test_settings_reject_a_pooled_url_for_migrations():
    with pytest.raises(DatabaseSettingsError, match="non-pooler"):
        Settings(_env_file=None, database_url=POOLED, database_url_direct=POOLED)


def test_direct_url_required_before_migrations(monkeypatch):
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: Settings(_env_file=None, database_url=POOLED, database_url_direct=None),
    )
    with pytest.raises(DatabaseSettingsError, match="DATABASE_URL_DIRECT is missing"):
        require_direct_database_url()


def test_redact_secrets_removes_connection_urls():
    message = redact_secrets(f"failed connecting with {POOLED}")
    assert "test-password" not in message
    assert "[redacted-url]" in message


def test_session_scope_commits_and_closes():
    session = _FakeSession()
    with session_scope(session_factory=lambda: session):
        session.info["used"] = True
    assert session.committed is True
    assert session.rolled_back is False
    assert session.closed is True


def test_session_scope_rolls_back_when_work_fails():
    session = _FakeSession()
    with pytest.raises(RuntimeError, match="write failed"):
        with session_scope(session_factory=lambda: session):
            raise RuntimeError("write failed")
    assert session.committed is False
    assert session.rolled_back is True
    assert session.closed is True


def test_neon_connectivity_or_missing_configuration():
    try:
        get_settings()
    except DatabaseSettingsError as exc:
        pytest.skip(f"Neon configuration is missing, so connectivity was not tested: {exc}")

    from app.database import get_engine

    engine = get_engine()
    try:
        with engine.connect() as connection:
            connection.execute(text("SET TRANSACTION READ ONLY"))
            database_name = connection.execute(text("SELECT current_database()")).scalar_one()
            # Neon's proxy can report pg_stat_ssl.ssl as false. libpq records
            # whether this client connection actually negotiated SSL.
            ssl_in_use = connection.connection.driver_connection.pgconn.ssl_in_use
            connection.rollback()
    except Exception as exc:
        pytest.fail(f"Neon connectivity failed: {redact_secrets(str(exc))}")

    assert database_name == "neondb"
    assert ssl_in_use is True


def test_basic_crud_rolls_back_on_neon():
    """Insert related rows and roll back. Nothing is committed to the hosted database."""
    try:
        get_settings()
    except DatabaseSettingsError as exc:
        pytest.skip(f"Neon configuration is missing, so CRUD was not tested: {exc}")

    from app.database import get_engine

    engine = get_engine()
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection)
    try:
        if not _table_exists(session, "customers"):
            pytest.skip(
                "Neon is reachable, but the initial migration has not been applied. "
                "CRUD was not run and no data was written."
            )
        if not _column_exists(session, "orders", "delivery_date"):
            pytest.skip(
                "The delivery_date migration has not been applied. "
                "CRUD was not run and no data was written."
            )
        customer = Customer(name="Phase One Customer", email="phase1-crud@example.com")
        session.add(customer)
        session.flush()
        order = Order(
            customer_id=customer.customer_id,
            order_amount=Decimal("25.50"),
            order_status=OrderStatus.CONFIRMED,
            order_date=datetime.now(timezone.utc),
        )
        session.add(order)
        session.flush()
        payment = Payment(
            order_id=order.order_id,
            amount=Decimal("25.50"),
            payment_status=PaymentStatus.SUCCEEDED,
            transaction_date=datetime.now(timezone.utc),
        )
        session.add(payment)
        session.flush()
        ticket = Ticket(
            customer_id=customer.customer_id,
            order_id=order.order_id,
            issue_description="Payment captured twice.",
            category="payments",
            issue_type="duplicate_charge",
            priority="high",
            status=TicketStatus.NEW,
            source=TicketSource.MANUAL,
        )
        session.add(ticket)
        session.flush()

        loaded = session.get(Ticket, ticket.ticket_id)
        assert loaded is not None
        assert loaded.customer.email == "phase1-crud@example.com"
        assert loaded.order.order_amount == Decimal("25.50")
        loaded.issue_description = "Payment captured twice. Updated."
        session.flush()
        assert session.get(Ticket, ticket.ticket_id).issue_description.endswith("Updated.")
        session.delete(loaded)
        session.flush()
        assert session.get(Ticket, ticket.ticket_id) is None
    except SQLAlchemyError as exc:
        pytest.fail(f"CRUD against Neon failed before rollback: {exc.__class__.__name__}")
    finally:
        session.close()
        if transaction.is_active:
            transaction.rollback()
        connection.close()


def _column_exists(session: Session, table_name: str, column_name: str) -> bool:
    return bool(
        session.execute(
            text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :table_name "
                "AND column_name = :column_name"
            ),
            {"table_name": table_name, "column_name": column_name},
        ).scalar()
    )


def _table_exists(session: Session, table_name: str) -> bool:
    return bool(
        session.execute(
            text("SELECT to_regclass(:table_name)"),
            {"table_name": f"public.{table_name}"},
        ).scalar()
    )


class _FakeSession:
    def __init__(self):
        self.committed = False
        self.rolled_back = False
        self.closed = False
        self.info = {}

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True
