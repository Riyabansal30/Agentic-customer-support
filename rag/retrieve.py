"""Retrieve policy chunks for a natural-language support query."""

from dataclasses import dataclass

import chromadb

from rag.config import CHROMA_DIR, COLLECTION_NAME, DEFAULT_MAX_DISTANCE, DEFAULT_TOP_K
from rag.embeddings import embed_texts


@dataclass(frozen=True)
class PolicyMatch:
    text: str
    source_document: str
    section_title: str
    chunk_id: str
    distance: float


@dataclass(frozen=True)
class RetrievalResult:
    matches: list[PolicyMatch]
    message: str | None = None


def retrieve(
    query: str,
    *,
    top_k: int = DEFAULT_TOP_K,
    max_distance: float = DEFAULT_MAX_DISTANCE,
) -> RetrievalResult:
    """Return the closest policy chunks, or a message when nothing useful is available."""
    cleaned = query.strip()
    if not cleaned:
        return RetrievalResult(matches=[], message="Enter a policy question.")
    if top_k < 1:
        return RetrievalResult(matches=[], message="top-k must be at least 1.")

    collection = _open_collection()
    if collection is None or collection.count() == 0:
        return RetrievalResult(
            matches=[],
            message="The policy index is empty. Build it with: python -m rag index",
        )

    limit = min(top_k, collection.count())
    vector = embed_texts([cleaned])[0]
    found = collection.query(
        query_embeddings=[vector],
        n_results=limit,
        include=["documents", "metadatas", "distances"],
    )
    matches: list[PolicyMatch] = []
    documents = (found.get("documents") or [[]])[0]
    metadatas = (found.get("metadatas") or [[]])[0]
    distances = (found.get("distances") or [[]])[0]
    for document, metadata, distance in zip(documents, metadatas, distances, strict=False):
        if document is None or metadata is None or distance is None:
            continue
        if float(distance) > max_distance:
            continue
        matches.append(
            PolicyMatch(
                text=document,
                source_document=str(metadata.get("source_document") or ""),
                section_title=str(metadata.get("section_title") or ""),
                chunk_id=str(metadata.get("chunk_id") or ""),
                distance=float(distance),
            )
        )
    if not matches:
        return RetrievalResult(
            matches=[],
            message="No policy section was close enough to answer this query.",
        )
    return RetrievalResult(matches=matches)


def _open_collection():
    if not CHROMA_DIR.exists():
        return None
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    names = {collection.name for collection in client.list_collections()}
    if COLLECTION_NAME not in names:
        return None
    return client.get_collection(COLLECTION_NAME)
