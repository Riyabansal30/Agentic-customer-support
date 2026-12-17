"""FastAPI entry point for the customer support backend."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from agent.checkpointer import close_checkpointer
from app.config import get_settings
from app.api.approvals import approval_router
from app.api.dashboard import dashboard_router
from app.api.errors import register_error_handlers
from app.api.routes import (
    customer_router,
    health_router,
    order_router,
    payment_router,
    refund_router,
    ticket_router,
)
from app.database import dispose_engines

logger = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    logger.info(
        "API starting. gemini_model=%s gemini_key_configured=%s",
        settings.gemini_model,
        bool(settings.gemini_api_key.strip()),
    )
    yield
    close_checkpointer()
    dispose_engines()
    logger.info("API stopped.")


def create_app() -> FastAPI:
    app = FastAPI(title="Customer Support API", lifespan=lifespan)
    register_error_handlers(app)
    app.include_router(health_router)
    app.include_router(customer_router)
    app.include_router(order_router)
    app.include_router(payment_router)
    app.include_router(refund_router)
    app.include_router(ticket_router)
    app.include_router(approval_router)
    app.include_router(dashboard_router)
    return app


app = create_app()
