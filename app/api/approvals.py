"""Human approval endpoints.

These routes record a reviewer decision and then resume the paused LangGraph
workflow. They do not create refunds, cancel orders, or record customer
responses themselves.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from agent.actions import ApprovalServiceError, record_decision
from agent.report import parse_case_report
from agent.runtime import claim_execution
from app.database import get_db, redact_secrets, session_scope
from app.models import Approval, Investigation, Ticket
from app.models.enums import ApprovalDecision
from app.schemas.api import (
    ApprovalDecisionBody,
    ApprovalDecisionResult,
    ApprovalDetail,
    ApprovalRead,
    InvestigationSummary,
    TicketRead,
)

logger = logging.getLogger(__name__)
approval_router = APIRouter(prefix="/approvals", tags=["approvals"])


@approval_router.get("", response_model=list[ApprovalRead])
def list_approvals(
    decision: ApprovalDecision = Query(default=ApprovalDecision.PENDING),
    session: Session = Depends(get_db),
) -> list[Approval]:
    return list(
        session.scalars(
            select(Approval)
            .where(Approval.decision == decision)
            .order_by(Approval.created_at.asc(), Approval.approval_id.asc())
        ).all()
    )


@approval_router.get("/{approval_id}", response_model=ApprovalDetail)
def get_approval(approval_id: int, session: Session = Depends(get_db)) -> ApprovalDetail:
    approval = session.get(Approval, approval_id)
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval was not found.")
    ticket = session.get(Ticket, approval.ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Approval was not found.")
    investigation = session.scalar(
        select(Investigation)
        .where(Investigation.ticket_id == approval.ticket_id)
        .order_by(Investigation.investigation_id.desc())
        .limit(1)
    )
    stored = investigation.investigation_result if investigation is not None else None
    report = parse_case_report(stored if isinstance(stored, dict) else None)
    evidence = [item.model_dump(mode="json") for item in report.supporting_evidence] if report else []
    return ApprovalDetail(
        approval_id=approval.approval_id,
        ticket_id=approval.ticket_id,
        proposed_action=approval.proposed_action,
        action_parameters=approval.action_parameters or {},
        decision=approval.decision,
        reviewer=approval.reviewer,
        created_at=approval.created_at,
        decided_at=approval.decided_at,
        ticket=TicketRead.model_validate(ticket),
        investigation=InvestigationSummary.model_validate(investigation) if investigation else None,
        report=report,
        supporting_evidence=evidence,
    )


@approval_router.post("/{approval_id}/approve", response_model=ApprovalDecisionResult)
def approve_action(approval_id: int, body: ApprovalDecisionBody) -> ApprovalDecisionResult:
    return _decide(approval_id, ApprovalDecision.APPROVED, body)


@approval_router.post("/{approval_id}/reject", response_model=ApprovalDecisionResult)
def reject_action(approval_id: int, body: ApprovalDecisionBody) -> ApprovalDecisionResult:
    return _decide(approval_id, ApprovalDecision.REJECTED, body)


def _decide(
    approval_id: int, decision: ApprovalDecision, body: ApprovalDecisionBody
) -> ApprovalDecisionResult:
    try:
        recorded = record_decision(
            approval_id,
            decision,
            body.reviewer,
            body.proposed_action,
            body.action_parameters,
        )
    except ApprovalServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None

    resumed = False
    try:
        claimed = claim_execution(recorded["ticket_id"])
        if claimed is not None:
            from agent.graph import advance_workflow

            advance_workflow(claimed[0], claimed[1], resume=True)
            resumed = True
    except Exception as exc:
        logger.error(
            "approval %s was saved but the workflow resume failed: %s",
            approval_id,
            redact_secrets(str(exc))[:300],
        )
    with session_scope() as session:
        ticket = session.get(Ticket, recorded["ticket_id"])
        if ticket is None:
            raise HTTPException(status_code=404, detail="Approval was not found.")
        status = ticket.status
    return ApprovalDecisionResult(
        approval_id=recorded["approval_id"],
        ticket_id=recorded["ticket_id"],
        decision=decision,
        ticket_status=status,
        resumed=resumed,
    )
