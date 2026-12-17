import streamlit as st

from client import request
from components import pill


def render() -> None:
    st.title("System controls")
    st.caption("Pause and resume use the same switch as python -m worker pause.")
    state = request("GET", "/worker")
    st.markdown(f"Worker intake is {pill(state['state'])}.", unsafe_allow_html=True)
    st.write(
        "Pausing stops the worker from claiming new tickets. It does not stop the process, "
        "and it does not decide an approval."
    )
    pause, resume = st.columns(2)
    if pause.button("Pause worker", disabled=state["paused"]):
        updated = request("POST", "/worker/pause")
        st.success(f"Worker is {updated['state']}.")
        st.rerun()
    if resume.button("Resume worker", type="primary", disabled=not state["paused"]):
        updated = request("POST", "/worker/resume")
        st.success(f"Worker is {updated['state']}.")
        st.rerun()
