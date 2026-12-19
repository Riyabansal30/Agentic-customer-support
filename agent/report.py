"""Structured investigation report.

Gemini fills the narrative. Record ids, policy citations, category, priority,
and the later approval outcome are taken from the system, then validated.
"""

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class RecommendedAction(str, Enum):
    REFUND_EXTRA_CHARGE = "refund_extra_charge"
    DECLINE_REFUND = "decline_refund"
    EXPLAIN_FAILED_PAYMENT = "explain_failed_payment"
    OFFER_DELAY_OPTIONS = "offer_delay_options"
    ESCALATE_FOR_REVIEW = "escalate_for_review"
    REQUEST_MORE_INFORMATION = "request_more_information"
    NO_ACTION = "no_action"


class Confidence(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ClaimKind(str, Enum):
    CONFIRMED = "confirmed"
    POLICY = "policy"
    INTERPRETATION = "interpretation"


class Finding(BaseModel):
    model_config = ConfigDict(extra="ignore")

    statement: str
    kind: ClaimKind = ClaimKind.INTERPRETATION
    source: str = Field(description="ticket:1, payment:4, policy:chunk-id, or analysis.")
    sources: list[str] = Field(default_factory=list)


class PolicyReference(BaseModel):
    model_config = ConfigDict(extra="ignore")

    source_document: str
    section_title: str
    chunk_id: str


class InvestigationReport(BaseModel):
    """Fields Gemini is asked to produce. System fields are added after validation."""

    ticket_id: int
    issue_summary: str
    findings: list[Finding]
    root_cause: str = Field(description="An interpretation of the cause. Do not present it as a stored record.")
    supporting_evidence: list[Finding]
    policy_references: list[PolicyReference]
    recommended_action: RecommendedAction
    explanation: str
    confidence: Confidence
    missing_information: list[str] = Field(default_factory=list)
    unresolved_concerns: list[str] = Field(default_factory=list)


class ApprovalReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    approval_id: int | None = None
    status: str
    proposed_action: str | None = None
    action_parameters: dict = Field(default_factory=dict)
    reviewer: str | None = None
    decided_at: str | None = None


class ExecutionReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    executed: bool = False
    action: str | None = None
    result: str | None = None
    refund_id: int | None = None
    order_id: int | None = None


class VerificationReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    verified: bool | None = None
    detail: str | None = None


class InvestigationBody(BaseModel):
    """The investigation as it stood when the action was proposed."""

    model_config = ConfigDict(extra="ignore")

    issue_summary: str
    findings: list[Finding]
    root_cause: str
    root_cause_kind: ClaimKind = ClaimKind.INTERPRETATION
    supporting_evidence: list[Finding]
    policy_references: list[PolicyReference]
    recommended_action: str
    action_parameters: dict = Field(default_factory=dict)
    explanation: str
    confidence: Confidence
    missing_information: list[str] = Field(default_factory=list)
    unresolved_concerns: list[str] = Field(default_factory=list)


class CaseReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    ticket_id: int
    issue_summary: str
    category: str | None = None
    priority: str | None = None
    investigation_status: str
    findings: list[Finding]
    root_cause: str
    root_cause_kind: ClaimKind = ClaimKind.INTERPRETATION
    supporting_evidence: list[Finding]
    policy_references: list[PolicyReference]
    retrieved_policies: list[PolicyReference] = Field(default_factory=list)
    recommended_action: str
    action_parameters: dict = Field(default_factory=dict)
    explanation: str
    confidence: Confidence
    missing_information: list[str] = Field(default_factory=list)
    unresolved_concerns: list[str] = Field(default_factory=list)
    approval_required: bool = True
    human_approval_status: str = "pending"
    approval: ApprovalReport | None = None
    execution: ExecutionReport | None = None
    verification: VerificationReport | None = None
    final_ticket_status: str | None = None
    executed: bool = False
    inconclusive: bool = False
    customer_response: str | None = None
    original_investigation: InvestigationBody | None = None


_POLICY_TERMS = {
    "refund_extra_charge": ("refund",),
    "decline_refund": ("refund",),
    "explain_failed_payment": ("fail",),
    "offer_delay_options": ("delay",),
    "escalate_for_review": ("escalat",),
    "cancel_order": ("cancel",),
    "cancel_order_and_refund": ("cancel", "refund"),
}


def ground_model_report(report: InvestigationReport, evidence: dict, policies: list[dict]) -> tuple[dict, list[str]]:
    """Drop invented citations and add facts taken from the records that were read."""
    problems: list[str] = []
    allowed_sources = set(evidence.get("sources") or [])
    allowed_chunks = {item["chunk_id"]: item for item in policies}
    ticket = evidence.get("ticket") or {}
    ticket_id = int(ticket.get("ticket_id") or report.ticket_id)
    if report.ticket_id != ticket_id:
        problems.append("corrected the ticket id to the ticket that was investigated")

    model_findings = []
    for item in report.findings:
        kept, problem = _keep_finding(item, allowed_sources, allowed_chunks)
        if problem:
            problems.append(problem)
        if kept is not None:
            model_findings.append(kept)
    findings = [_dump(item) for item in _record_findings(evidence)] + [_dump(item) for item in model_findings]

    support = []
    for item in report.supporting_evidence:
        kept, problem = _keep_finding(item, allowed_sources, allowed_chunks)
        if problem:
            problems.append(problem)
        if kept is not None and kept.kind is ClaimKind.CONFIRMED and kept.source in allowed_sources:
            support.append(kept)
    support = _merge_findings(_record_findings(evidence), support)

    references = []
    for item in report.policy_references:
        known = allowed_chunks.get(item.chunk_id)
        if known is None:
            problems.append(f"removed policy citation {item.chunk_id}")
            continue
        references.append(_policy_dump(known))

    missing = _unique(
        [gap.get("detail") for gap in evidence.get("gaps") or [] if gap.get("detail")]
        + list(report.missing_information)
    )
    concerns = _unique(
        [item.get("detail") for item in evidence.get("conflicts") or [] if item.get("detail")]
        + list(report.unresolved_concerns)
    )
    if any(problem.startswith("removed ") for problem in problems):
        missing.append("Citations that were not in the supplied records or policy excerpts were removed.")

    action = _guard_action(report.recommended_action, evidence)
    if action != report.recommended_action.value:
        missing.append(
            f"The recommendation was changed from {report.recommended_action.value} to {action} "
            "because the payment records do not support the original action."
        )
    if action in _POLICY_TERMS and not _matching_policies(action, policies):
        problems.append(f"unsupported {action} recommendation")

    confidence = report.confidence
    if (evidence.get("gaps") or evidence.get("conflicts")) and confidence is Confidence.HIGH:
        confidence = Confidence.MEDIUM
        problems.append("corrected high confidence because records are missing or conflicting")

    payload = {
        "ticket_id": ticket_id,
        "issue_summary": report.issue_summary.strip() or "The ticket was investigated from the stored records.",
        "category": ticket.get("category"),
        "priority": ticket.get("priority"),
        "investigation_status": "awaiting_approval",
        "findings": findings,
        "root_cause": report.root_cause.strip() or "The records do not establish a single cause.",
        "root_cause_kind": ClaimKind.INTERPRETATION.value,
        "supporting_evidence": [_dump(item) for item in support],
        "policy_references": references,
        "retrieved_policies": [_policy_dump(item) for item in policies],
        "recommended_action": action,
        "action_parameters": {},
        "explanation": report.explanation,
        "confidence": confidence.value,
        "missing_information": missing,
        "unresolved_concerns": concerns,
        "approval_required": True,
        "human_approval_status": "pending",
        "executed": False,
        "inconclusive": False,
    }
    return payload, problems


def downgrade_report(report: dict, problems: list[str]) -> dict:
    """Replace an ungrounded model narrative with an inconclusive report."""
    updated = dict(report)
    allowed = {item["source"] for item in updated.get("supporting_evidence") or []}
    cited = {item["chunk_id"] for item in updated.get("policy_references") or []}
    kept = []
    for item in updated.get("findings") or []:
        kind = item.get("kind")
        source = item.get("source")
        if kind == ClaimKind.CONFIRMED.value and source not in allowed:
            continue
        if kind == ClaimKind.POLICY.value and str(source).removeprefix("policy:") not in cited:
            continue
        if kind == ClaimKind.INTERPRETATION.value and source not in allowed and source != "analysis":
            continue
        kept.append(item)
    notes = list(updated.get("missing_information") or [])
    notes.append("The report was downgraded to an inconclusive result.")
    updated.update(
        {
            "inconclusive": True,
            "investigation_status": "inconclusive",
            "confidence": Confidence.LOW.value,
            "issue_summary": "The investigation is inconclusive because the model cited evidence that was not supplied.",
            "root_cause": "No model conclusion was accepted. Confirmed findings are limited to stored records.",
            "root_cause_kind": ClaimKind.INTERPRETATION.value,
            "explanation": "Unsupported citations were removed. " + " ".join(problems),
            "findings": kept,
            "missing_information": _unique(notes),
        }
    )
    return updated


def apply_proposal(report: dict, proposal: dict, policies: list[dict], evidence: dict) -> tuple[dict, dict]:
    """Attach the exact action that will be sent for approval."""
    updated = dict(report)
    action = proposal["action"]
    parameters = dict(proposal["parameters"])
    matched = _matching_policies(action, policies)
    ticket = evidence.get("ticket") or {}
    unclassified = ticket.get("issue_type") == "unclassified" or (
        "category" in ticket and not ticket.get("category")
    )
    keep_unclassified_escalation = unclassified and action == "escalate_for_review"
    if action in _POLICY_TERMS and not matched and not keep_unclassified_escalation:
        ticket_id = ticket.get("ticket_id")
        action = RecommendedAction.REQUEST_MORE_INFORMATION.value
        parameters = {
            "message": (
                f"Ticket {ticket_id}: request more information is waiting for specialist approval. "
                "This response is recorded internally and is not sent externally."
            )
        }
        notes = list(updated.get("missing_information") or [])
        notes.append("No retrieved policy section supports the original recommendation.")
        updated["missing_information"] = _unique(notes)
        updated["inconclusive"] = True
        updated["investigation_status"] = "inconclusive"
        updated["confidence"] = Confidence.LOW.value
        proposal = {"action": action, "parameters": parameters}
    else:
        cited = {item["chunk_id"] for item in updated.get("policy_references") or []}
        references = list(updated.get("policy_references") or [])
        for item in matched:
            if item["chunk_id"] not in cited:
                references.append(_policy_dump(item))
        updated["policy_references"] = references
    if action == "cancel_order_and_refund":
        updated["missing_information"] = [
            note
            for note in updated.get("missing_information") or []
            if not (
                "recommendation was changed from refund_extra_charge"
                in str(note).lower()
            )
        ]
    previous = updated.get("recommended_action")
    if action == "cancel_order_and_refund" and previous != action:
        updated["explanation"] = (
            "The stored records show one succeeded payment for the full order amount "
            "on an order that has not shipped. cancel_order_and_refund is the action proposed for approval. "
            + (updated.get("explanation") or "")
        ).strip()
    updated["recommended_action"] = action
    updated["action_parameters"] = parameters
    updated["approval_required"] = True
    updated["human_approval_status"] = "pending"
    if "original_investigation" not in updated:
        updated["original_investigation"] = _body(updated)
    return updated, proposal


def attach_approval(report: dict, approval: dict | None) -> dict:
    """Record the approval row without changing the investigation findings."""
    updated = dict(report)
    if approval is None:
        updated["human_approval_status"] = updated.get("human_approval_status") or "pending"
        return updated
    updated["approval"] = approval
    updated["human_approval_status"] = approval["status"]
    updated["recommended_action"] = approval.get("proposed_action") or updated.get("recommended_action")
    updated["action_parameters"] = approval.get("action_parameters") or updated.get("action_parameters") or {}
    return updated


def apply_terminal_outcome(report: dict, outcome: dict, approval: dict | None, ticket_status: str) -> dict:
    """Append the decision, execution, and verification to the original investigation."""
    updated = attach_approval(report, approval)
    if "original_investigation" not in updated:
        updated["original_investigation"] = _body(updated)
    verified = bool(outcome.get("verified"))
    executed = bool(outcome.get("executed"))
    updated["executed"] = executed and verified
    updated["execution"] = {
        "executed": executed,
        "action": outcome.get("action"),
        "result": outcome.get("detail"),
        "refund_id": outcome.get("refund_id"),
        "order_id": outcome.get("order_id"),
    }
    updated["verification"] = {
        "verified": outcome.get("verified"),
        "detail": outcome.get("detail"),
    }
    updated["final_ticket_status"] = ticket_status
    if ticket_status == "approval_rejected":
        updated["investigation_status"] = "approval_rejected"
    elif ticket_status == "execution_failed":
        updated["investigation_status"] = "execution_failed"
    else:
        updated["investigation_status"] = "completed"
    if outcome.get("message"):
        updated["customer_response"] = outcome["message"]
    return updated


def parse_case_report(payload: dict | None) -> CaseReport | None:
    """Validate a stored report. Incomplete failure payloads are not case reports."""
    if not isinstance(payload, dict) or "ticket_id" not in payload or "issue_summary" not in payload:
        return None
    data = dict(payload)
    data.setdefault("investigation_status", "awaiting_approval")
    data.setdefault("root_cause", "")
    data.setdefault("explanation", "")
    data.setdefault("confidence", Confidence.LOW.value)
    data.setdefault("recommended_action", RecommendedAction.REQUEST_MORE_INFORMATION.value)
    data.setdefault("findings", [])
    data.setdefault("supporting_evidence", [])
    data.setdefault("policy_references", [])
    return CaseReport.model_validate(data)


def needs_regeneration(problems: list[str]) -> bool:
    return any(problem.startswith("removed ") or problem.startswith("unsupported ") for problem in problems)


def _keep_finding(item: Finding, allowed_sources: set[str], allowed_chunks: dict) -> tuple[Finding | None, str | None]:
    if item.kind is ClaimKind.CONFIRMED:
        sources = [source for source in [item.source, *item.sources] if source in allowed_sources]
        if item.source not in allowed_sources:
            return None, f"removed finding citation {item.source}"
        return item.model_copy(update={"sources": sources}), None
    if item.kind is ClaimKind.POLICY:
        chunk_id = item.source.removeprefix("policy:")
        if chunk_id not in allowed_chunks:
            return None, f"removed finding citation {item.source}"
        return item.model_copy(update={"source": f"policy:{chunk_id}"}), None
    if item.source in allowed_sources or item.source == "analysis":
        return item, None
    return item.model_copy(update={"source": "analysis", "sources": []}), f"removed finding citation {item.source}"


def _record_findings(evidence: dict) -> list[Finding]:
    findings: list[Finding] = []
    ticket = evidence.get("ticket") or {}
    if ticket:
        source = f"ticket:{ticket['ticket_id']}"
        findings.append(
            Finding(
                statement=(
                    f"Ticket {ticket['ticket_id']} has category {ticket.get('category')}, "
                    f"priority {ticket.get('priority')}, and issue type {ticket.get('issue_type')}."
                ),
                kind=ClaimKind.CONFIRMED,
                source=source,
            )
        )
        findings.append(
            Finding(
                statement=f"The ticket description says: {ticket.get('issue_description')}",
                kind=ClaimKind.CONFIRMED,
                source=source,
            )
        )
    customer = evidence.get("customer")
    if customer:
        findings.append(
            Finding(
                statement=f"Customer {customer['customer_id']} is {customer.get('name')}.",
                kind=ClaimKind.CONFIRMED,
                source=f"customer:{customer['customer_id']}",
            )
        )
    order = evidence.get("order") or {}
    if order and not order.get("withheld") and order.get("order_id") is not None:
        findings.append(
            Finding(
                statement=(
                    f"Order {order['order_id']} is {order.get('order_status')} "
                    f"for {order.get('order_amount')}."
                ),
                kind=ClaimKind.CONFIRMED,
                source=f"order:{order['order_id']}",
            )
        )
    for payment in evidence.get("payments") or []:
        findings.append(
            Finding(
                statement=(
                    f"Payment {payment['payment_id']} is {payment.get('payment_status')} "
                    f"for {payment.get('amount')}."
                ),
                kind=ClaimKind.CONFIRMED,
                source=f"payment:{payment['payment_id']}",
            )
        )
    for refund in evidence.get("refunds") or []:
        findings.append(
            Finding(
                statement=(
                    f"Refund {refund['refund_id']} is {refund.get('refund_status')} "
                    f"for {refund.get('amount')}."
                ),
                kind=ClaimKind.CONFIRMED,
                source=f"refund:{refund['refund_id']}",
            )
        )
    for conflict in evidence.get("conflicts") or []:
        sources = [source for source in conflict.get("sources") or [] if isinstance(source, str)]
        if not sources:
            continue
        findings.append(
            Finding(
                statement=conflict.get("detail") or "The records conflict.",
                kind=ClaimKind.CONFIRMED,
                source=sources[0],
                sources=sources,
            )
        )
    return findings


def _merge_findings(system_findings: list[Finding], model_findings: list[Finding]) -> list[Finding]:
    seen = {(item.source, item.statement) for item in system_findings}
    merged = list(system_findings)
    for item in model_findings:
        key = (item.source, item.statement)
        if key not in seen:
            merged.append(item)
            seen.add(key)
    return merged


def _guard_action(action: RecommendedAction, evidence: dict) -> str:
    payments = evidence.get("payments") or []
    succeeded = [row for row in payments if row.get("payment_status") == "succeeded"]
    failed = [row for row in payments if row.get("payment_status") == "failed"]
    if action is RecommendedAction.REFUND_EXTRA_CHARGE and len(succeeded) < 2:
        if failed and not succeeded:
            return RecommendedAction.EXPLAIN_FAILED_PAYMENT.value
        return RecommendedAction.REQUEST_MORE_INFORMATION.value
    return action.value


def _matching_policies(action: str, policies: list[dict]) -> list[dict]:
    terms = _POLICY_TERMS.get(action)
    if not terms:
        return []
    matched = []
    for item in policies:
        text = f"{item.get('section_title', '')} {item.get('text', '')}".casefold()
        if all(term in text for term in terms):
            matched.append(item)
    return matched


def _policy_dump(item: dict) -> dict:
    return {
        "source_document": item["source_document"],
        "section_title": item["section_title"],
        "chunk_id": item["chunk_id"],
    }


def _dump(item: Finding) -> dict:
    return item.model_dump(mode="json")


def _body(report: dict) -> dict:
    return {
        "issue_summary": report.get("issue_summary"),
        "findings": report.get("findings") or [],
        "root_cause": report.get("root_cause"),
        "root_cause_kind": report.get("root_cause_kind") or ClaimKind.INTERPRETATION.value,
        "supporting_evidence": report.get("supporting_evidence") or [],
        "policy_references": report.get("policy_references") or [],
        "recommended_action": report.get("recommended_action"),
        "action_parameters": report.get("action_parameters") or {},
        "explanation": report.get("explanation"),
        "confidence": report.get("confidence"),
        "missing_information": report.get("missing_information") or [],
        "unresolved_concerns": report.get("unresolved_concerns") or [],
    }


def _unique(items: list) -> list[str]:
    seen = set()
    result = []
    for item in items:
        if not item or item in seen:
            continue
        seen.add(item)
        result.append(str(item))
    return result
