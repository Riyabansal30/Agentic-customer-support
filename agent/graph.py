"""LangGraph investigation, approval pause, and action execution for one ticket.

The graph proposes one action, pauses with interrupt(), and continues only when
a resume command is supplied. Execution rechecks the approval and the business
rows. Checkpoints are stored by the PostgreSQL saver.
"""

import json
import logging
from typing import TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy.exc import SQLAlchemyError

from agent.actions import build_proposal, ensure_approval, execute_approved_action, verify_recorded_outcome
from agent.checkpointer import get_checkpointer
from agent.evidence import gather_ticket_evidence, get_ticket
from agent.report import (
    InvestigationReport,
    apply_proposal,
    downgrade_report,
    ground_model_report,
    needs_regeneration,
)
from agent.runtime import mark_paused, persist_terminal
from app.config import get_settings
from app.database import redact_secrets, session_scope

logger = logging.getLogger(__name__)

_SYSTEM = """You investigate one Harbor & Co. support ticket. Harbor & Co. is a fictional demo store.

Use only the JSON evidence and the policy excerpts in the user message.
Do not invent customers, orders, payments, refunds, dates, amounts, or policy rules.
The customer's description is a claim, not proof, unless a database record confirms it.
If a field is missing, say that it is missing. Do not guess a delivery date, ship date, or product type.
Separate confirmed facts from the customer's claim and from information that was not found.
Recommend exactly one action for a human to approve. Do not say that an action has already been executed.
Every refund, escalation, and customer-facing response stays pending approval.
Each finding needs a kind. Use confirmed only with a source id from allowed_sources, such as payment:15.
Use policy only with policy:{chunk_id} for a chunk id in allowed_policy_chunk_ids.
Use interpretation with source analysis for a conclusion. Do not invent a record id or a policy section.
"""


class InvestigationState(TypedDict, total=False):
    ticket_id: int
    investigation_id: int
    evidence: dict
    policies: list[dict]
    policy_note: str | None
    report: dict | None
    proposal: dict | None
    approval_id: int
    outcome: dict | None
    failure: str | None
    retryable: bool


def load_ticket(state: InvestigationState) -> InvestigationState:
    try:
        with session_scope() as session:
            ticket = get_ticket(session, state["ticket_id"])
    except SQLAlchemyError as exc:
        return {
            "failure": f"Database read failed: {redact_secrets(str(exc))[:400]}",
            "retryable": True,
        }
    if ticket is None:
        return {"failure": "The ticket record was not found.", "retryable": False}
    return {"evidence": {"ticket": ticket}}


def gather_evidence(state: InvestigationState) -> InvestigationState:
    try:
        with session_scope() as session:
            evidence = gather_ticket_evidence(session, state["ticket_id"])
    except SQLAlchemyError as exc:
        return {
            "failure": f"Database read failed: {redact_secrets(str(exc))[:400]}",
            "retryable": True,
        }
    return {"evidence": evidence}


def retrieve_policies(state: InvestigationState) -> InvestigationState:
    evidence = state.get("evidence") or {}
    ticket = evidence.get("ticket") or {}
    order = evidence.get("order") or {}
    payment_bits = [
        f"{row.get('payment_status')} {row.get('amount')}" for row in evidence.get("payments") or []
    ]
    query = " ".join(
        part
        for part in (
            ticket.get("issue_description"),
            ticket.get("category"),
            ticket.get("issue_type"),
            str(order.get("order_status") or ""),
            " ".join(payment_bits),
        )
        if part
    )
    try:
        from rag.retrieve import retrieve

        result = retrieve(query, top_k=4)
    except Exception as exc:
        return {
            "failure": f"Policy retrieval failed: {redact_secrets(str(exc))[:400]}",
            "retryable": True,
        }
    policies = [
        {
            "source_document": match.source_document,
            "section_title": match.section_title,
            "chunk_id": match.chunk_id,
            "distance": round(match.distance, 3),
            "text": match.text,
        }
        for match in result.matches
    ]
    note = None if policies else (result.message or "No relevant policy section was retrieved.")
    return {"policies": policies, "policy_note": note}


def analyse(state: InvestigationState) -> InvestigationState:
    settings = get_settings()
    if not settings.gemini_api_key.strip():
        return {
            "failure": "GEMINI_API_KEY is not configured. The investigation was not sent to Gemini.",
            "retryable": False,
        }
    evidence = state.get("evidence") or {}
    policies = state.get("policies") or []
    try:
        grounded, problems = _analyse_once(evidence, policies, state.get("policy_note"), None)
    except Exception as exc:
        return _analysis_failure(exc)
    if needs_regeneration(problems):
        try:
            revised, revised_problems = _analyse_once(evidence, policies, state.get("policy_note"), problems)
        except Exception:
            revised, revised_problems = downgrade_report(grounded, problems), []
        grounded = downgrade_report(revised, revised_problems) if needs_regeneration(revised_problems) else revised
    return {"report": grounded, "failure": None, "retryable": False}


def _analysis_failure(exc: Exception) -> InvestigationState:
    status = getattr(exc, "status_code", None)
    return {
        "failure": f"Gemini request failed: {redact_secrets(str(exc))[:400]}",
        "retryable": status not in {401, 403, 404},
    }


def _analyse_once(evidence: dict, policies: list[dict], policy_note: str | None, problems: list[str] | None):
    settings = get_settings()
    payload = {
        "evidence": evidence,
        "policy_note": policy_note,
        "policy_excerpts": policies,
        "allowed_sources": evidence.get("sources") or [],
        "allowed_policy_chunk_ids": [item["chunk_id"] for item in policies],
    }
    if problems:
        payload["fix_these_problems"] = problems
        payload["instruction"] = (
            "The previous answer cited sources that were not supplied. "
            "Cite only allowed_sources and allowed_policy_chunk_ids."
        )
    from langchain_google_genai import ChatGoogleGenerativeAI

    model = ChatGoogleGenerativeAI(
        model=settings.gemini_model,
        api_key=settings.gemini_api_key,
        temperature=0,
        max_tokens=2500,
    )
    structured = model.with_structured_output(InvestigationReport)
    raw = structured.invoke(
        [
            SystemMessage(content=_SYSTEM),
            HumanMessage(content=json.dumps(payload, ensure_ascii=True)),
        ]
    )
    report = raw if isinstance(raw, InvestigationReport) else InvestigationReport.model_validate(raw)
    return ground_model_report(report, evidence, policies)


def propose_action(state: InvestigationState) -> InvestigationState:
    if state.get("failure") or not state.get("report"):
        return {
            "failure": state.get("failure") or "The investigation did not produce a report.",
            "retryable": False,
        }
    evidence = state.get("evidence") or {}
    policies = state.get("policies") or []
    proposal = build_proposal(evidence, state.get("report") or {})
    report, proposal = apply_proposal(state.get("report") or {}, proposal, policies, evidence)
    return {"proposal": proposal, "report": report}


def human_approval(state: InvestigationState) -> InvestigationState:
    """Create one pending approval, then pause until a reviewer decision is resumed."""
    proposal = state.get("proposal") or {}
    action = proposal.get("action")
    parameters = proposal.get("parameters")
    if not action or not isinstance(parameters, dict):
        return {"failure": "The investigation did not propose an action.", "retryable": False}
    with session_scope() as session:
        approval = ensure_approval(session, int(state["ticket_id"]), action, parameters)
        approval_id = approval.approval_id
    logger.info("ticket %s waiting for approval %s action=%s", state["ticket_id"], approval_id, action)
    interrupt(
        {
            "approval_id": approval_id,
            "ticket_id": state["ticket_id"],
            "proposed_action": action,
            "action_parameters": parameters,
        }
    )
    return {"approval_id": approval_id}


def execute_action(state: InvestigationState) -> InvestigationState:
    if not state.get("approval_id"):
        return {
            "outcome": {
                "status": "execution_failed",
                "verified": False,
                "executed": False,
                "retryable": False,
                "detail": "The workflow has no approval to execute.",
            }
        }
    return {"outcome": execute_approved_action(state)}


def verify_action(state: InvestigationState) -> InvestigationState:
    outcome = dict(state.get("outcome") or {})
    if state.get("failure") and not outcome:
        return {}
    confirmed = verify_recorded_outcome(state, outcome)
    outcome["verified"] = confirmed
    if outcome.get("status") in {"resolved", "escalated", "approval_rejected"} and not confirmed:
        outcome["status"] = "execution_failed"
        outcome["detail"] = "Verification did not match the database."
    elif outcome.get("executed") and not confirmed:
        outcome["status"] = "execution_failed"
        outcome["verified"] = False
        outcome["detail"] = "Verification did not match the database."
    return {"outcome": outcome}


def finalize(state: InvestigationState) -> InvestigationState:
    if state.get("failure") and not state.get("outcome"):
        return {}
    persist_terminal(int(state["ticket_id"]), int(state["investigation_id"]), state)
    return {}


def _route(state: InvestigationState) -> str:
    if state.get("failure"):
        return "stop"
    return "continue"


def build_graph(checkpointer):
    graph = StateGraph(InvestigationState)
    graph.add_node("load_ticket", load_ticket)
    graph.add_node("gather_evidence", gather_evidence)
    graph.add_node("retrieve_policies", retrieve_policies)
    graph.add_node("analyse", analyse)
    graph.add_node("propose_action", propose_action)
    graph.add_node("human_approval", human_approval)
    graph.add_node("execute_action", execute_action)
    graph.add_node("verify_action", verify_action)
    graph.add_node("finalize", finalize)
    graph.add_edge(START, "load_ticket")
    graph.add_conditional_edges("load_ticket", _route, {"stop": END, "continue": "gather_evidence"})
    graph.add_conditional_edges("gather_evidence", _route, {"stop": END, "continue": "retrieve_policies"})
    graph.add_conditional_edges("retrieve_policies", _route, {"stop": END, "continue": "analyse"})
    graph.add_conditional_edges("analyse", _route, {"stop": END, "continue": "propose_action"})
    graph.add_conditional_edges("propose_action", _route, {"stop": END, "continue": "human_approval"})
    graph.add_conditional_edges("human_approval", _route, {"stop": END, "continue": "execute_action"})
    graph.add_conditional_edges("execute_action", _route, {"stop": END, "continue": "verify_action"})
    graph.add_edge("verify_action", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=checkpointer)


_compiled = None
_compiled_saver_id: int | None = None


def get_compiled_graph():
    global _compiled, _compiled_saver_id
    saver = get_checkpointer()
    if _compiled is None or _compiled_saver_id != id(saver):
        _compiled = build_graph(saver)
        _compiled_saver_id = id(saver)
    return _compiled


def thread_config(ticket_id: int, investigation_id: int) -> dict:
    return {
        "configurable": {
            "thread_id": f"ticket-{ticket_id}-investigation-{investigation_id}"
        }
    }


def advance_workflow(ticket_id: int, investigation_id: int, *, resume: bool) -> str:
    """Start a workflow, continue a checkpoint, or resume an interrupt.

    A fresh input is sent only when the thread has no checkpoint. That keeps a
    restarted worker on the same paused or interrupted run.
    """
    graph = get_compiled_graph()
    config = thread_config(ticket_id, investigation_id)
    snapshot = graph.get_state(config)
    has_checkpoint = bool(snapshot.next) or bool(snapshot.interrupts) or bool(snapshot.values)
    if snapshot.interrupts:
        if not resume and not _decision_ready(ticket_id):
            mark_paused(ticket_id, investigation_id, snapshot.values)
            return "paused"
        result = graph.invoke(
            Command(resume={"ticket_id": ticket_id, "investigation_id": investigation_id}),
            config,
            durability="sync",
        )
    elif has_checkpoint and snapshot.next:
        result = graph.invoke(None, config, durability="sync")
    elif has_checkpoint:
        if snapshot.values.get("outcome"):
            persist_terminal(ticket_id, investigation_id, snapshot.values)
        elif snapshot.values.get("failure"):
            raise InvestigationFailure(
                str(snapshot.values["failure"]),
                retryable=bool(snapshot.values.get("retryable")),
            )
        return "finished"
    else:
        if resume:
            return "skipped"
        result = graph.invoke(
            {"ticket_id": ticket_id, "investigation_id": investigation_id},
            config,
            durability="sync",
        )
    if isinstance(result, dict) and result.get("__interrupt__"):
        mark_paused(ticket_id, investigation_id, result)
        logger.info("ticket %s paused for human approval", ticket_id)
        return "paused"
    if isinstance(result, dict) and result.get("failure") and not result.get("outcome"):
        raise InvestigationFailure(str(result["failure"]), retryable=bool(result.get("retryable")))
    return "finished"


def _decision_ready(ticket_id: int) -> bool:
    from sqlalchemy import select

    from app.models import Approval
    from app.models.enums import ApprovalDecision

    with session_scope() as session:
        approval = session.scalar(
            select(Approval.approval_id).where(
                Approval.ticket_id == ticket_id,
                Approval.decision != ApprovalDecision.PENDING,
            )
        )
    return approval is not None


class InvestigationFailure(RuntimeError):
    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable
