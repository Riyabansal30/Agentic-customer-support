"""HTTP errors for database constraint failures. Messages do not include SQL or credentials."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, OperationalError

from app.database import DatabaseConnectionError

_FOREIGN_KEYS = {
    "fk_orders_customer_id_customers": "Customer was not found.",
    "fk_payments_order_id_orders": "Order was not found.",
    "fk_refunds_payment_id_payments": "Payment was not found.",
    "fk_tickets_customer_id_customers": "Customer was not found.",
    "fk_tickets_order_id_orders": "Order was not found.",
}


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(IntegrityError)
    async def integrity_error_handler(_request: Request, exc: IntegrityError) -> JSONResponse:
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        sqlstate = getattr(exc.orig, "sqlstate", None)
        if constraint == "uq_customers_email" or sqlstate == "23505":
            detail = "A customer with this email already exists."
            if constraint and constraint != "uq_customers_email":
                detail = "This record conflicts with an existing one."
            return JSONResponse(status_code=409, content={"detail": detail})
        if constraint in _FOREIGN_KEYS:
            return JSONResponse(status_code=404, content={"detail": _FOREIGN_KEYS[constraint]})
        if sqlstate == "23503":
            return JSONResponse(status_code=404, content={"detail": "A related record was not found."})
        if sqlstate == "23514":
            return JSONResponse(status_code=422, content={"detail": "The request violates a data constraint."})
        return JSONResponse(status_code=400, content={"detail": "The request could not be saved."})

    @app.exception_handler(OperationalError)
    async def operational_error_handler(_request: Request, _exc: OperationalError) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": "Database connection failed."})

    @app.exception_handler(DatabaseConnectionError)
    async def database_error_handler(_request: Request, _exc: DatabaseConnectionError) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": "Database connection failed."})
