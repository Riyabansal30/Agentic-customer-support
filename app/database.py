"""SQLAlchemy engines and session lifecycle for Neon PostgreSQL."""

import re
from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, QueuePool

from app.config import get_settings, require_direct_database_url

_URL_PATTERN = re.compile(r"postgres(?:ql)?(?:\+\w+)?://\S+", re.IGNORECASE)
_KEY_PATTERN = re.compile(r"(?:sk-ant-|AIza)[A-Za-z0-9_\-]+")

_application_engine: Engine | None = None
_application_session_factory: sessionmaker[Session] | None = None


class DatabaseConnectionError(RuntimeError):
    """Raised when a Neon connection cannot be verified. The message never includes a URL."""


def redact_secrets(message: str) -> str:
    message = _URL_PATTERN.sub("[redacted-url]", message)
    return _KEY_PATTERN.sub("[redacted-key]", message)


def build_application_engine(url: str) -> Engine:
    """Engine for normal queries. Neon already pools, so this pool stays small.

    Prepared statements are disabled because the Neon pooler is in transaction mode.
    SSL settings stay in the URL query string, including sslmode and channel_binding.
    """
    return create_engine(
        url,
        poolclass=QueuePool,
        pool_size=5,
        max_overflow=5,
        pool_timeout=30,
        pool_recycle=300,
        pool_pre_ping=True,
        connect_args={"prepare_threshold": None},
        echo=False,
    )


def build_migration_engine(url: str) -> Engine:
    """Direct Neon connection for Alembic. One connection, no client-side pool."""
    return create_engine(
        url,
        poolclass=NullPool,
        pool_pre_ping=True,
        echo=False,
    )


def get_engine() -> Engine:
    global _application_engine
    if _application_engine is None:
        _application_engine = build_application_engine(get_settings().database_url)
    return _application_engine


def get_session_factory() -> sessionmaker[Session]:
    global _application_session_factory
    if _application_session_factory is None:
        _application_session_factory = sessionmaker(
            bind=get_engine(),
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
    return _application_session_factory


def create_migration_engine() -> Engine:
    return build_migration_engine(require_direct_database_url())


@contextmanager
def session_scope(
    session_factory: sessionmaker[Session] | None = None,
) -> Generator[Session, None, None]:
    """Commit on success, roll back on failure, and always close the session."""
    factory = session_factory or get_session_factory()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db() -> Generator[Session, None, None]:
    """FastAPI-ready database dependency. Routes are added in a later phase."""
    with session_scope() as session:
        yield session


def dispose_engines() -> None:
    global _application_engine, _application_session_factory
    if _application_engine is not None:
        _application_engine.dispose()
    _application_engine = None
    _application_session_factory = None


def verify_connection(engine: Engine) -> dict[str, str | bool]:
    """Open one connection and return non-secret facts about the database."""
    try:
        with engine.connect() as connection:
            database_name = connection.execute(text("SELECT current_database()")).scalar_one()
            ssl_in_use = connection.execute(
                text("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()")
            ).scalar()
    except SQLAlchemyError as exc:
        raise DatabaseConnectionError(
            f"Could not connect to Neon ({type(exc).__name__}: {redact_secrets(str(exc))})."
        ) from None

    if database_name != "neondb":
        raise DatabaseConnectionError(
            f"Connected to database {database_name!r}, but the required database is neondb."
        )
    return {
        "database": str(database_name),
        "ssl": bool(ssl_in_use),
    }
