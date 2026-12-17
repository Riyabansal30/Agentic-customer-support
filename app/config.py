"""Application settings loaded from the environment or the project root .env file."""

import os
import re
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine.url import make_url

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = PROJECT_ROOT / ".env"
# A container receives variables from the environment and does not contain .env.
_ENV_FILE = ENV_FILE if ENV_FILE.exists() else None


class DatabaseSettingsError(RuntimeError):
    """Raised when database settings are missing or point at the wrong Neon endpoint."""


def normalize_database_url(url: str) -> str:
    """Use the psycopg driver while preserving credentials, host, and query parameters."""
    try:
        parsed = make_url(url.strip())
    except Exception:
        raise DatabaseSettingsError("A database URL is not a valid PostgreSQL URL.") from None

    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    elif parsed.drivername != "postgresql+psycopg":
        raise DatabaseSettingsError(
            "Database URLs must use the postgresql or postgresql+psycopg scheme."
        )
    return parsed.render_as_string(hide_password=False)


def _require_neon_target(url: str, *, pooled: bool) -> str:
    try:
        parsed = make_url(url)
    except Exception:
        raise DatabaseSettingsError("A database URL is not a valid PostgreSQL URL.") from None

    host = parsed.host or ""
    is_pooler = "-pooler" in host
    if pooled and not is_pooler:
        raise DatabaseSettingsError(
            "DATABASE_URL must use the Neon pooled hostname (the host contains '-pooler')."
        )
    if not pooled and is_pooler:
        raise DatabaseSettingsError(
            "DATABASE_URL_DIRECT must use the non-pooler Neon hostname."
        )
    if parsed.database != "neondb":
        raise DatabaseSettingsError("The Neon database name must be neondb.")
    if parsed.query.get("sslmode") != "require":
        raise DatabaseSettingsError("Neon URLs must include sslmode=require.")
    return url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    log_level: str = "INFO"
    database_url: str = Field(validation_alias="DATABASE_URL")
    database_url_direct: str | None = Field(default=None, validation_alias="DATABASE_URL_DIRECT")
    worker_poll_interval_seconds: float = Field(
        default=5.0, gt=0, validation_alias="WORKER_POLL_INTERVAL_SECONDS"
    )
    worker_batch_size: int = Field(default=5, ge=1, le=100, validation_alias="WORKER_BATCH_SIZE")
    worker_concurrency: int = Field(default=1, ge=1, le=8, validation_alias="WORKER_CONCURRENCY")
    worker_investigation_stale_seconds: int = Field(
        default=120, ge=30, validation_alias="WORKER_INVESTIGATION_STALE_SECONDS"
    )
    gemini_api_key: str = Field(default="", validation_alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-3.5-flash-lite", validation_alias="GEMINI_MODEL")
    langgraph_checkpoint_schema: str = Field(
        default="langgraph", validation_alias="LANGGRAPH_CHECKPOINT_SCHEMA"
    )

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_application_url(cls, value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            raise DatabaseSettingsError("DATABASE_URL is missing from .env.")
        return _require_neon_target(normalize_database_url(value), pooled=True)

    @field_validator("database_url_direct", mode="before")
    @classmethod
    def _normalize_direct_url(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            return None
        return _require_neon_target(normalize_database_url(value), pooled=False)

    @field_validator("langgraph_checkpoint_schema")
    @classmethod
    def _checkpoint_schema(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value or ""):
            raise DatabaseSettingsError(
                "LANGGRAPH_CHECKPOINT_SCHEMA must be a single PostgreSQL identifier."
            )
        return value


@lru_cache
def get_settings() -> Settings:
    if _ENV_FILE is None and not os.environ.get("DATABASE_URL", "").strip():
        raise DatabaseSettingsError(
            "The project root .env file is missing. Copy .env.example to .env and set "
            "DATABASE_URL and DATABASE_URL_DIRECT from the Neon console. Do not commit .env. "
            "A container can receive the same variables from its environment instead."
        )
    try:
        return Settings()
    except DatabaseSettingsError:
        raise
    except Exception:
        raise DatabaseSettingsError(
            "Database settings could not be loaded. "
            "Set DATABASE_URL to the pooled Neon URL and DATABASE_URL_DIRECT to the direct Neon URL."
        ) from None


def require_direct_database_url() -> str:
    """Return the direct Neon URL used for migrations, or stop with setup instructions."""
    direct_url = get_settings().database_url_direct
    if direct_url:
        return direct_url
    raise DatabaseSettingsError(
        "DATABASE_URL_DIRECT is missing from .env. Alembic uses Neon's direct connection, "
        "not the pooled application URL.\n"
        "In the Neon console, open project agentic-customer-support, choose Connect, "
        "and turn off Connection pooling. Copy the neondb connection string into "
        "DATABASE_URL_DIRECT. Its hostname is the pooled hostname with '-pooler' removed. "
        "Keep sslmode=require. Do not reuse DATABASE_URL for migrations."
    )
