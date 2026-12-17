import streamlit as st

from client import ApiError, request
from components import render_report


def render() -> None:
    st.title("Investigation reports")
    ticket_id = st.number_input("Ticket ID", min_value=1, step=1, value=1)
    if not st.button("Load report", type="primary"):
        st.caption("Enter a ticket id to read its structured report.")
        return
    try:
        report = request("GET", f"/tickets/{int(ticket_id)}/report")
    except ApiError as exc:
        if exc.status_code == 404:
            st.info(exc.detail)
            return
        raise
    render_report(report)
