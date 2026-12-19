"""Local paths and retrieval defaults for the policy index."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
POLICIES_DIR = PROJECT_ROOT / "rag" / "policies"
CHROMA_DIR = PROJECT_ROOT / "data" / "chroma"
COLLECTION_NAME = "company_policies"
EMBEDDING_MODEL = "all-MiniLM-L6-v2"
EMBEDDING_REPO = "sentence-transformers/all-MiniLM-L6-v2"
EMBEDDING_DIMENSION = 384
MAX_SEQ_LENGTH = 256
DEFAULT_TOP_K = 4
# Cosine distance in Chroma. Lower is closer. This drops unrelated matches.
DEFAULT_MAX_DISTANCE = 0.75
MAX_CHUNK_CHARS = 1200
CHUNK_OVERLAP_CHARS = 150
