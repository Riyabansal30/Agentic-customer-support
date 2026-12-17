import streamlit as st

from client import request
from components import format_time


def render() -> None:
    st.title("Agent activity")
    st.caption("Each row is a stored ticket, investigation, approval, or action record.")
    events = request("GET", "/activity", params={"limit": 40})
    if not events:
        st.info("No activity has been recorded.")
        return
    st.dataframe(
        [
            {
                "When": format_time(event["occurred_at"]),
                "Ticket": event["ticket_id"],
                "Event": event["summary"],
                "Detail": event.get("detail") or "",
            }
            for event in events
        ],
        hide_index=True,
        width="stretch",
    )
