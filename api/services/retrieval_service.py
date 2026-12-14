"""Hybrid retrieval: meaning search (Qdrant) + keyword search (BM25), fused with RRF."""
import asyncio
from dataclasses import dataclass, field

from config import settings
from services.bm25_service import bm25_service, reciprocal_rank_fusion
from services.embed_service import embed_service
from services.qdrant_service import qdrant_service

# The judge's topic nudges matching chunks up instead of hiding everything
# else. "about" and "learning" chunks used to vanish whenever a topic was set.
INTENT_CATEGORIES: dict[str, set[str]] = {
    "career": {"career"},
    "tech": {"tech", "learning"},
    "projects": {"projects"},
    "personal": {"personal", "about"},
    "contact": {"contact"},
}
INTENT_BOOST = 0.03

CANDIDATES = 15


@dataclass
class Retrieved:
    chunks: list[tuple[str, float, dict]] = field(default_factory=list)
    low_confidence: bool = True
    best_semantic: float = 0.0
    keyword_hit: bool = False


def boost_by_intent(hits: list[tuple[str, float, dict]], intent: str) -> list[tuple[str, float, dict]]:
    wanted = INTENT_CATEGORIES.get(intent)
    if not wanted:
        return hits
    boosted = [
        (text, score + (INTENT_BOOST if meta.get("category") in wanted else 0.0), meta)
        for text, score, meta in hits
    ]
    boosted.sort(key=lambda h: h[1], reverse=True)
    return boosted


def is_low_confidence(best_semantic: float, keyword_hit: bool, min_score: float | None = None) -> bool:
    """Confidence comes from the raw meaning-search score, not the fused RRF
    score (RRF tops out at about 0.033, so a 0.25 cut-off flagged every answer).
    A strong keyword match alone also counts as confident."""
    min_score = settings.retrieval_min_score if min_score is None else min_score
    return best_semantic < min_score and not keyword_hit


async def retrieve(query: str, intent: str = "general", top_k: int | None = None,
                   alt_query: str | None = None) -> Retrieved:
    """Hybrid search. With alt_query (the visitor's raw words when `query` is the
    guard's rewrite), the raw words also get a keyword search, so a paraphrase
    ("bad at" -> "not strong") can't wash out the words the visitor used. Meaning
    search stays on `query` alone: raw follow-ups like "and before that?" are noise."""
    top_k = top_k or settings.retrieval_top_k
    vector = await embed_service.embed_query(query)
    semantic, keyword = await asyncio.gather(
        qdrant_service.search_with_scores(vector, limit=CANDIDATES),
        asyncio.to_thread(bm25_service.search, query, CANDIDATES),
    )
    rankings = [boost_by_intent(semantic, intent), keyword]
    if alt_query and alt_query.strip().lower() != query.strip().lower():
        rankings.append(await asyncio.to_thread(bm25_service.search, alt_query, CANDIDATES))
    best_semantic = semantic[0][1] if semantic else 0.0
    keyword_hit = bool(keyword)
    fused = reciprocal_rank_fusion(rankings, k=60, top_n=top_k)
    return Retrieved(
        chunks=fused,
        low_confidence=not fused or is_low_confidence(best_semantic, keyword_hit),
        best_semantic=best_semantic,
        keyword_hit=keyword_hit,
    )
