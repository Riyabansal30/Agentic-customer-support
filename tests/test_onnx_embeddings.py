"""ONNX MiniLM embeddings and lazy API imports. These tests do not call Gemini."""

import math
import subprocess
import sys
from pathlib import Path

import pytest

from rag.config import DEFAULT_MAX_DISTANCE, DEFAULT_TOP_K, EMBEDDING_DIMENSION
from rag.embeddings import embed_texts
from rag.retrieve import retrieve

ROOT = Path(__file__).resolve().parents[1]
BASELINE_QUERIES = (
    "The customer was charged twice. How do we refund the extra payment?",
    "Is this purchase eligible for a refund under the refund policy?",
    "Can we cancel an order that is still pending and has not shipped?",
    "The shipment is delayed and the package is still in transit.",
    "How do I bake sourdough bread at home?",
    "refund policy",
)
BASELINE_RETRIEVAL = {
    "The customer was charged twice. How do we refund the extra payment?": [
        "duplicate-payment-procedure#what-not-to-do#01",
        "customer-support-faqs#was-i-charged-twice#01",
        "duplicate-payment-procedure#refund-of-the-extra-charge#01",
        "duplicate-payment-procedure#how-to-verify-the-duplicate-charge#01",
    ],
    "Is this purchase eligible for a refund under the refund policy?": [
        "refund-policy#non-refundable-goods#01",
        "refund-policy#eligible-refund-reasons#01",
        "refund-policy#overview#01",
        "refund-policy#eligibility-window#01",
    ],
    "Can we cancel an order that is still pending and has not shipped?": [
        "customer-support-faqs#can-i-cancel-my-order#01",
        "order-cancellation-policy#when-cancellation-is-allowed#01",
        "order-cancellation-policy#how-to-handle-the-request#01",
        "order-cancellation-policy#when-cancellation-is-not-allowed#01",
    ],
    "The shipment is delayed and the package is still in transit.": [
        "customer-support-faqs#where-is-my-package-and-why-is-it-late#01",
        "delivery-and-delayed-shipment-policy#delayed-delivery#01",
        "delivery-and-delayed-shipment-policy#long-delay-and-missing-delivery#01",
        "delivery-and-delayed-shipment-policy#what-support-may-say#01",
    ],
    "How do I bake sourdough bread at home?": [],
    "refund policy": [
        "refund-policy#overview#01",
        "payment-policy#refunds-of-a-payment#01",
        "refund-policy#non-refundable-goods#01",
        "refund-policy#eligibility-window#01",
    ],
}


def test_embeddings_are_384_dimensional_and_normalized():
    vectors = embed_texts(["refund policy", "cancel a pending order"])
    assert len(vectors) == 2
    for vector in vectors:
        assert len(vector) == EMBEDDING_DIMENSION
        norm = math.sqrt(sum(value * value for value in vector))
        assert norm == pytest.approx(1.0, abs=1e-5)


def test_retrieval_matches_existing_pytorch_index():
    index = ROOT / "data" / "chroma" / "chroma.sqlite3"
    if not index.exists():
        pytest.skip("The local Chroma index is not present.")
    assert DEFAULT_TOP_K == 4
    assert DEFAULT_MAX_DISTANCE == 0.75
    for query in BASELINE_QUERIES:
        result = retrieve(query, top_k=DEFAULT_TOP_K, max_distance=DEFAULT_MAX_DISTANCE)
        assert [match.chunk_id for match in result.matches] == BASELINE_RETRIEVAL[query]


def test_api_import_does_not_load_embedding_stack():
    script = (
        "import sys\n"
        "import app.main\n"
        "loaded = [name for name in "
        "('torch', 'sentence_transformers', 'chromadb', 'onnxruntime', 'rag.retrieve', 'rag.embeddings') "
        "if name in sys.modules]\n"
        "print(','.join(loaded))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == ""


def test_worker_import_does_not_load_embedding_stack():
    script = (
        "import sys\n"
        "import worker.runner\n"
        "loaded = [name for name in "
        "('torch', 'sentence_transformers', 'chromadb', 'onnxruntime', 'rag.retrieve', 'rag.embeddings') "
        "if name in sys.modules]\n"
        "print(','.join(loaded))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == ""
