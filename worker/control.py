"""Shared pause switch stored in PostgreSQL.

The API, the worker CLI, and the worker loop read and write the same row.
A missing row means processing is running. The worker reuses a recent read
for the configured poll interval so it does not query once per ticket.
"""

import threading
import time
from datetime import datetime, timezone

from app.config import get_settings
from app.database import session_scope
from app.models import WorkerControl

CONTROL_ID = 1
_lock = threading.Lock()
_cached_paused: bool | None = None
_cached_at = 0.0


def is_paused(*, fresh: bool = False) -> bool:
    """Return the shared pause flag. A missing row is treated as running."""
    global _cached_paused, _cached_at
    ttl = get_settings().worker_poll_interval_seconds
    now = time.monotonic()
    with _lock:
        if not fresh and _cached_paused is not None and (now - _cached_at) < ttl:
            return _cached_paused
    paused = _read_paused()
    with _lock:
        _cached_paused = paused
        _cached_at = time.monotonic()
    return paused


def set_paused(paused: bool) -> None:
    """Write the shared pause flag and refresh this process's cached value."""
    global _cached_paused, _cached_at
    with session_scope() as session:
        row = session.get(WorkerControl, CONTROL_ID)
        if row is None:
            session.add(WorkerControl(control_id=CONTROL_ID, paused=paused))
        else:
            row.paused = paused
            row.updated_at = datetime.now(timezone.utc)
    with _lock:
        _cached_paused = paused
        _cached_at = time.monotonic()


def reset_pause_cache() -> None:
    """Drop the in-process cache. Tests use this between cases."""
    global _cached_paused, _cached_at
    with _lock:
        _cached_paused = None
        _cached_at = 0.0


def _read_paused() -> bool:
    with session_scope() as session:
        row = session.get(WorkerControl, CONTROL_ID)
        if row is None:
            return False
        return bool(row.paused)
