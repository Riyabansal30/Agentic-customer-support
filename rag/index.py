"""Build the persistent Chroma index of company policy chunks."""

import chromadb

from rag.config import CHROMA_DIR, COLLECTION_NAME, EMBEDDING_MODEL
from rag.corpus import PolicyChunk, load_policy_chunks
from rag.embeddings import embed_texts


def build_index() -> int:
    """Replace the policy collection with the current documents. Returns the chunk count."""
    chunks = load_policy_chunks()
    if not chunks:
        raise RuntimeError("No policy documents were found in rag/policies.")
    _ids = [chunk.chunk_id for chunk in chunks]
    if len(_ids) != len(set(_ids)):
        raise RuntimeError("Policy chunk identifiers are not unique.")

    CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    existing = {collection.name for collection in client.list_collections()}
    if COLLECTION_NAME in existing:
        client.delete_collection(COLLECTION_NAME)
    collection = client.create_collection(
        name=COLLECTION_NAME,
        metadata={"hnsw:space": "cosine", "embedding_model": EMBEDDING_MODEL},
    )
    embeddings = embed_texts([chunk.text for chunk in chunks])
    collection.add(
        ids=[chunk.chunk_id for chunk in chunks],
        documents=[chunk.text for chunk in chunks],
        embeddings=embeddings,
        metadatas=[_metadata(chunk) for chunk in chunks],
    )
    return collection.count()


def _metadata(chunk: PolicyChunk) -> dict[str, str]:
    return {
        "source_document": chunk.source_document,
        "document_title": chunk.document_title,
        "section_title": chunk.section_title,
        "chunk_id": chunk.chunk_id,
    }
