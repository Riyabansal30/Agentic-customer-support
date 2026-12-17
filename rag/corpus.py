"""Load demo policy files and split them on document and section boundaries."""

import re
from dataclasses import dataclass
from pathlib import Path

from rag.config import CHUNK_OVERLAP_CHARS, MAX_CHUNK_CHARS, POLICIES_DIR


@dataclass(frozen=True)
class PolicyChunk:
    chunk_id: str
    text: str
    source_document: str
    document_title: str
    section_title: str


def clean_text(text: str) -> str:
    """Normalize line endings and blank lines without changing the wording."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in normalized.split("\n")]
    cleaned = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return slug or "section"


def _split_body(body: str) -> list[str]:
    if len(body) <= MAX_CHUNK_CHARS:
        return [body]
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", body) if part.strip()]
    pieces: list[str] = []
    current = ""
    for paragraph in paragraphs:
        candidate = paragraph if not current else f"{current}\n\n{paragraph}"
        if len(candidate) <= MAX_CHUNK_CHARS:
            current = candidate
            continue
        if current:
            pieces.append(current)
            overlap = current[-CHUNK_OVERLAP_CHARS:]
            current = f"{overlap}\n\n{paragraph}".strip()
        else:
            start = 0
            while start < len(paragraph):
                pieces.append(paragraph[start : start + MAX_CHUNK_CHARS])
                if start + MAX_CHUNK_CHARS >= len(paragraph):
                    break
                start += MAX_CHUNK_CHARS - CHUNK_OVERLAP_CHARS
            current = ""
    if current:
        pieces.append(current.strip())
    return [piece for piece in pieces if piece]


def _sections(text: str, filename: str) -> list[tuple[str, str, str]]:
    document_title = filename
    preamble: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    current_title: str | None = None
    current_lines: list[str] = []
    for line in text.split("\n"):
        if line.startswith("# ") and not line.startswith("## "):
            document_title = line[2:].strip() or document_title
            continue
        if line.startswith("## "):
            if current_title is not None:
                sections.append((current_title, current_lines))
            current_title = line[3:].strip() or "Section"
            current_lines = []
            continue
        if current_title is None:
            preamble.append(line)
        else:
            current_lines.append(line)
    if current_title is not None:
        sections.append((current_title, current_lines))

    parsed: list[tuple[str, str, str]] = []
    intro = "\n".join(preamble).strip()
    if intro:
        parsed.append((document_title, "Overview", intro))
    for title, lines in sections:
        body = "\n".join(lines).strip()
        if body:
            parsed.append((document_title, title, body))
    return parsed


def load_policy_chunks(policies_dir: Path | None = None) -> list[PolicyChunk]:
    directory = policies_dir or POLICIES_DIR
    paths = sorted(path for path in directory.glob("*.md") if path.is_file())
    chunks: list[PolicyChunk] = []
    for path in paths:
        parsed = _sections(clean_text(path.read_text(encoding="utf-8")), path.name)
        for document_title, section_title, body in parsed:
            parts = _split_body(body)
            for index, part in enumerate(parts, start=1):
                chunk_id = f"{path.stem}#{_slug(section_title)}#{index:02d}"
                text = f"{document_title}\nSection: {section_title}\n\n{part}"
                chunks.append(
                    PolicyChunk(
                        chunk_id=chunk_id,
                        text=text,
                        source_document=path.name,
                        document_title=document_title,
                        section_title=section_title,
                    )
                )
    return chunks
