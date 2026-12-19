"""Shared worker pause flag. These tests use SQLite and do not touch Neon."""

from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.api.dashboard import pause_worker, resume_worker, worker_status
from app.database import session_scope
from app.models import Base, WorkerControl
from worker.control import CONTROL_ID, is_paused, reset_pause_cache, set_paused


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        if "CREATE" in statement.upper():
            statement = statement.replace("JSONB", "JSON").replace("::jsonb", "").replace("BIGINT", "INTEGER")
        return statement, parameters

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    @contextmanager
    def scoped(session_factory=None):
        with session_scope(factory) as session:
            yield session

    monkeypatch.setattr("worker.control.session_scope", scoped)
    reset_pause_cache()
    yield factory
    reset_pause_cache()
    engine.dispose()


def test_missing_setting_defaults_to_unpaused(db):
    assert is_paused(fresh=True) is False


def test_pause_and_resume_share_one_row(db):
    set_paused(True)
    assert is_paused(fresh=True) is True
    set_paused(False)
    assert is_paused(fresh=True) is False
    with session_scope(db) as session:
        rows = session.query(WorkerControl).all()
        assert len(rows) == 1
        assert rows[0].control_id == CONTROL_ID
        assert rows[0].paused is False


def test_api_pause_is_visible_to_the_worker(db):
    paused = pause_worker()
    assert paused.paused is True
    assert paused.state == "paused"
    assert is_paused(fresh=True) is True
    running = resume_worker()
    assert running.paused is False
    assert running.state == "running"
    status = worker_status()
    assert status.paused is False
    assert status.state == "running"


def test_cached_read_does_not_hide_a_fresh_api_read(db):
    set_paused(False)
    assert is_paused() is False
    with session_scope(db) as session:
        row = session.get(WorkerControl, CONTROL_ID)
        row.paused = True
    assert is_paused() is False
    assert is_paused(fresh=True) is True
