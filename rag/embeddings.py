"""Local all-MiniLM-L6-v2 embeddings using ONNX Runtime.

The transformer runs from the official ONNX export. Mean pooling and L2
normalization match the SentenceTransformers pipeline that built the existing
Chroma index. PyTorch is not imported.
"""

from pathlib import Path

import numpy as np
import onnxruntime as ort
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer

from rag.config import EMBEDDING_DIMENSION, EMBEDDING_REPO, MAX_SEQ_LENGTH

_session: ort.InferenceSession | None = None
_tokenizer: Tokenizer | None = None


def load_embedding_assets() -> tuple[Path, Path]:
    """Download the ONNX model and tokenizer into the Hugging Face cache."""
    try:
        model_path = Path(hf_hub_download(repo_id=EMBEDDING_REPO, filename="onnx/model.onnx"))
        tokenizer_path = Path(hf_hub_download(repo_id=EMBEDDING_REPO, filename="tokenizer.json"))
    except Exception as exc:
        raise RuntimeError(
            "The all-MiniLM-L6-v2 ONNX model or tokenizer could not be obtained."
        ) from exc
    if not model_path.is_file() or not tokenizer_path.is_file():
        raise RuntimeError("The all-MiniLM-L6-v2 ONNX model or tokenizer is missing.")
    return model_path, tokenizer_path


def get_embedding_model() -> tuple[ort.InferenceSession, Tokenizer]:
    global _session, _tokenizer
    if _session is None or _tokenizer is None:
        model_path, tokenizer_path = load_embedding_assets()
        tokenizer = Tokenizer.from_file(str(tokenizer_path))
        pad_id = tokenizer.token_to_id("[PAD]")
        tokenizer.enable_truncation(max_length=MAX_SEQ_LENGTH)
        tokenizer.enable_padding(pad_id=0 if pad_id is None else pad_id, pad_token="[PAD]")
        _tokenizer = tokenizer
        _session = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
    return _session, _tokenizer


def embed_texts(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    session, tokenizer = get_embedding_model()
    encoded = tokenizer.encode_batch(texts)
    feeds = {
        "input_ids": np.asarray([item.ids for item in encoded], dtype=np.int64),
        "attention_mask": np.asarray([item.attention_mask for item in encoded], dtype=np.int64),
        "token_type_ids": np.asarray([item.type_ids for item in encoded], dtype=np.int64),
    }
    hidden = session.run(["last_hidden_state"], feeds)[0]
    mask = feeds["attention_mask"].astype(np.float32)[..., None]
    pooled = (hidden * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1e-9, None)
    norms = np.linalg.norm(pooled, axis=1, keepdims=True)
    vectors = pooled / np.clip(norms, 1e-12, None)
    if vectors.shape[1] != EMBEDDING_DIMENSION:
        raise RuntimeError(
            f"Expected {EMBEDDING_DIMENSION}-dimension embeddings, got {vectors.shape[1]}."
        )
    return vectors.astype(np.float32).tolist()
