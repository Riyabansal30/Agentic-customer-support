"""Controlled values stored as strings with database check constraints."""

from enum import Enum


class TicketCategory(str, Enum):
    PAYMENTS = "payments"
    ORDERS = "orders"
    DELIVERY = "delivery"
    REFUNDS = "refunds"


class TicketStatus(str, Enum):
    NEW = "new"
    CLASSIFIED = "classified"
    SCHEDULED = "scheduled"
    INVESTIGATING = "investigating"
    INVESTIGATION_FAILED = "investigation_failed"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVAL_REJECTED = "approval_rejected"
    EXECUTING = "executing"
    EXECUTION_FAILED = "execution_failed"
    RETRY_SCHEDULED = "retry_scheduled"
    RESOLVED = "resolved"
    ESCALATED = "escalated"


class TicketPriority(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class TicketSource(str, Enum):
    AUTONOMOUS = "autonomous"
    MANUAL = "manual"


class OrderStatus(str, Enum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"


class PaymentStatus(str, Enum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    PARTIALLY_REFUNDED = "partially_refunded"
    REFUNDED = "refunded"


class RefundStatus(str, Enum):
    REQUESTED = "requested"
    PROCESSED = "processed"
    FAILED = "failed"


class ApprovalDecision(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ActionExecutionStatus(str, Enum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class InvestigationStatus(str, Enum):
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"
