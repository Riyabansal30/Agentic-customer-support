"""Polling loop for autonomous ticket intake."""

import logging
import signal
import threading

from sqlalchemy.exc import SQLAlchemyError

from agent.checkpointer import close_checkpointer
from app.config import get_settings
from app.database import dispose_engines, redact_secrets
from app.models.enums import TicketStatus
from worker.control import is_paused
from worker.intake import classify_next_new, schedule_next_classified
from worker.investigate import investigate_next, resume_decided_workflows

logger = logging.getLogger(__name__)


def _backoff_seconds(poll_interval: float, failures: int) -> float:
    return min(poll_interval * (2 ** min(failures, 5)), 60.0)


def worker_loop(stop: threading.Event) -> None:
    settings = get_settings()
    poll_interval = settings.worker_poll_interval_seconds
    batch_size = settings.worker_batch_size
    failures = 0
    announced_pause = False
    while not stop.is_set():
        processed = 0
        try:
            if is_paused():
                if not announced_pause:
                    logger.info("Autonomous processing is paused.")
                    announced_pause = True
                stop.wait(poll_interval)
                continue
            if announced_pause:
                logger.info("Autonomous processing resumed.")
                announced_pause = False
            while processed < batch_size and not stop.is_set() and not is_paused():
                # Tickets left classified by a crash are claimed before any new ticket.
                if schedule_next_classified() is not None:
                    processed += 1
                    continue
                classified = classify_next_new()
                if classified is None:
                    break
                if classified.status is TicketStatus.CLASSIFIED:
                    schedule_next_classified()
                processed += 1
            while processed < batch_size and not stop.is_set() and not is_paused():
                if resume_decided_workflows():
                    processed += 1
                    continue
                if not investigate_next():
                    break
                processed += 1
            failures = 0
        except SQLAlchemyError as exc:
            failures += 1
            delay = _backoff_seconds(poll_interval, failures)
            logger.warning(
                "Temporary database failure. Retrying in %.0f seconds. %s",
                delay,
                redact_secrets(str(exc)),
            )
            stop.wait(delay)
            continue
        except Exception as exc:
            failures += 1
            delay = _backoff_seconds(poll_interval, failures)
            logger.error(
                "Ticket processing failed. Retrying in %.0f seconds. %s",
                delay,
                redact_secrets(str(exc)),
            )
            stop.wait(delay)
            continue
        if processed == 0:
            stop.wait(poll_interval)


def run_worker() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("google_genai").setLevel(logging.WARNING)
    stop = threading.Event()

    def request_stop(_signum: int, _frame: object) -> None:
        logger.info("Shutdown requested.")
        stop.set()

    signal.signal(signal.SIGINT, request_stop)
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), request_stop)

    logger.info(
        "Worker started. poll=%ss batch=%s concurrency=%s gemini_model=%s gemini_key_configured=%s",
        settings.worker_poll_interval_seconds,
        settings.worker_batch_size,
        settings.worker_concurrency,
        settings.gemini_model,
        bool(settings.gemini_api_key.strip()),
    )
    threads = [
        threading.Thread(
            target=worker_loop,
            args=(stop,),
            name=f"ticket-worker-{index + 1}",
            daemon=False,
        )
        for index in range(settings.worker_concurrency)
    ]
    for thread in threads:
        thread.start()
    try:
        while not stop.is_set():
            stop.wait(0.5)
    except KeyboardInterrupt:
        logger.info("Shutdown requested.")
        stop.set()
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=30)
        close_checkpointer()
        dispose_engines()
        logger.info("Worker stopped.")
