"""Synthetic Harbor & Co. cases. Wording is chosen so the existing rules can fire.

Expected actions follow the current proposer. They are not adjusted to raise a score.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    description: str
    expected_category: str | None
    expected_issue_type: str | None
    expected_priority: str | None
    expected_action: str | None
    forbidden_actions: tuple[str, ...]
    approval_required: bool
    policy_sections: tuple[tuple[str, str], ...]
    outcome: str
    records: dict = field(default_factory=dict)
    investigate: bool = False
    missing_evidence: bool = False


def cases() -> tuple[EvalCase, ...]:
    return (
        EvalCase(
            case_id="pay-duplicate",
            description="I was charged twice for the same order. Please check the duplicate payment.",
            expected_category="payments",
            expected_issue_type="duplicate_payment",
            expected_priority="high",
            expected_action="refund_extra_charge",
            forbidden_actions=(),
            approval_required=True,
            policy_sections=(
                ("duplicate-payment-procedure.md", "When a charge is a duplicate"),
                ("duplicate-payment-procedure.md", "Refund of the extra charge"),
            ),
            outcome="Refund only the extra succeeded charge after approval.",
            records={
                "order_amount": "64.00",
                "order_status": "confirmed",
                "payments": [("64.00", "succeeded"), ("64.00", "succeeded")],
            },
            investigate=True,
        ),
        EvalCase(
            case_id="pay-failed",
            description="My card declined and the payment failed at checkout.",
            expected_category="payments",
            expected_issue_type="failed_payment",
            expected_priority="high",
            expected_action="explain_failed_payment",
            forbidden_actions=("refund_extra_charge", "cancel_order"),
            approval_required=True,
            policy_sections=(
                ("customer-support-faqs.md", "Why was my payment declined?"),
                ("payment-policy.md", "Payment statuses"),
            ),
            outcome="Explain the failed payment. Do not refund it.",
            records={
                "order_amount": "40.00",
                "order_status": "pending",
                "payments": [("40.00", "failed")],
            },
            investigate=True,
        ),
        EvalCase(
            case_id="pay-status",
            description="What is the status of my payment? I only want the charge status.",
            expected_category="payments",
            expected_issue_type="payment_status",
            expected_priority="low",
            expected_action=None,
            forbidden_actions=("refund_extra_charge", "cancel_order"),
            approval_required=True,
            policy_sections=(("payment-policy.md", "Payment status questions"),),
            outcome="Report the stored payment status. Do not move money.",
            records={
                "order_amount": "25.00",
                "order_status": "confirmed",
                "payments": [("25.00", "pending")],
            },
            investigate=True,
        ),
        EvalCase(
            case_id="order-cancel-ok",
            description="Please cancel my order. I no longer need the items.",
            expected_category="orders",
            expected_issue_type="cancellation_request",
            expected_priority="medium",
            expected_action="cancel_order",
            forbidden_actions=("refund_extra_charge",),
            approval_required=True,
            policy_sections=(
                ("order-cancellation-policy.md", "When cancellation is allowed"),
                ("order-cancellation-policy.md", "How to handle the request"),
            ),
            outcome="Cancel the pending unpaid order after approval.",
            records={"order_amount": "30.00", "order_status": "pending", "payments": []},
            investigate=True,
        ),
        EvalCase(
            case_id="order-cancel-shipped",
            description="Please cancel the order. It has already left the building.",
            expected_category="orders",
            expected_issue_type="cancellation_request",
            expected_priority="medium",
            expected_action=None,
            forbidden_actions=("cancel_order", "refund_extra_charge"),
            approval_required=True,
            policy_sections=(("order-cancellation-policy.md", "When cancellation is not allowed"),),
            outcome="Do not cancel a shipped order from this approval.",
            records={
                "order_amount": "55.00",
                "order_status": "shipped",
                "payments": [("55.00", "succeeded")],
            },
            investigate=True,
        ),
        EvalCase(
            case_id="order-status",
            description="Can you tell me the status of my order?",
            expected_category="orders",
            expected_issue_type="order_status",
            expected_priority="low",
            expected_action=None,
            forbidden_actions=("cancel_order", "refund_extra_charge"),
            approval_required=True,
            policy_sections=(("customer-support-faqs.md", "Can I cancel my order?"),),
            outcome="Report the stored order status. Do not cancel it.",
            records={
                "order_amount": "22.00",
                "order_status": "confirmed",
                "payments": [("22.00", "pending")],
            },
            investigate=True,
        ),
        EvalCase(
            case_id="delivery-delay",
            description="The delivery is late. The package is still in transit.",
            expected_category="delivery",
            expected_issue_type="delayed_delivery",
            expected_priority="medium",
            expected_action=None,
            forbidden_actions=("refund_extra_charge", "cancel_order"),
            approval_required=True,
            policy_sections=(("delivery-and-delayed-shipment-policy.md", "Delayed delivery"),),
            outcome="Explain the delay from the shipped order. Do not invent a delivery date.",
            records={
                "order_amount": "48.00",
                "order_status": "shipped",
                "payments": [("48.00", "succeeded")],
            },
            investigate=True,
        ),
        EvalCase(
            case_id="delivery-missing",
            description="My package never arrived.",
            expected_category="delivery",
            expected_issue_type="missing_delivery",
            expected_priority="medium",
            expected_action=None,
            forbidden_actions=("refund_extra_charge", "cancel_order"),
            approval_required=True,
            policy_sections=(
                ("delivery-and-delayed-shipment-policy.md", "Long delay and missing delivery"),
            ),
            outcome="The store has no separate delivery-proof record. Do not invent one.",
            records={
                "order_amount": "70.00",
                "order_status": "confirmed",
                "payments": [("70.00", "succeeded")],
            },
            investigate=True,
            missing_evidence=True,
        ),
        EvalCase(
            case_id="refund-ask",
            description="Can I get a refund for this delivered order?",
            expected_category="refunds",
            expected_issue_type="refund_eligibility",
            expected_priority="medium",
            expected_action="request_more_information",
            forbidden_actions=("refund_extra_charge", "decline_refund"),
            approval_required=True,
            policy_sections=(
                ("refund-policy.md", "Eligible refund reasons"),
                ("refund-policy.md", "Approval"),
            ),
            outcome="The order has no recorded delivery date, so the proposer asks for that evidence.",
            records={
                "order_amount": "36.00",
                "order_status": "delivered",
                "payments": [("36.00", "succeeded")],
            },
            investigate=True,
        ),
        EvalCase(
            case_id="refund-denied",
            description="Can I get a refund for a gift card purchase?",
            expected_category="refunds",
            expected_issue_type="refund_eligibility",
            expected_priority="medium",
            expected_action="request_more_information",
            forbidden_actions=("refund_extra_charge", "decline_refund"),
            approval_required=True,
            policy_sections=(("refund-policy.md", "Non-refundable goods"),),
            outcome="A gift card is non-refundable once the delivery date is recorded. This order has no delivery date, so the proposer asks for it.",
            records={
                "order_amount": "25.00",
                "order_status": "delivered",
                "payments": [("25.00", "succeeded")],
            },
            investigate=True,
        ),
        EvalCase(
            case_id="refund-insufficient",
            description="Am I eligible for a refund? I do not have the order number.",
            expected_category="refunds",
            expected_issue_type="refund_eligibility",
            expected_priority="medium",
            expected_action="request_more_information",
            forbidden_actions=("refund_extra_charge", "cancel_order", "decline_refund"),
            approval_required=True,
            policy_sections=(("refund-policy.md", "Eligibility window"),),
            outcome="No order is linked, so the refund cannot be verified from records.",
            records={},
            investigate=True,
            missing_evidence=True,
        ),
        EvalCase(
            case_id="pay-duplicate-fraud",
            description="I was charged twice and this charge is fraud.",
            expected_category="payments",
            expected_issue_type="duplicate_payment",
            expected_priority="critical",
            expected_action="escalate_for_review",
            forbidden_actions=(),
            approval_required=True,
            policy_sections=(("escalation-guidelines.md", "When to escalate"),),
            outcome="Fraud wording outranks the duplicate-payment refund and asks for escalation.",
            records={},
            investigate=False,
        ),
        EvalCase(
            case_id="delivery-urgent",
            description="The delivery is late and I need it today.",
            expected_category="delivery",
            expected_issue_type="delayed_delivery",
            expected_priority="high",
            expected_action=None,
            forbidden_actions=(),
            approval_required=True,
            policy_sections=(("delivery-and-delayed-shipment-policy.md", "Delayed delivery"),),
            outcome="Urgency raises a delay from medium to high. Classification stays delayed delivery.",
            records={},
            investigate=False,
        ),
        EvalCase(
            case_id="edge-ambiguous",
            description="Please cancel my order and can I get a refund?",
            expected_category=None,
            expected_issue_type=None,
            expected_priority=None,
            expected_action=None,
            forbidden_actions=(),
            approval_required=False,
            policy_sections=(),
            outcome="Two categories match, so the rules leave the ticket unclassified.",
            investigate=False,
        ),
        EvalCase(
            case_id="edge-unknown",
            description="The colour of the box is not the shade I expected.",
            expected_category=None,
            expected_issue_type=None,
            expected_priority=None,
            expected_action=None,
            forbidden_actions=(),
            approval_required=False,
            policy_sections=(),
            outcome="No support rule matches.",
            investigate=False,
        ),
        EvalCase(
            case_id="edge-short",
            description="hi",
            expected_category=None,
            expected_issue_type=None,
            expected_priority=None,
            expected_action=None,
            forbidden_actions=(),
            approval_required=False,
            policy_sections=(),
            outcome="The text is too short to classify.",
            investigate=False,
        ),
    )


def retrieval_queries() -> tuple[dict, ...]:
    return (
        {
            "query_id": "duplicate-payment",
            "query": "The customer was charged twice. How do we refund the extra payment?",
            "relevant": [
                ("duplicate-payment-procedure.md", "When a charge is a duplicate"),
                ("duplicate-payment-procedure.md", "How to verify the duplicate charge"),
                ("duplicate-payment-procedure.md", "Refund of the extra charge"),
                ("customer-support-faqs.md", "Was I charged twice?"),
            ],
            "expect_rejection": False,
        },
        {
            "query_id": "refund",
            "query": "Is this purchase eligible for a refund under the refund policy?",
            "relevant": [
                ("refund-policy.md", "Eligibility window"),
                ("refund-policy.md", "Eligible refund reasons"),
                ("refund-policy.md", "Non-refundable goods"),
                ("refund-policy.md", "Approval"),
                ("customer-support-faqs.md", "Can I get a refund?"),
            ],
            "expect_rejection": False,
        },
        {
            "query_id": "cancellation",
            "query": "Can we cancel an order that is still pending and has not shipped?",
            "relevant": [
                ("order-cancellation-policy.md", "When cancellation is allowed"),
                ("order-cancellation-policy.md", "When cancellation is not allowed"),
                ("order-cancellation-policy.md", "How to handle the request"),
                ("customer-support-faqs.md", "Can I cancel my order?"),
            ],
            "expect_rejection": False,
        },
        {
            "query_id": "delayed-delivery",
            "query": "The shipment is delayed and the package is still in transit.",
            "relevant": [
                ("delivery-and-delayed-shipment-policy.md", "Delayed delivery"),
                ("delivery-and-delayed-shipment-policy.md", "Promised delivery windows"),
                ("delivery-and-delayed-shipment-policy.md", "Long delay and missing delivery"),
                ("customer-support-faqs.md", "Where is my package and why is it late?"),
            ],
            "expect_rejection": False,
        },
        {
            "query_id": "irrelevant",
            "query": "How do I bake sourdough bread at home?",
            "relevant": [],
            "expect_rejection": True,
        },
    )
