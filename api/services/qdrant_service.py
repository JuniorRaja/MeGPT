import uuid
from typing import Any

from qdrant_client import AsyncQdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    FilterSelector,
    MatchValue,
    PointStruct,
    VectorParams,
)

from config import settings


def point_id(meta: dict[str, Any]) -> str:
    """Stable id from source + chunk index, so re-ingesting a source overwrites
    its chunks instead of adding duplicates. Falls back to random without a source."""
    source = meta.get("source")
    if not source:
        return str(uuid.uuid4())
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"megpt:{source}:{meta.get('chunk_index', 0)}"))


class QdrantService:
    def __init__(self) -> None:
        self.client = AsyncQdrantClient(url=settings.qdrant_url)
        self.collection = settings.qdrant_collection
        self.dim = settings.embed_dim

    async def ensure_collection(self) -> None:
        existing = await self.client.get_collections()
        names = [c.name for c in existing.collections]
        if self.collection not in names:
            await self.client.create_collection(
                collection_name=self.collection,
                vectors_config=VectorParams(size=self.dim, distance=Distance.COSINE),
            )

    async def upsert(
        self,
        vectors: list[list[float]],
        texts: list[str],
        metadatas: list[dict[str, Any]],
    ) -> int:
        points = [
            PointStruct(
                id=point_id(meta),
                vector=vec,
                payload={"text": text, **meta},
            )
            for vec, text, meta in zip(vectors, texts, metadatas)
        ]
        await self.client.upsert(collection_name=self.collection, points=points)
        return len(points)

    async def search(self, query_vector: list[float], limit: int = 5) -> list[str]:
        results = await self.client.search(
            collection_name=self.collection,
            query_vector=query_vector,
            limit=limit,
            with_payload=True,
        )
        return [
            hit.payload.get("text", "")
            for hit in results
            if hit.payload
        ]

    async def search_with_scores(
        self,
        query_vector: list[float],
        limit: int = 15,
        category_filter: str | None = None,
    ) -> list[tuple[str, float, dict]]:
        query_filter = None
        if category_filter is not None and category_filter != "general":
            query_filter = Filter(
                must=[
                    FieldCondition(
                        key="category",
                        match=MatchValue(value=category_filter),
                    )
                ]
            )
        results = await self.client.search(
            collection_name=self.collection,
            query_vector=query_vector,
            limit=limit,
            with_payload=True,
            query_filter=query_filter,
        )
        hits = [
            (
                hit.payload.get("text", ""),
                hit.score,
                {
                    "source": hit.payload.get("source", ""),
                    "category": hit.payload.get("category", ""),
                },
            )
            for hit in results
            if hit.payload and hit.payload.get("text", "")
        ]
        hits.sort(key=lambda t: t[1], reverse=True)
        return hits

    async def delete_source(self, source: str) -> None:
        """Remove every chunk of one source (used before re-ingesting it)."""
        await self.client.delete(
            collection_name=self.collection,
            points_selector=FilterSelector(
                filter=Filter(must=[FieldCondition(key="source", match=MatchValue(value=source))])
            ),
        )

    async def all_payloads(self, page: int = 256) -> list[dict[str, Any]]:
        """Every stored chunk's payload. Used to build the keyword index."""
        payloads: list[dict[str, Any]] = []
        offset = None
        while True:
            points, offset = await self.client.scroll(
                collection_name=self.collection,
                limit=page,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            payloads.extend(p.payload for p in points if p.payload and p.payload.get("text"))
            if offset is None:
                return payloads

    async def recreate_collection(self) -> None:
        await self.client.delete_collection(self.collection)
        await self.client.create_collection(
            collection_name=self.collection,
            vectors_config=VectorParams(size=self.dim, distance=Distance.COSINE),
        )

    async def count(self) -> int:
        info = await self.client.get_collection(self.collection)
        return info.points_count or 0


qdrant_service = QdrantService()
