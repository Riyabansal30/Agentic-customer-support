import streamlit as st

from client import request
from components import format_time, pill


def render() -> None:
    st.title("Operations overview")
    st.caption("Counts come from the support API.")
    summary = request("GET", "/operations/summary")
    cards = st.columns(3)
    metrics = [
        ("Total tickets", summary["total_tickets"]),
        ("Incoming", summary["incoming_tickets"]),
        ("In investigation", summary["investigating_tickets"]),
        ("Pending approvals", summary["pending_approvals"]),
        ("Resolved", summary["resolved_tickets"]),
        ("Escalated", summary["escalated_tickets"]),
    ]
    for index, (label, value) in enumerate(metrics):
        cards[index % 3].metric(label, value)
    st.caption("Incoming tickets are new, classified, or scheduled. In investigation includes executing and retry.")
    if summary["total_tickets"] == 0:
        st.info("No tickets yet. Submit one from New ticket. The worker will classify and investigate it.")
        return
    left, right = st.columns(2)
    with left:
        st.subheader("Priority")
        _bars(summary["by_priority"])
    with right:
        st.subheader("Category")
        _bars(summary["by_category"])
    st.subheader("Recent ticket activity")
    rows = [
        {
            "Ticket": ticket["ticket_id"],
            "Status": ticket["status"],
            "Priority": ticket.get("priority") or "unset",
            "Category": ticket.get("category") or "unset",
            "Updated": format_time(ticket["updated_at"]),
            "Issue": ticket["issue_description"][:120],
        }
        for ticket in summary["recent_tickets"]
    ]
    st.dataframe(rows, hide_index=True, width="stretch")
    st.markdown(" ".join(pill(row["Status"]) for row in rows[:6]), unsafe_allow_html=True)


def _bars(groups: list[dict]) -> None:
    if not groups:
        st.caption("No grouped tickets.")
        return
    st.bar_chart(
        [{"group": item["label"], "tickets": item["count"]} for item in groups],
        x="group",
        y="tickets",
        horizontal=True,
        sort=False,
    )
