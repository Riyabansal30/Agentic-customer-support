"""Request and response models for the support API."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent.report import CaseReport

from app.models.enums import (
    ApprovalDecision,
    InvestigationStatus,
    OrderStatus,
    PaymentStatus,
    RefundStatus,
    TicketCategory,
    TicketPriority,
    TicketSource,
    TicketStatus,
)


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValueError("Timestamp must include a timezone.")
    return value


class CustomerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

    @field_validator("name", "email")
    @classmethod
    def strip_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Must not be blank.")
        return cleaned

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.lower()


class CustomerRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    customer_id: int
    name: str
    email: str
    created_at: datetime


class OrderCreate(BaseModel):
    customer_id: int = Field(gt=0)
    order_amount: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    order_status: OrderStatus
    order_date: datetime
    delivery_date: datetime | None = None

    @field_validator("order_date")
    @classmethod
    def aware_order_date(cls, value: datetime) -> datetime:
        return _aware(value)


class PaymentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    payment_id: int
    order_id: int
    amount: Decimal
    payment_status: PaymentStatus
    transaction_date: datetime


class OrderRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order_id: int
    customer_id: int
    order_amount: Decimal
    order_status: OrderStatus
    order_date: datetime
    delivery_date: datetime | None
    payments: list[PaymentRead] = []


class PaymentCreate(BaseModel):
    order_id: int = Field(gt=0)
    amount: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    payment_status: PaymentStatus
    transaction_date: datetime

    @field_validator("transaction_date")
    @classmethod
    def aware_transaction_date(cls, value: datetime) -> datetime:
        return _aware(value)


class RefundRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    refund_id: int
    payment_id: int
    amount: Decimal
    refund_status: RefundStatus
    created_at: datetime


class TicketCreate(BaseModel):
    customer_id: int = Field(gt=0)
    order_id: int | None = Field(default=None, gt=0)
    issue_description: str = Field(min_length=1)
    category: TicketCategory | None = None
    issue_type: str | None = Field(default=None, max_length=100)
    priority: TicketPriority | None = None
    status: TicketStatus = TicketStatus.NEW
    source: TicketSource

    @field_validator("issue_description", "issue_type")
    @classmethod
    def strip_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Must not be blank.")
        return cleaned


class TicketRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    ticket_id: int
    customer_id: int
    order_id: int | None
    issue_description: str
    category: TicketCategory | None
    issue_type: str | None
    priority: TicketPriority | None
    status: TicketStatus
    source: TicketSource
    created_at: datetime
    updated_at: datetime


class TicketDetail(TicketRead):
    customer: CustomerRead
    order: OrderRead | None = None
    report: CaseReport | None = None


class TicketPage(BaseModel):
    items: list[TicketRead]
    total: int
    limit: int
    offset: int


class LabelCount(BaseModel):
    label: str
    count: int


class OperationsSummary(BaseModel):
    total_tickets: int
    incoming_tickets: int
    investigating_tickets: int
    pending_approvals: int
    resolved_tickets: int
    escalated_tickets: int
    by_priority: list[LabelCount]
    by_category: list[LabelCount]
    recent_tickets: list[TicketRead]


class ActivityEvent(BaseModel):
    occurred_at: datetime
    ticket_id: int
    kind: str
    summary: str
    detail: str | None = None


class WorkerState(BaseModel):
    paused: bool
    state: str


class ApprovalRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    approval_id: int
    ticket_id: int
    proposed_action: str
    action_parameters: dict
    decision: ApprovalDecision
    reviewer: str | None
    created_at: datetime
    decided_at: datetime | None


class ApprovalDecisionBody(BaseModel):
    reviewer: str = Field(min_length=1, max_length=200)
    proposed_action: str = Field(min_length=1, max_length=64)
    action_parameters: dict

    @field_validator("reviewer", "proposed_action")
    @classmethod
    def strip_decision_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Must not be blank.")
        return cleaned


class InvestigationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    investigation_id: int
    workflow_status: InvestigationStatus
    investigation_result: dict | None
    started_at: datetime
    completed_at: datetime | None


class ApprovalDetail(ApprovalRead):
    ticket: TicketRead
    investigation: InvestigationSummary | None = None
    report: CaseReport | None = None
    supporting_evidence: list = Field(default_factory=list)


class ApprovalDecisionResult(BaseModel):
    approval_id: int
    ticket_id: int
    decision: ApprovalDecision
    ticket_status: TicketStatus
    resumed: bool
