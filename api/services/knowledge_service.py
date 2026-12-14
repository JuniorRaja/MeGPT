"""Turning knowledge entries into searchable chunks.

One place for chunking, embedding, storing and refreshing the keyword index,
used by the /ingest endpoint and scripts/reindex.py.
"""
import logging
import re
from typing import Any

from services.bm25_service import bm25_service, load_persona
from services.embed_service import embed_service
from services.qdrant_service import qdrant_service

logger = logging.getLogger(__name__)

# Small chunks keep one topic per chunk, so a question pulls the paragraph that
# answers it rather than a 500-word wall where the answer is one line.
CHUNK_WORDS = 180
OVERLAP_WORDS = 30


def title_for(source: str, title: str | None = None) -> str:
    if title:
        return title.strip()
    return source.replace("_", " ").replace("-", " ").strip().capitalize()


def split_into_chunks(text: str, chunk_words: int = CHUNK_WORDS, overlap: int = OVERLAP_WORDS) -> list[str]:
    """Split on paragraphs first, then pack paragraphs into chunks of about
    chunk_words. A paragraph longer than that is cut into overlapping windows."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    pieces: list[str] = []
    for para in paragraphs:
        words = para.split()
        if len(words) <= chunk_words:
            pieces.append(para)
            continue
        start = 0
        while start < len(words):
            end = min(start + chunk_words, len(words))
            pieces.append(" ".join(words[start:end]))
            if end == len(words):
                break
            start = end - overlap

    chunks: list[str] = []
    current: list[str] = []
    count = 0
    for piece in pieces:
        n = len(piece.split())
        if current and count + n > chunk_words:
            chunks.append("\n\n".join(current))
            current, count = [], 0
        current.append(piece)
        count += n
    if current:
        chunks.append("\n\n".join(current))
    return chunks


def build_chunks(
    text: str,
    source: str,
    category: str,
    title: str | None = None,
    questions: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Chunks ready to store. "text" is what the model reads (with a title line
    so it knows what the chunk is about); "search_text" adds the example
    questions so short questions match by keyword too."""
    heading = title_for(source, title)
    q_line = " ".join(questions or [])
    out = []
    for i, chunk in enumerate(split_into_chunks(text)):
        body = f"{heading}: {chunk}"
        out.append(
            {
                "text": body,
                "search_text": f"{body} {q_line}".strip(),
                "source": source,
                "category": category,
                "title": heading,
                "chunk_index": i,
            }
        )
    return out


async def store_chunks(chunks: list[dict[str, Any]], replace_source: str | None = None) -> int:
    if not chunks:
        return 0
    if replace_source:
        await qdrant_service.delete_source(replace_source)
    vectors = await embed_service.embed_documents([c["search_text"] for c in chunks])
    metadatas = [{k: v for k, v in c.items() if k != "text"} for c in chunks]
    return await qdrant_service.upsert(
        vectors=vectors, texts=[c["text"] for c in chunks], metadatas=metadatas
    )


async def refresh_keyword_index() -> int:
    """Rebuild keyword search from everything in Qdrant. Falls back to
    persona.json when Qdrant is empty or unreachable."""
    try:
        docs = await qdrant_service.all_payloads()
    except Exception as exc:
        logger.warning("Keyword index: Qdrant unreachable (%s), using persona.json", exc)
        docs = []
    if not docs:
        docs = [
            c
            for e in load_persona()
            for c in build_chunks(e["text"], e["source"], e["category"], e.get("title"), e.get("questions"))
        ]
    bm25_service.load(docs)
    logger.info("Keyword index loaded with %d chunks", bm25_service.n)
    return bm25_service.n
