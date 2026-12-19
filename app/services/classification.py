"""Rule-based ticket classification.

A later phase can wrap this with a model suggestion. Business rules decide the
category. A model suggestion must not override a rule, and an uncertain
description must stay unclassified.
"""

import re
from dataclasses import dataclass

from app.models.enums import TicketCategory


@dataclass(frozen=True)
class Classification:
    category: TicketCategory
    issue_type: str


@dataclass(frozen=True)
class _Rule:
    issue_type: str
    category: TicketCategory
    phrases: tuple[str, ...]


# More specific issue types come first. The first match wins inside one category.
_RULES: tuple[_Rule, ...] = (
    _Rule(
        "duplicate_payment",
        TicketCategory.PAYMENTS,
        (
            "charged twice",
            "charged me twice",
            "charged two times",
            "double charged",
            "double charge",
            "duplicate charge",
            "duplicate payment",
            "payment twice",
            "billed twice",
            "two charges",
        ),
    ),
    _Rule(
        "failed_payment",
        TicketCategory.PAYMENTS,
        (
            "payment failed",
            "payment declined",
            "card declined",
            "transaction failed",
            "payment did not go through",
            "payment didn't go through",
            "payment unsuccessful",
            "could not pay",
            "couldn't pay",
            "payment error",
        ),
    ),
    _Rule(
        "payment_status",
        TicketCategory.PAYMENTS,
        (
            "payment status",
            "status of my payment",
            "status of the payment",
            "was i charged",
            "payment pending",
            "where is my payment",
            "charge status",
        ),
    ),
    _Rule(
        "refund_eligibility",
        TicketCategory.REFUNDS,
        (
            "eligible for a refund",
            "eligible for refund",
            "refund eligibility",
            "can i get a refund",
            "could i get a refund",
            "do i qualify for a refund",
            "am i eligible for a refund",
            "entitled to a refund",
            "refund policy",
            "want to return it for a refund",
            "return it for a refund",
            "return my order for a refund",
            "return this order for a refund",
            "return an item for a refund",
            "request a return and refund",
        ),
    ),
    _Rule(
        "refund_status",
        TicketCategory.REFUNDS,
        (
            "refund status",
            "where is my refund",
            "status of my refund",
            "refund not received",
            "have not received my refund",
            "haven't received my refund",
            "when will i get my refund",
            "refund pending",
        ),
    ),
    _Rule(
        "cancellation_request",
        TicketCategory.ORDERS,
        (
            "cancel my order",
            "cancel the order",
            "order cancellation",
            "cancellation request",
            "want to cancel",
            "please cancel",
        ),
    ),
    _Rule(
        "missing_delivery",
        TicketCategory.DELIVERY,
        (
            "never arrived",
            "never received",
            "missing delivery",
            "missing package",
            "package missing",
            "lost package",
            "did not receive",
            "didn't receive",
            "where is my package",
        ),
    ),
    _Rule(
        "delayed_delivery",
        TicketCategory.DELIVERY,
        (
            "delayed delivery",
            "delivery delay",
            "late delivery",
            "delivery is late",
            "taking too long",
            "still in transit",
            "not delivered yet",
            "has not been delivered",
        ),
    ),
    _Rule(
        "order_status",
        TicketCategory.ORDERS,
        (
            "order status",
            "where is my order",
            "status of my order",
            "track my order",
            "tracking status",
            "order update",
        ),
    ),
)


def _normalize(description: str) -> str:
    return re.sub(r"\s+", " ", description.casefold()).strip()


def _contains(text: str, phrase: str) -> bool:
    return re.search(rf"\b{re.escape(phrase)}\b", text) is not None


class RuleBasedClassifier:
    """Classify a description only when the rules agree on one category."""

    def classify(self, description: str) -> Classification | None:
        text = _normalize(description)
        if len(text) < 3:
            return None
        matched = [
            rule for rule in _RULES if any(_contains(text, phrase) for phrase in rule.phrases)
        ]
        refund_status_matches = [
            rule for rule in matched if rule.issue_type == "refund_status"
        ]
        if refund_status_matches:
            matched = refund_status_matches
        categories = {rule.category for rule in matched}
        if len(categories) != 1:
            return None
        chosen = matched[0]
        return Classification(category=chosen.category, issue_type=chosen.issue_type)


def build_classifier() -> RuleBasedClassifier:
    """Return the active classifier. A model can be added behind this in a later phase."""
    return RuleBasedClassifier()
