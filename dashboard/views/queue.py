import streamlit as st

from client import request
from components import format_time, render_report

STATUSES = [
    "new",
    "classified",
    "scheduled",
    "investigating",
    "awaiting_approval",
    "approval_rejected",
    "executing",
    "execution_failed",
    "retry_scheduled",
    "investigation_failed",
    "resolved",
    "escalated",
]
CATEGORIES = ["payments", "orders", "delivery", "refunds"]
PRIORITIES = ["critical", "high", "medium", "low"]


def render() -> None:
    st.title("Ticket queue")
    filters = st.columns(4)
    status = filters[0].selectbox("Status", ["All", *STATUSES])
    category = filters[1].selectbox("Category", ["All", *CATEGORIES])
    priority = filters[2].selectbox("Priority", ["All", *PRIORITIES])
    query = filters[3].text_input("Search", placeholder="Ticket id or description")
    page = request(
        "GET",
        "/tickets",
        params={
            "status": None if status == "All" else status,
            "category": None if category == "All" else category,
            "priority": None if priority == "All" else priority,
            "q": query,
            "limit": 100,
        },
    )
    tickets = page["items"]
    st.caption(f"{page['total']} matching ticket{'s' if page['total'] != 1 else ''}.")
    if not tickets:
        st.info("No tickets match these filters.")
        return
    st.dataframe(
        [
            {
                "Ticket": ticket["ticket_id"],
                "Issue": ticket["issue_description"][:140],
                "Category": ticket.get("category") or "unset",
                "Priority": ticket.get("priority") or "unset",
                "Status": ticket["status"],
                "Created": format_time(ticket["created_at"]),
            }
            for ticket in tickets
        ],
        hide_index=True,
        width="stretch",
    )
    labels = {f"{ticket['ticket_id']} — {ticket['issue_description'][:80]}": ticket["ticket_id"] for ticket in tickets}
    selected = st.selectbox("Open a ticket", list(labels))
    detail = request("GET", f"/tickets/{labels[selected]}")
    st.subheader(f"Ticket {detail['ticket_id']}")
    st.write(detail["issue_description"])
    customer = detail.get("customer") or {}
    st.caption(
        f"{detail['status']} · {detail.get('priority') or 'unset priority'} · "
        f"{detail.get('category') or 'unset category'} · "
        f"{customer.get('name', 'customer')} · opened {format_time(detail['created_at'])}"
    )
    if detail.get("order"):
        order = detail["order"]
        st.caption(f"Order {order['order_id']} is {order['order_status']} for {order['order_amount']}.")
    render_report(detail.get("report"))
