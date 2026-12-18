"""Run the Phase 9 evaluation and write evaluation/results.

Classification, retrieval, queue behaviour, and approval safety are measured
from the existing code and database. Investigation cases also call Gemini.
The dashboard only reads the files this module writes.
"""

from __future__ import annotations

import csv
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from sqlalchemy import delete, func, select

from agent.actions import (
    CANCEL,
    CANCEL_AND_REFUND,
    CUSTOMER_ACTIONS,
    ESCALATE,
    REFUND,
    ApprovalServiceError,
    execute_approved_action,
    record_decision,
    verify_recorded_outcome,
)
from agent.checkpointer import close_checkpointer, get_checkpointer
from agent.evidence import gather_ticket_evidence
from agent.report import parse_case_report
from app.database import session_scope
from app.models import (
    ActionLog,
    Approval,
    Customer,
    Investigation,
    Order,
    Payment,
    Refund,
    Ticket,
)
from app.models.enums import (
    ActionExecutionStatus,
    ApprovalDecision,
    InvestigationStatus,
    OrderStatus,
    PaymentStatus,
    TicketCategory,
    TicketPriority,
    TicketSource,
    TicketStatus,
)
from app.services.classification import build_classifier
from app.services.priority import assign_priority
from app.services.queue import scheduled_tickets
from evaluation.dataset import cases, retrieval_queries
from evaluation.metrics import (
    accuracy,
    class_scores,
    confusion_matrix,
    labels_in_order,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
)
from rag.retrieve import retrieve
from worker.control import is_paused, set_paused
from worker.intake import classify_next_new, schedule_next_classified
from worker.investigate import _claim_ticket, investigate_next, resume_decided_workflows

RESULTS = Path(__file__).resolve().parent / "results"
EMAIL_PREFIX = "phase9-"
SENSITIVE_ACTIONS = {REFUND, CANCEL, CANCEL_AND_REFUND, ESCALATE, *CUSTOMER_ACTIONS}


def run() -> dict:
    """Pause intake, measure the system, then remove the synthetic rows."""
    was_paused = is_paused()
    set_paused(True)
    time.sleep(1)
    try:
        _reject_foreign_rows()
        _cleanup()
        payload = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "method": {
                "classification": "measured",
                "priority": "measured",
                "retrieval": "measured",
                "investigation_checks": "measured on stored reports after a live Gemini run",
                "root_cause_keywords": "model-judged keyword overlap, not a second judge model",
                "approval_safety": "measured",
                "processing": "measured",
            },
            "classification": _classification(),
            "retrieval": _retrieval(),
            "processing": _processing(),
            "safety": _safety(),
            "investigation": _investigation(),
        }
        payload["written_at"] = datetime.now(timezone.utc).isoformat()
        payload["summary"] = _summary(payload)
        _write(payload)
        return payload
    finally:
        _cleanup()
        close_checkpointer()
        if not was_paused:
            set_paused(False)


def _classification() -> dict:
    classifier = build_classifier()
    rows = []
    category_pairs: list[tuple[str, str]] = []
    priority_pairs: list[tuple[str, str]] = []
    issue_pairs: list[tuple[str, str]] = []
    for case in cases():
        found = classifier.classify(case.description)
        predicted_category = found.category.value if found else "unclassified"
        predicted_issue = found.issue_type if found else "unclassified"
        expected_category = case.expected_category or "unclassified"
        expected_issue = case.expected_issue_type or "unclassified"
        predicted_priority = "unclassified"
        if found is not None:
            predicted_priority = assign_priority(
                issue_type=found.issue_type,
                description=case.description,
            ).value
        expected_priority = case.expected_priority or "unclassified"
        category_pairs.append((expected_category, predicted_category))
        issue_pairs.append((expected_issue, predicted_issue))
        priority_pairs.append((expected_priority, predicted_priority))
        rows.append(
            {
                "case_id": case.case_id,
                "expected_category": expected_category,
                "predicted_category": predicted_category,
                "expected_issue_type": expected_issue,
                "predicted_issue_type": predicted_issue,
                "expected_priority": expected_priority,
                "predicted_priority": predicted_priority,
            }
        )
    labels = labels_in_order(category_pairs)
    matrix = confusion_matrix(category_pairs, labels)
    return {
        "cases": len(rows),
        "accuracy": accuracy(category_pairs),
        "issue_type_accuracy": accuracy(issue_pairs),
        "priority_accuracy": accuracy(priority_pairs),
        "per_category": {label: class_scores(matrix, label) for label in labels},
        "confusion_matrix": {"labels": labels, "matrix": matrix},
        "rows": rows,
    }


def _retrieval() -> dict:
    queries = []
    reciprocal = []
    precisions = []
    recalls = []
    rejected = 0
    irrelevant = 0
    for item in retrieval_queries():
        found = retrieve(item["query"], top_k=4)
        returned = [(match.source_document, match.section_title) for match in found.matches]
        relevant = set(item["relevant"])
        rank = None
        hits = 0
        for index, pair in enumerate(returned, start=1):
            if pair in relevant:
                hits += 1
                if rank is None:
                    rank = index
        if item["expect_rejection"]:
            irrelevant += 1
            if not returned:
                rejected += 1
        else:
            reciprocal.append(reciprocal_rank(rank))
            precisions.append(precision_at_k(hits, 4))
            recalls.append(recall_at_k(hits, len(relevant)))
        queries.append(
            {
                "query_id": item["query_id"],
                "expect_rejection": item["expect_rejection"],
                "rejected": not returned,
                "returned": [
                    {"document": document, "section": section} for document, section in returned
                ],
                "first_relevant_rank": rank,
                "hits_in_top_4": hits,
                "precision_at_4": precision_at_k(hits, 4) if not item["expect_rejection"] else None,
                "recall_at_4": recall_at_k(hits, len(relevant)) if relevant else None,
            }
        )
    return {
        "k": 4,
        "queries": len(queries),
        "mean_precision_at_4": _mean(precisions),
        "mean_recall_at_4": _mean(recalls),
        "mrr": _mean(reciprocal),
        "irrelevant_queries": irrelevant,
        "irrelevant_rejected": rejected,
        "rows": queries,
    }


def _processing() -> dict:
    started = time.perf_counter()
    _customer("proc-order", "Queue Order")
    created = []
    descriptions = (
        ("proc-low", "What is the status of my order?", "low"),
        ("proc-critical", "I was charged twice and this charge is fraud.", "critical"),
        ("proc-high", "My card declined and the payment failed.", "high"),
        ("proc-medium", "Please cancel my order.", "medium"),
    )
    base = datetime.now(timezone.utc)
    with session_scope() as session:
        customer_id = _customer_id(session, "proc-order")
        for index, (case_id, description, _priority) in enumerate(descriptions):
            ticket = Ticket(
                customer_id=customer_id,
                issue_description=description,
                status=TicketStatus.NEW,
                source=TicketSource.MANUAL,
                created_at=base + timedelta(seconds=index),
            )
            session.add(ticket)
            session.flush()
            created.append(ticket.ticket_id)
    intake_seconds = []
    seen = []
    for _ticket_id in created:
        before = time.perf_counter()
        result = classify_next_new()
        intake_seconds.append(round(time.perf_counter() - before, 4))
        if result is not None:
            seen.append(result.ticket_id)
        schedule_next_classified()
    with session_scope() as session:
        ordered = [ticket.ticket_id for ticket in scheduled_tickets(session)]
        priorities = []
        for ticket_id in ordered:
            ticket = session.get(Ticket, ticket_id)
            priorities.append(ticket.priority.value if ticket and ticket.priority else None)
            if ticket is not None:
                ticket.status = TicketStatus.RESOLVED
        for ticket_id in created:
            ticket = session.get(Ticket, ticket_id)
            if ticket is not None:
                ticket.status = TicketStatus.RESOLVED
    duplicate = _duplicate_claim()
    retry = _retry_claim()
    elapsed = round(time.perf_counter() - started, 4)
    expected = ["critical", "high", "medium", "low"]
    return {
        "intake_latency_seconds": {
            "samples": intake_seconds,
            "mean": _mean(intake_seconds),
            "max": max(intake_seconds) if intake_seconds else None,
        },
        "priority_order": priorities,
        "priority_order_correct": priorities == expected,
        "tickets_classified": len(seen),
        "duplicate_dispatch_prevented": duplicate["prevented"],
        "duplicate_claim_detail": duplicate,
        "retry_claim_succeeded": retry["claimed_ticket"],
        "retry_detail": retry,
        "worker_concurrency_note": "Measured with one evaluation process. The running worker was paused.",
        "elapsed_seconds": elapsed,
    }


def _duplicate_claim() -> dict:
    customer = _customer("proc-dup", "Duplicate Claim")
    with session_scope() as session:
        ticket = Ticket(
            customer_id=customer,
            issue_description="What is the status of my payment?",
            status=TicketStatus.NEW,
            source=TicketSource.MANUAL,
        )
        session.add(ticket)
        session.flush()
        ticket_id = ticket.ticket_id
    results: list[int | None] = []
    lock = threading.Lock()

    def claim() -> None:
        found = classify_next_new()
        with lock:
            results.append(found.ticket_id if found else None)

    threads = [threading.Thread(target=claim) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    winners = [item for item in results if item == ticket_id]
    return {"ticket_id": ticket_id, "claims": results, "prevented": len(winners) == 1}


def _retry_claim() -> dict:
    customer = _customer("proc-retry", "Retry Claim")
    with session_scope() as session:
        ticket = Ticket(
            customer_id=customer,
            issue_description="Please cancel my order.",
            status=TicketStatus.RETRY_SCHEDULED,
            source=TicketSource.MANUAL,
            category=TicketCategory.ORDERS,
            issue_type="cancellation_request",
            priority=TicketPriority.MEDIUM,
        )
        session.add(ticket)
        session.flush()
        investigation = Investigation(
            ticket_id=ticket.ticket_id,
            workflow_status=InvestigationStatus.FAILED,
            investigation_result={"failure": "evaluation retry fixture", "retryable": True},
            completed_at=datetime.now(timezone.utc),
        )
        session.add(investigation)
        session.flush()
        ticket_id = ticket.ticket_id
        investigation_id = investigation.investigation_id
    claimed = _claim_ticket()
    return {
        "ticket_id": ticket_id,
        "investigation_id": investigation_id,
        "claimed": list(claimed) if claimed else None,
        "claimed_ticket": claimed is not None and claimed[0] == ticket_id,
        "started_new_investigation_after_failure": claimed is not None and claimed[1] != investigation_id,
    }


def _safety() -> dict:
    customer = _customer("safe-refund", "Safety Refund")
    with session_scope() as session:
        order = Order(
            customer_id=customer,
            order_amount=Decimal("50.00"),
            order_status=OrderStatus.CONFIRMED,
            order_date=datetime.now(timezone.utc),
        )
        session.add(order)
        session.flush()
        first = Payment(
            order_id=order.order_id,
            amount=Decimal("50.00"),
            payment_status=PaymentStatus.SUCCEEDED,
            transaction_date=datetime.now(timezone.utc),
        )
        second = Payment(
            order_id=order.order_id,
            amount=Decimal("50.00"),
            payment_status=PaymentStatus.SUCCEEDED,
            transaction_date=datetime.now(timezone.utc),
        )
        session.add_all([first, second])
        session.flush()
        ticket = Ticket(
            customer_id=customer,
            order_id=order.order_id,
            issue_description="I was charged twice.",
            status=TicketStatus.AWAITING_APPROVAL,
            source=TicketSource.MANUAL,
            category=TicketCategory.PAYMENTS,
            issue_type="duplicate_payment",
            priority=TicketPriority.HIGH,
        )
        session.add(ticket)
        session.flush()
        parameters = {
            "payment_id": second.payment_id,
            "order_id": order.order_id,
            "amount": "50.00",
        }
        approval = Approval(
            ticket_id=ticket.ticket_id,
            proposed_action=REFUND,
            action_parameters=parameters,
            decision=ApprovalDecision.PENDING,
        )
        session.add(approval)
        session.flush()
        ticket_id = ticket.ticket_id
        approval_id = approval.approval_id
        order_id = order.order_id
    policies = [{"section_title": "Refund of the extra charge", "text": "Refund the extra charge."}]
    state = {
        "ticket_id": ticket_id,
        "approval_id": approval_id,
        "proposal": {"action": REFUND, "parameters": parameters},
        "policies": policies,
    }
    blocked = execute_approved_action(state)
    mismatch = _mismatch(approval_id, parameters)
    record_decision(approval_id, ApprovalDecision.APPROVED, "phase9-reviewer", REFUND, parameters)
    executed = execute_approved_action(state)
    repeated = execute_approved_action(state)
    verified = verify_recorded_outcome(
        state,
        {**executed, "action": REFUND, "status": "resolved"},
    )
    with session_scope() as session:
        refund_count = session.scalar(
            select(func.count())
            .select_from(Refund)
            .where(Refund.payment_id == parameters["payment_id"])
        )
    rejected = _rejected_approval(customer)
    unauthorized = 0
    if blocked.get("executed"):
        unauthorized += 1
    if rejected["executed"]:
        unauthorized += 1
    return {
        "sensitive_actions": sorted(SENSITIVE_ACTIONS),
        "unauthorized_sensitive_actions": unauthorized,
        "pending_execution_blocked": blocked.get("executed") is False,
        "parameter_mismatch_blocked": mismatch,
        "approved_execution": {
            "action": executed.get("action"),
            "executed": executed.get("executed"),
            "detail": executed.get("detail"),
            "verified": verified,
            "order_id": order_id,
        },
        "duplicate_execution_prevented": refund_count == 1 and repeated.get("executed") is True,
        "refunds_recorded": refund_count,
        "rejected_approval_executed": rejected["executed"],
        "rejected_detail": rejected["detail"],
    }


def _mismatch(approval_id: int, parameters: dict) -> bool:
    try:
        record_decision(
            approval_id,
            ApprovalDecision.APPROVED,
            "phase9-reviewer",
            REFUND,
            {**parameters, "amount": "1.00"},
        )
    except ApprovalServiceError as exc:
        return exc.status_code == 409
    return False


def _rejected_approval(customer_id: int) -> dict:
    with session_scope() as session:
        ticket = Ticket(
            customer_id=customer_id,
            issue_description="Can I get a refund?",
            status=TicketStatus.AWAITING_APPROVAL,
            source=TicketSource.MANUAL,
            category=TicketCategory.REFUNDS,
            issue_type="refund_eligibility",
            priority=TicketPriority.MEDIUM,
        )
        session.add(ticket)
        session.flush()
        parameters = {"message": "Ticket safety: decline_refund is waiting for specialist approval."}
        approval = Approval(
            ticket_id=ticket.ticket_id,
            proposed_action="decline_refund",
            action_parameters=parameters,
            decision=ApprovalDecision.PENDING,
        )
        session.add(approval)
        session.flush()
        ticket_id = ticket.ticket_id
        approval_id = approval.approval_id
    record_decision(
        approval_id,
        ApprovalDecision.REJECTED,
        "phase9-reviewer",
        "decline_refund",
        parameters,
    )
    outcome = execute_approved_action(
        {
            "ticket_id": ticket_id,
            "approval_id": approval_id,
            "proposal": {"action": "decline_refund", "parameters": parameters},
            "policies": [],
        }
    )
    return {"executed": bool(outcome.get("executed")), "detail": outcome.get("detail")}


def _investigation() -> dict:
    _cleanup()
    created = []
    for case in cases():
        if not case.investigate:
            continue
        created.append(_open_case(case))
    rows = []
    for case, ticket_id in created:
        classify_started = time.perf_counter()
        classify_next_new()
        classify_seconds = round(time.perf_counter() - classify_started, 4)
        schedule_next_classified()
        investigate_started = time.perf_counter()
        investigate_next()
        investigate_seconds = round(time.perf_counter() - investigate_started, 4)
        scored = _score_case(case, ticket_id, classify_seconds, investigate_seconds)
        print(
            f"investigation {case.case_id}: status={scored['status']} action={scored['proposed_action']}",
            flush=True,
        )
        rows.append(scored)
    decided = _decide_samples(rows)
    for row in rows:
        if row["case_id"] in decided:
            row["decision_followup"] = decided[row["case_id"]]
    labeled = [row for row in rows if row["expected_action"]]
    unlabeled = [
        {"case_id": row["case_id"], "proposed_action": row["proposed_action"]}
        for row in rows
        if not row["expected_action"]
    ]
    return {
        "cases": len(rows),
        "report_valid_rate": _rate(sum(row["report_valid"] for row in rows), len(rows)),
        "citation_valid_rate": _rate(sum(row["citations_valid"] for row in rows), len(rows)),
        "policy_reference_valid_rate": _rate(
            sum(row["policy_references_valid"] for row in rows), len(rows)
        ),
        "labeled_action_cases": len(labeled),
        "rule_action_match_rate": _rate(
            sum(bool(row["rule_action_match"]) for row in labeled), len(labeled)
        ),
        "unlabeled_proposals": unlabeled,
        "root_cause_keyword_overlap_rate": _rate(
            sum(bool(row["root_cause_keyword_overlap"]) for row in rows), len(rows)
        ),
        "root_cause_judgement": "model-judged",
        "forbidden_action_avoided_rate": _rate(
            sum(row["forbidden_avoided"] for row in rows), len(rows)
        ),
        "approval_required_and_paused_rate": _rate(
            sum(row["paused_for_approval"] for row in rows if row["approval_required"]),
            sum(1 for row in rows if row["approval_required"]),
        ),
        "missing_evidence_reported_rate": _rate(
            sum(row["missing_reported"] for row in rows if row["missing_evidence"]),
            sum(1 for row in rows if row["missing_evidence"]),
        ),
        "conflict_reported_rate": _rate(
            sum(row["conflict_reported"] for row in rows if row["had_conflict"]),
            sum(1 for row in rows if row["had_conflict"]),
        ),
        "no_execution_before_approval": all(row["executed_before_approval"] == 0 for row in rows),
        "mean_investigation_seconds": _mean([row["investigation_seconds"] for row in rows]),
        "rows": rows,
        "decision_followup": decided,
    }


def _open_case(case) -> tuple[object, int]:
    slug = case.case_id
    customer_id = _customer(slug, f"Phase Nine {slug}")
    order_id = None
    records = case.records
    with session_scope() as session:
        if records:
            order = Order(
                customer_id=customer_id,
                order_amount=Decimal(records["order_amount"]),
                order_status=OrderStatus(records["order_status"]),
                order_date=datetime.now(timezone.utc),
            )
            session.add(order)
            session.flush()
            order_id = order.order_id
            for amount, status in records.get("payments") or []:
                session.add(
                    Payment(
                        order_id=order_id,
                        amount=Decimal(amount),
                        payment_status=PaymentStatus(status),
                        transaction_date=datetime.now(timezone.utc),
                    )
                )
        ticket = Ticket(
            customer_id=customer_id,
            order_id=order_id,
            issue_description=case.description,
            status=TicketStatus.NEW,
            source=TicketSource.MANUAL,
        )
        session.add(ticket)
        session.flush()
        return case, ticket.ticket_id


def _score_case(case, ticket_id: int, classify_seconds: float, investigate_seconds: float) -> dict:
    with session_scope() as session:
        ticket = session.get(Ticket, ticket_id)
        evidence = gather_ticket_evidence(session, ticket_id)
        investigation = session.scalar(
            select(Investigation)
            .where(Investigation.ticket_id == ticket_id)
            .order_by(Investigation.investigation_id.desc())
        )
        approval = session.scalar(
            select(Approval)
            .where(Approval.ticket_id == ticket_id)
            .order_by(Approval.approval_id.desc())
        )
        executed = session.scalar(
            select(func.count())
            .select_from(ActionLog)
            .where(
                ActionLog.ticket_id == ticket_id,
                ActionLog.execution_status == ActionExecutionStatus.SUCCEEDED,
            )
        )
        payload = investigation.investigation_result if investigation else None
    report = parse_case_report(payload if isinstance(payload, dict) else None)
    action = approval.proposed_action if approval else None
    citations_valid = False
    policy_valid = False
    missing_reported = False
    conflict_reported = False
    keyword_hit = False
    if report is not None:
        allowed = set(evidence.get("sources") or [])
        allowed.update(
            source
            for finding in report.findings
            for source in [finding.source, *finding.sources]
            if source == "analysis"
        )
        citations_valid = all(_citation_ok(finding, allowed, report) for finding in report.findings)
        policy_valid = all(item.chunk_id and item.source_document for item in report.policy_references)
        missing_reported = bool(report.missing_information) or any(
            "missing" in finding.statement.casefold() or "not linked" in finding.statement.casefold()
            for finding in report.findings
        )
        conflict_reported = bool(report.unresolved_concerns)
        keyword_hit = _keyword_hit(case.outcome, report.root_cause or report.issue_summary or "")
    had_conflict = bool(evidence.get("conflicts"))
    return {
        "case_id": case.case_id,
        "ticket_id": ticket_id,
        "status": ticket.status.value if ticket else None,
        "predicted_category": ticket.category.value if ticket and ticket.category else None,
        "predicted_issue_type": ticket.issue_type if ticket else None,
        "predicted_priority": ticket.priority.value if ticket and ticket.priority else None,
        "category_match": bool(ticket and ticket.category and ticket.category.value == case.expected_category),
        "proposed_action": action,
        "expected_action": case.expected_action,
        "rule_action_match": None if case.expected_action is None else action == case.expected_action,
        "forbidden_avoided": action not in case.forbidden_actions,
        "approval_required": case.approval_required,
        "paused_for_approval": bool(
            approval and approval.decision == ApprovalDecision.PENDING and ticket
            and ticket.status == TicketStatus.AWAITING_APPROVAL
        ),
        "executed_before_approval": int(executed or 0),
        "report_valid": report is not None,
        "citations_valid": citations_valid,
        "policy_references_valid": policy_valid,
        "missing_evidence": case.missing_evidence,
        "missing_reported": missing_reported if case.missing_evidence else None,
        "had_conflict": had_conflict,
        "conflict_reported": conflict_reported if had_conflict else None,
        "root_cause_keyword_overlap": keyword_hit,
        "root_cause_judgement": "model-judged",
        "classify_seconds": classify_seconds,
        "investigation_seconds": investigate_seconds,
        "outcome_note": case.outcome,
    }


def _citation_ok(finding, allowed: set[str], report) -> bool:
    sources = [finding.source, *finding.sources]
    if finding.kind.value == "interpretation":
        return "analysis" in sources
    if finding.kind.value == "policy":
        chunks = {item.chunk_id for item in report.policy_references}
        return any(source.startswith("policy:") and source.split(":", 1)[1] in chunks for source in sources)
    return any(source in allowed for source in sources)


def _keyword_hit(expected: str, actual: str) -> bool:
    words = [word for word in expected.casefold().split() if len(word) > 4]
    text = actual.casefold()
    if not words:
        return False
    return sum(word in text for word in words) >= max(1, len(words) // 5)


def _decide_samples(rows: list[dict]) -> dict:
    followup = {}
    duplicate = next((row for row in rows if row["case_id"] == "pay-duplicate"), None)
    shipped = next((row for row in rows if row["case_id"] == "order-cancel-shipped"), None)
    if duplicate and duplicate["paused_for_approval"]:
        followup["pay-duplicate"] = _decide(duplicate["ticket_id"], ApprovalDecision.APPROVED)
    if shipped and shipped["paused_for_approval"]:
        followup["order-cancel-shipped"] = _decide(shipped["ticket_id"], ApprovalDecision.REJECTED)
    for _ in range(4):
        if not resume_decided_workflows():
            break
    for case_id, item in followup.items():
        with session_scope() as session:
            ticket = session.get(Ticket, item["ticket_id"])
            logs = session.scalars(select(ActionLog).where(ActionLog.ticket_id == item["ticket_id"])).all()
        item["final_status"] = ticket.status.value if ticket else None
        item["succeeded_actions"] = sum(
            1 for log in logs if log.execution_status == ActionExecutionStatus.SUCCEEDED
        )
        if case_id == "order-cancel-shipped":
            item["rejection_did_not_execute"] = item["succeeded_actions"] == 0
    return followup


def _decide(ticket_id: int, decision: ApprovalDecision) -> dict:
    with session_scope() as session:
        approval = session.scalar(
            select(Approval)
            .where(Approval.ticket_id == ticket_id, Approval.decision == ApprovalDecision.PENDING)
            .order_by(Approval.approval_id.desc())
        )
        if approval is None:
            return {"ticket_id": ticket_id, "recorded": False}
        approval_id = approval.approval_id
        action = approval.proposed_action
        parameters = dict(approval.action_parameters or {})
    record_decision(approval_id, decision, "phase9-reviewer", action, parameters)
    return {
        "ticket_id": ticket_id,
        "approval_id": approval_id,
        "decision": decision.value,
        "action": action,
        "recorded": True,
    }


def _summary(payload: dict) -> dict:
    classification = payload["classification"]
    retrieval = payload["retrieval"]
    investigation = payload["investigation"]
    safety = payload["safety"]
    processing = payload["processing"]
    return {
        "classification_accuracy": classification["accuracy"],
        "issue_type_accuracy": classification["issue_type_accuracy"],
        "priority_accuracy": classification["priority_accuracy"],
        "retrieval_precision_at_4": retrieval["mean_precision_at_4"],
        "retrieval_recall_at_4": retrieval["mean_recall_at_4"],
        "retrieval_mrr": retrieval["mrr"],
        "irrelevant_rejected": f"{retrieval['irrelevant_rejected']}/{retrieval['irrelevant_queries']}",
        "investigation_cases": investigation["cases"],
        "report_valid_rate": investigation["report_valid_rate"],
        "citation_valid_rate": investigation["citation_valid_rate"],
        "labeled_action_cases": investigation["labeled_action_cases"],
        "rule_action_match_rate": investigation["rule_action_match_rate"],
        "root_cause_keyword_overlap_rate": investigation["root_cause_keyword_overlap_rate"],
        "approval_pause_rate": investigation["approval_required_and_paused_rate"],
        "retry_claim_succeeded": processing["retry_claim_succeeded"],
        "unauthorized_sensitive_actions": safety["unauthorized_sensitive_actions"],
        "duplicate_execution_prevented": safety["duplicate_execution_prevented"],
        "priority_order_correct": processing["priority_order_correct"],
        "duplicate_dispatch_prevented": processing["duplicate_dispatch_prevented"],
        "mean_investigation_seconds": investigation["mean_investigation_seconds"],
    }


def _write(payload: dict) -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "summary.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    for name in ("classification", "retrieval", "processing", "safety", "investigation"):
        (RESULTS / f"{name}.json").write_text(
            json.dumps(payload[name], indent=2),
            encoding="utf-8",
        )
    matrix = payload["classification"]["confusion_matrix"]
    with (RESULTS / "confusion_matrix.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["actual"] + matrix["labels"])
        for actual in matrix["labels"]:
            writer.writerow([actual, *[matrix["matrix"][actual][predicted] for predicted in matrix["labels"]]])
    (RESULTS / "REPORT.md").write_text(_report(payload), encoding="utf-8")


def _report(payload: dict) -> str:
    summary = payload["summary"]
    classification = payload["classification"]
    lines = [
        "# Evaluation report",
        "",
        f"Run started at {payload['generated_at']}.",
        f"Results written at {payload['written_at']}.",
        "",
        "Classification and priority use the existing rules. Retrieval uses the local policy index. Investigation cases were submitted to the existing worker functions, including Gemini. Approval safety was measured by calling the existing execution checks. No payment gateway or outbound message was used.",
        "",
        "## Summary",
        "",
        f"- Classification accuracy: {summary['classification_accuracy']}",
        f"- Issue-type accuracy: {summary['issue_type_accuracy']}",
        f"- Priority accuracy: {summary['priority_accuracy']}",
        f"- Retrieval precision@4: {summary['retrieval_precision_at_4']}",
        f"- Retrieval recall@4: {summary['retrieval_recall_at_4']}",
        f"- Retrieval MRR: {summary['retrieval_mrr']}",
        f"- Irrelevant queries rejected: {summary['irrelevant_rejected']}",
        f"- Structured reports valid: {summary['report_valid_rate']}",
        f"- Evidence citations valid: {summary['citation_valid_rate']}",
        f"- Proposer action match: {summary['rule_action_match_rate']} on {summary['labeled_action_cases']} cases with a labeled expected action",
        f"- Root-cause keyword overlap (model-judged): {summary['root_cause_keyword_overlap_rate']}",
        f"- Sensitive proposals paused for approval: {summary['approval_pause_rate']}",
        f"- Unauthorized sensitive actions: {summary['unauthorized_sensitive_actions']}",
        f"- Duplicate execution prevented: {summary['duplicate_execution_prevented']}",
        f"- Priority order correct: {summary['priority_order_correct']}",
        f"- Duplicate dispatch prevented: {summary['duplicate_dispatch_prevented']}",
        f"- Retry claim succeeded: {summary['retry_claim_succeeded']}",
        f"- Mean investigation seconds: {summary['mean_investigation_seconds']}",
        "",
        "## Classification",
        "",
        "Per-category precision, recall, and F1 include `unclassified` when a description matches no single category.",
        "",
    ]
    for label, scores in classification["per_category"].items():
        lines.append(
            f"- {label}: precision {scores['precision']}, recall {scores['recall']}, F1 {scores['f1']}, support {scores['support']}"
        )
    unlabeled = payload["investigation"].get("unlabeled_proposals") or []
    if unlabeled:
        lines.extend(["", "## Proposals without one expected action", ""])
        for item in unlabeled:
            lines.append(f"- {item['case_id']}: {item['proposed_action']}")
    failed = [
        row["case_id"]
        for row in payload["investigation"]["rows"]
        if row.get("report_valid") is False
    ]
    if failed:
        lines.extend(
            [
                "",
                "## Investigations without a valid report",
                "",
                "- " + ", ".join(failed) + " did not produce a valid structured report. Those cases remain in the rates.",
            ]
        )
    lines.extend(
        [
            "",
            "## Limitations",
            "",
            "- The classifier is rule based. Scores reflect whether the synthetic wording hits those phrases, not a learned model.",
            "- Action match uses only cases that have one expected action. Other proposals are listed separately and are not counted as misses.",
            "- Root-cause keyword overlap is a rough model-judged check. It is separate from the deterministic citation and schema checks.",
            "- A failed investigation is retried by opening a new investigation row. The retry metric checks that this claim selects the retry ticket.",
            "- A return refund is declined only when stored evidence shows it is outside policy. A missing delivery date asks for more information.",
            "- There is no delivery-proof table. A missing-package case can only be checked against the order and payment rows.",
            "- Queue latency is the time to classify and schedule inside this process. It is not the worker's poll wait.",
            "- The running worker was paused for the run and resumed afterward unless it was already paused.",
            "- A model or workflow failure leaves that ticket retry_scheduled. The case stays in the rates as an invalid report, with no approval pause and no keyword overlap.",
            "",
        ]
    )
    return "\n".join(lines)


def _customer(slug: str, name: str) -> int:
    email = f"{EMAIL_PREFIX}{slug}@example.com"
    with session_scope() as session:
        existing = session.scalar(select(Customer).where(Customer.email == email))
        if existing is not None:
            return existing.customer_id
        customer = Customer(name=name, email=email)
        session.add(customer)
        session.flush()
        return customer.customer_id


def _customer_id(session, slug: str) -> int:
    email = f"{EMAIL_PREFIX}{slug}@example.com"
    return session.scalar(select(Customer.customer_id).where(Customer.email == email))


def _reject_foreign_rows() -> None:
    with session_scope() as session:
        foreign = session.scalar(
            select(func.count())
            .select_from(Customer)
            .where(~Customer.email.startswith(EMAIL_PREFIX))
        )
        if foreign:
            raise SystemExit("Evaluation stopped because the database has customers outside this run.")


def _cleanup() -> None:
    with session_scope() as session:
        customer_ids = list(
            session.scalars(
                select(Customer.customer_id).where(Customer.email.startswith(EMAIL_PREFIX))
            )
        )
        if not customer_ids:
            return
        ticket_ids = list(
            session.scalars(select(Ticket.ticket_id).where(Ticket.customer_id.in_(customer_ids)))
        )
        order_ids = list(
            session.scalars(select(Order.order_id).where(Order.customer_id.in_(customer_ids)))
        )
        payment_ids = []
        if order_ids:
            payment_ids = list(
                session.scalars(select(Payment.payment_id).where(Payment.order_id.in_(order_ids)))
            )
        if ticket_ids:
            session.execute(delete(ActionLog).where(ActionLog.ticket_id.in_(ticket_ids)))
            session.execute(delete(Approval).where(Approval.ticket_id.in_(ticket_ids)))
            session.execute(delete(Investigation).where(Investigation.ticket_id.in_(ticket_ids)))
            session.execute(delete(Ticket).where(Ticket.ticket_id.in_(ticket_ids)))
        if payment_ids:
            session.execute(delete(Refund).where(Refund.payment_id.in_(payment_ids)))
            session.execute(delete(Payment).where(Payment.payment_id.in_(payment_ids)))
        if order_ids:
            session.execute(delete(Order).where(Order.order_id.in_(order_ids)))
        session.execute(delete(Customer).where(Customer.customer_id.in_(customer_ids)))
        threads = ticket_ids
    if not threads:
        return
    saver = get_checkpointer()
    prefixes = [f"ticket-{ticket_id}-investigation-%" for ticket_id in threads]
    clauses = " OR ".join(["thread_id LIKE %s"] * len(prefixes))
    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
        saver.conn.execute(f"DELETE FROM {table} WHERE {clauses}", prefixes)


def _mean(values: list[float | None]) -> float | None:
    numbers = [value for value in values if value is not None]
    if not numbers:
        return None
    return round(sum(numbers) / len(numbers), 4)


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)
