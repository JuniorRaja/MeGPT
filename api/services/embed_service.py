import asyncio

from config import settings

# nomic-embed-text v1.5 is trained with task prefixes. Without them, question
# and answer vectors land in different places and similarity drops.
QUERY_PREFIX = "search_query: "
DOCUMENT_PREFIX = "search_document: "


class EmbedService:
    """Loads the fastembed model on first use, so importing this module (for
    tests or scripts) doesn't download a model."""

    def __init__(self) -> None:
        self._model = None

    def _get_model(self):
        if self._model is None:
            from fastembed import TextEmbedding

            self._model = TextEmbedding(model_name=settings.embed_model)
        return self._model

    def _prefixes(self) -> tuple[str, str]:
        if "nomic" in settings.embed_model.lower():
            return QUERY_PREFIX, DOCUMENT_PREFIX
        return "", ""

    async def embed_query(self, text: str) -> list[float]:
        prefix, _ = self._prefixes()
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None, lambda: list(self._get_model().embed([prefix + text]))[0].tolist()
        )

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        _, prefix = self._prefixes()
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None, lambda: [v.tolist() for v in self._get_model().embed([prefix + t for t in texts])]
        )

    async def warm_up(self) -> None:
        await self.embed_query("warm up")


embed_service = EmbedService()
