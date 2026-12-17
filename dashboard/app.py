"""Harbor & Co. support operations dashboard."""

from urllib.parse import urlparse

import streamlit as st

from client import ApiError, api_base_url
from components import apply_theme
from views.activity import render as activity
from views.approvals import render as approvals
from views.controls import render as controls
from views.evaluation import render as evaluation
from views.overview import render as overview
from views.queue import render as queue
from views.reports import render as reports
from views.submit import render as submit

st.set_page_config(page_title="Harbor & Co. Support", page_icon="H", layout="wide")
apply_theme()

PAGES = {
    "Overview": overview,
    "Queue": queue,
    "New ticket": submit,
    "Approvals": approvals,
    "Activity": activity,
    "Reports": reports,
    "Evaluation": evaluation,
    "Controls": controls,
}

with st.sidebar:
    st.header("Harbor & Co.")
    st.caption("Support operations")
    choice = st.radio("Section", list(PAGES), label_visibility="collapsed")
    parsed = urlparse(api_base_url())
    port = f":{parsed.port}" if parsed.port else ""
    st.caption(f"{parsed.scheme}://{parsed.hostname or 'localhost'}{port}")

try:
    PAGES[choice]()
except ApiError as exc:
    if exc.status_code == 0:
        st.error(exc.detail)
        st.caption("Start the API, then refresh this page.")
    else:
        st.error(f"The API returned an error: {exc.detail}")
