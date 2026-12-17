import streamlit as st

from client import ApiError, request
from components import render_report


def render() -> None:
    st.title("Approval centre")
    st.caption("Decisions are sent to the approval API with the exact proposed parameters.")
    if message := st.session_state.pop("approval_flash", None):
        st.success(message)
    if message := st.session_state.pop("approval_error", None):
        st.error(message)
    pending = request("GET", "/approvals", params={"decision": "pending"})
    if not pending:
        st.info("No approvals are waiting.")
        return
    labels = {
        f"{item['approval_id']} · ticket {item['ticket_id']} · {item['proposed_action']}": item["approval_id"]
        for item in pending
    }
    selected = st.selectbox("Pending approval", list(labels))
    approval = request("GET", f"/approvals/{labels[selected]}")
    ticket = approval["ticket"]
    st.subheader(ticket["issue_description"])
    st.write(f"Proposed action: `{approval['proposed_action']}`")
    st.markdown("**Exact parameters**")
    st.json(approval["action_parameters"])
    render_report(approval.get("report"))
    reviewer = st.text_input("Reviewer", key=f"reviewer-{approval['approval_id']}")
    confirmed = st.checkbox(
        "I am deciding this exact action and these exact parameters.",
        key=f"confirm-{approval['approval_id']}",
    )
    approve, reject = st.columns(2)
    ready = bool(reviewer.strip()) and confirmed
    if approve.button("Approve", type="primary", disabled=not ready):
        _decide(approval, "approve", reviewer)
    if reject.button("Reject", disabled=not ready):
        _decide(approval, "reject", reviewer)


def _decide(approval: dict, action: str, reviewer: str) -> None:
    try:
        with st.spinner("Recording the decision"):
            result = request(
                "POST",
                f"/approvals/{approval['approval_id']}/{action}",
                json={
                    "reviewer": reviewer.strip(),
                    "proposed_action": approval["proposed_action"],
                    "action_parameters": approval["action_parameters"],
                },
                timeout=90,
            )
    except ApiError as exc:
        st.session_state["approval_error"] = exc.detail
        st.rerun()
    resumed = "The workflow resumed." if result.get("resumed") else "The decision is saved. The worker will resume it."
    st.session_state["approval_flash"] = (
        f"Ticket {result['ticket_id']} is {result['ticket_status']}. {resumed}"
    )
    st.rerun()
