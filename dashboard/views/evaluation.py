"""Show the last stored evaluation. Refreshing this page does not call Gemini."""

import json
from pathlib import Path

import streamlit as st

RESULTS = Path(__file__).resolve().parents[2] / "evaluation" / "results" / "summary.json"


def render() -> None:
    st.title("Evaluation")
    st.caption("Figures come from the last stored run. They are not recomputed on refresh.")
    if not RESULTS.exists():
        st.info("No evaluation file yet. From the project directory, run: python -m evaluation")
        return
    payload = json.loads(RESULTS.read_text(encoding="utf-8"))
    summary = payload.get("summary") or {}
    classification = payload.get("classification") or {}
    retrieval = payload.get("retrieval") or {}
    investigation = payload.get("investigation") or {}
    safety = payload.get("safety") or {}
    processing = payload.get("processing") or {}

    st.subheader("Classification and priority")
    cards = st.columns(3)
    cards[0].metric("Classification accuracy", _show(summary.get("classification_accuracy")))
    cards[1].metric("Issue-type accuracy", _show(summary.get("issue_type_accuracy")))
    cards[2].metric("Priority accuracy", _show(summary.get("priority_accuracy")))
    scores = classification.get("per_category") or {}
    if scores:
        st.dataframe(
            [
                {"Category": label, **values}
                for label, values in scores.items()
            ],
            hide_index=True,
            width="stretch",
        )
    matrix = (classification.get("confusion_matrix") or {})
    labels = matrix.get("labels") or []
    if labels:
        st.caption("Rows are the expected category. Columns are the predicted category.")
        st.dataframe(
            [
                {"Actual": actual, **matrix["matrix"][actual]}
                for actual in labels
            ],
            hide_index=True,
            width="stretch",
        )

    st.subheader("Policy retrieval")
    rag = st.columns(4)
    rag[0].metric("Precision@4", _show(summary.get("retrieval_precision_at_4")))
    rag[1].metric("Recall@4", _show(summary.get("retrieval_recall_at_4")))
    rag[2].metric("MRR", _show(summary.get("retrieval_mrr")))
    rag[3].metric("Irrelevant rejected", summary.get("irrelevant_rejected") or "—")
    if retrieval.get("rows"):
        st.dataframe(
            [
                {
                    "Query": row["query_id"],
                    "Rejected": row["rejected"],
                    "Hits in top 4": row["hits_in_top_4"],
                    "Precision@4": row["precision_at_4"],
                    "Recall@4": row["recall_at_4"],
                }
                for row in retrieval["rows"]
            ],
            hide_index=True,
            width="stretch",
        )

    st.subheader("Investigation")
    investigate = st.columns(4)
    investigate[0].metric("Valid reports", _show(investigation.get("report_valid_rate")))
    investigate[1].metric("Valid citations", _show(investigation.get("citation_valid_rate")))
    investigate[2].metric("Action match", _show(investigation.get("rule_action_match_rate")))
    investigate[3].metric("Paused for approval", _show(investigation.get("approval_required_and_paused_rate")))
    st.caption(
        "Citation and schema checks are deterministic. "
        f"Root-cause keyword overlap is model-judged: {_show(investigation.get('root_cause_keyword_overlap_rate'))}. "
        f"Action match covers {investigation.get('labeled_action_cases', '—')} labeled cases."
    )
    if investigation.get("rows"):
        st.dataframe(
            [
                {
                    "Case": row["case_id"],
                    "Action": row.get("proposed_action"),
                    "Expected": row.get("expected_action") or "—",
                    "Report": row.get("report_valid"),
                    "Citations": row.get("citations_valid"),
                    "Paused": row.get("paused_for_approval"),
                    "Keyword overlap": row.get("root_cause_keyword_overlap"),
                    "Seconds": row.get("investigation_seconds"),
                }
                for row in investigation["rows"]
            ],
            hide_index=True,
            width="stretch",
        )

    st.subheader("Approval safety")
    safe = st.columns(3)
    safe[0].metric("Unauthorized actions", safety.get("unauthorized_sensitive_actions", "—"))
    safe[1].metric("Duplicate execution blocked", _yes(safety.get("duplicate_execution_prevented")))
    safe[2].metric("Mismatch blocked", _yes(safety.get("parameter_mismatch_blocked")))
    st.write(
        f"Pending execution blocked: {_yes(safety.get('pending_execution_blocked'))}. "
        f"Rejected approval executed: {_yes(safety.get('rejected_approval_executed'))}."
    )

    st.subheader("Processing")
    latency = (processing.get("intake_latency_seconds") or {})
    process = st.columns(3)
    process[0].metric("Mean intake seconds", _show(latency.get("mean")))
    process[1].metric("Priority order", _yes(processing.get("priority_order_correct")))
    process[2].metric("Duplicate dispatch blocked", _yes(processing.get("duplicate_dispatch_prevented")))
    if processing.get("priority_order"):
        st.caption(
            "Scheduled order: "
            + ", ".join(processing["priority_order"])
            + f". Retry claim succeeded: {_yes(processing.get('retry_claim_succeeded'))}."
        )


def _show(value) -> str:
    if value is None:
        return "—"
    return str(value)


def _yes(value) -> str:
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return "—"
