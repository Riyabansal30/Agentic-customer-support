"""Assign ticket priority from the classified issue and the customer's wording.

This stays separate from classification. It does not choose a category.
"""

import re

from app.models.enums import TicketPriority

_CRITICAL_PHRASES = (
    "fraud",
    "fraudulent",
    "unauthorized",
    "unauthorised",
    "stolen card",
    "card stolen",
    "identity theft",
    "chargeback",
    "lawyer",
    "legal action",
    "all my money",
    "entire balance",
    "emergency",
)

_URGENCY_PHRASES = (
    "urgent",
    "asap",
    "immediately",
    "right now",
    "today",
    "medicine",
    "medication",
    "perishable",
    "wedding",
    "cannot wait",
    "can't wait",
)

_HIGH_ISSUE_TYPES = {"duplicate_payment", "failed_payment"}
_CONTEXT_ISSUE_TYPES = {"missing_delivery", "delayed_delivery", "cancellation_request", "refund_eligibility"}
_STATUS_ISSUE_TYPES = {"payment_status", "order_status", "refund_status"}


def _contains_any(text: str, phrases: tuple[str, ...]) -> bool:
    return any(re.search(rf"\b{re.escape(phrase)}\b", text) for phrase in phrases)


def assign_priority(*, issue_type: str, description: str) -> TicketPriority:
    text = re.sub(r"\s+", " ", description.casefold()).strip()
    if _contains_any(text, _CRITICAL_PHRASES):
        return TicketPriority.CRITICAL
    urgent = _contains_any(text, _URGENCY_PHRASES)
    if issue_type in _HIGH_ISSUE_TYPES:
        return TicketPriority.HIGH
    if issue_type in _CONTEXT_ISSUE_TYPES:
        return TicketPriority.HIGH if urgent else TicketPriority.MEDIUM
    if issue_type in _STATUS_ISSUE_TYPES:
        return TicketPriority.LOW
    return TicketPriority.MEDIUM
