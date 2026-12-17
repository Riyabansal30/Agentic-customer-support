"""PostgreSQL checkpointer for paused LangGraph workflows.

The saver keeps one direct Neon connection. Neon's transaction pooler does not
preserve session state such as search_path, so this connection uses
DATABASE_URL_DIRECT. Checkpoint tables live in the `langgraph` schema and are
created by the installed saver. They are not part of the business schema.
"""

import threading

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import sql
from psycopg.rows import dict_row
from sqlalchemy.engine.url import make_url

from app.config import get_settings, require_direct_database_url
from app.database import redact_secrets

_lock = threading.Lock()
_connection: psycopg.Connection | None = None
_saver: PostgresSaver | None = None


def _libpq_url(sqlalchemy_url: str) -> str:
    parsed = make_url(sqlalchemy_url).set(drivername="postgresql")
    return parsed.render_as_string(hide_password=False)


def _connect(conninfo: str, *, schema: str | None) -> psycopg.Connection:
    kwargs: dict = {
        "autocommit": True,
        "prepare_threshold": 0,
        "row_factory": dict_row,
    }
    if schema is not None:
        kwargs["options"] = f"-c search_path={schema}"
    return psycopg.connect(conninfo, **kwargs)


def get_checkpointer() -> PostgresSaver:
    """Open the saver on first use and reuse it until shutdown."""
    global _connection, _saver
    with _lock:
        if _saver is not None:
            return _saver
        schema = get_settings().langgraph_checkpoint_schema
        conninfo = _libpq_url(require_direct_database_url())
        connection = None
        try:
            with _connect(conninfo, schema=None) as setup_conn:
                setup_conn.execute(
                    sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema))
                )
            connection = _connect(conninfo, schema=schema)
            selected = connection.execute("SELECT current_schema() AS schema").fetchone()
            if selected is None or selected["schema"] != schema:
                raise RuntimeError("The LangGraph checkpoint schema could not be selected.")
            saver = PostgresSaver(connection)
            saver.setup()
        except Exception as exc:
            if connection is not None and not connection.closed:
                connection.close()
            raise RuntimeError(
                f"LangGraph checkpoint setup failed: {redact_secrets(str(exc))[:300]}"
            ) from None
        _connection = connection
        _saver = saver
        return saver


def close_checkpointer() -> None:
    """Close the checkpoint connection. Safe to call more than once."""
    global _connection, _saver
    with _lock:
        connection = _connection
        _connection = None
        _saver = None
    if connection is not None and not connection.closed:
        connection.close()
