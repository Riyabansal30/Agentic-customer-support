"""Shared presentation for the operations dashboard."""

import streamlit as st

STATUS_COLORS = {
    "new": "#1F4B99",
    "classified": "#3D6BB3",
    "scheduled": "#3D6BB3",
    "investigating": "#8A5A00",
    "awaiting_approval": "#8A5A00",
    "executing": "#8A5A00",
    "retry_scheduled": "#8A5A00",
    "resolved": "#1B7F4E",
    "escalated": "#6B3FA0",
    "approval_rejected": "#8B3A3A",
    "execution_failed": "#8B3A3A",
    "investigation_failed": "#8B3A3A",
    "critical": "#8B3A3A",
    "high": "#A15C07",
    "medium": "#1F4B99",
    "low": "#52606D",
    "pending": "#8A5A00",
    "approved": "#1B7F4E",
    "rejected": "#8B3A3A",
    "running": "#1B7F4E",
    "paused": "#8A5A00",
}


def apply_theme() -> None:
    st.markdown(
        """
        <style>
        .block-container {padding-top: 1.4rem; padding-bottom: 3rem; max-width: 1180px;}
        div[data-testid="stMetric"] {
            background: #ffffff;
            border: 1px solid #E3E8EF;
            border-radius: 12px;
            padding: 0.75rem 1rem;
        }
        div[data-testid="stSidebar"] {background: #F7F9FB;}
        .pill {
            display: inline-block;
            padding: 0.15rem 0.55rem;
            border-radius: 999px;
            color: white;
            font-size: 0.82rem;
            font-weight: 600;
            letter-spacing: 0.01em;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def pill(value: str | None) -> str:
    label = value or "unset"
    color = STATUS_COLORS.get(label, "#52606D")
    return f'<span class="pill" style="background:{color}">{label.replace("_", " ")}</span>'


def show_pills(items: list[tuple[str, str | None]]) -> None:
    parts = []
    for caption, value in items:
        if value:
            parts.append(f"{caption} {pill(value)}")
    if parts:
        st.markdown(" &nbsp; ".join(parts), unsafe_allow_html=True)


def format_time(value: str | None) -> str:
    if not value:
        return "—"
    return str(value).replace("T", " ")[:19]


def render_report(report: dict | None) -> None:
    if not report:
        st.info("This ticket does not have an investigation report yet.")
        return
    st.subheader(report.get("issue_summary") or "Investigation report")
    show_pills(
        [
            ("Status", report.get("investigation_status")),
            ("Category", report.get("category")),
            ("Priority", report.get("priority")),
            ("Confidence", report.get("confidence")),
            ("Approval", report.get("human_approval_status")),
            ("Outcome", report.get("final_ticket_status")),
        ]
    )
    if report.get("inconclusive"):
        st.warning("This report was marked inconclusive. Confirmed findings are limited to stored records.")
    st.markdown(report.get("explanation") or "")
    left, right = st.columns(2)
    with left:
        st.markdown("**Root cause**")
        st.write(report.get("root_cause") or "—")
        st.caption(f"Basis: {report.get('root_cause_kind') or 'interpretation'}")
    with right:
        st.markdown("**Proposed resolution**")
        st.write(report.get("recommended_action") or "—")
        if report.get("action_parameters"):
            st.json(report["action_parameters"])
    _findings("Findings", report.get("findings") or [])
    _findings("Supporting evidence", report.get("supporting_evidence") or [])
    _policies("Policy references", report.get("policy_references") or [])
    missing = report.get("missing_information") or []
    concerns = report.get("unresolved_concerns") or []
    if missing:
        st.markdown("**Missing information**")
        for item in missing:
            st.write(f"- {item}")
    if concerns:
        st.markdown("**Unresolved concerns**")
        for item in concerns:
            st.write(f"- {item}")
    _history(report)


def _findings(title: str, findings: list[dict]) -> None:
    st.markdown(f"**{title}**")
    if not findings:
        st.caption("None recorded.")
        return
    for finding in findings:
        label = f"{finding.get('kind', 'note')}: {finding.get('statement', '')}"
        with st.expander(label[:140], expanded=False):
            st.write(finding.get("statement"))
            sources = [finding.get("source")] + list(finding.get("sources") or [])
            st.caption("Source: " + ", ".join(source for source in sources if source))


def _policies(title: str, policies: list[dict]) -> None:
    st.markdown(f"**{title}**")
    if not policies:
        st.caption("No policy section was cited.")
        return
    for policy in policies:
        with st.expander(f"{policy.get('source_document')} — {policy.get('section_title')}"):
            st.write(policy.get("section_title"))
            st.caption(policy.get("chunk_id"))


def _history(report: dict) -> None:
    approval = report.get("approval") or {}
    execution = report.get("execution") or {}
    verification = report.get("verification") or {}
    if not any((approval, execution, verification, report.get("original_investigation"))):
        return
    st.markdown("**Approval and execution**")
    if approval:
        st.write(
            f"Approval {approval.get('approval_id')}: {approval.get('status')} "
            f"for {approval.get('proposed_action')}"
        )
        if approval.get("reviewer"):
            st.caption(f"Reviewer {approval['reviewer']} at {format_time(approval.get('decided_at'))}")
    if execution:
        st.write(f"Execution: {execution.get('result') or 'not recorded'}")
    if verification:
        verified = verification.get("verified")
        label = "passed" if verified else "failed" if verified is False else "not recorded"
        st.write(f"Verification {label}. {verification.get('detail') or ''}")
    if report.get("customer_response"):
        st.markdown("**Recorded customer response**")
        st.write(report["customer_response"])
