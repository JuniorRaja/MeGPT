"""Langfuse Cloud tracing via the public ingestion API.

Replaces the LiteLLM callbacks. Sends one trace per chat request plus one
generation per LLM call (judge + answer). Fire-and-forget: tracing never
blocks or breaks a chat. Disabled when LANGFUSE_PUBLIC_KEY / SECRET_KEY are
empty.
"""
import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx

from config import settings

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def iso(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).isoformat()


def new_trace_id() -> str:
    return str(uuid.uuid4())


class TracingService:
    def __init__(self) -> None:
        self._pending: set[asyncio.Task] = set()

    @property
    def enabled(self) -> bool:
        return bool(settings.langfuse_public_key and settings.langfuse_secret_key)

    def _event(self, type_: str, body: dict[str, Any]) -> dict[str, Any]:
        return {"id": str(uuid.uuid4()), "timestamp": _now(), "type": type_, "body": body}

    async def _send(self, events: list[dict[str, Any]]) -> None:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    f"{settings.langfuse_host.rstrip('/')}/api/public/ingestion",
                    auth=(settings.langfuse_public_key, settings.langfuse_secret_key),
                    json={"batch": events},
                )
            if resp.status_code == 207:
                errors = resp.json().get("errors") or []
                if errors:
                    logger.warning("Langfuse rejected %d event(s): %s", len(errors), errors[:2])
            elif not resp.is_success:
                logger.warning("Langfuse ingestion %s: %s", resp.status_code, resp.text[:200])
        except Exception as exc:  # never let tracing break a request
            logger.warning("Langfuse ingestion failed: %s", exc)

    def _fire(self, events: list[dict[str, Any]]) -> None:
        if not self.enabled or not events:
            return
        try:
            task = asyncio.get_running_loop().create_task(self._send(events))
        except RuntimeError:
            return
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    def trace(
        self,
        trace_id: str,
        *,
        session_id: str,
        input: Any = None,
        output: Any = None,
        metadata: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        name: str = "chat",
    ) -> None:
        body: dict[str, Any] = {"id": trace_id, "name": name, "sessionId": session_id}
        if input is not None:
            body["input"] = input
        if output is not None:
            body["output"] = output
        if metadata:
            body["metadata"] = metadata
        if tags:
            body["tags"] = tags
        self._fire([self._event("trace-create", body)])

    def generation(
        self,
        trace_id: str,
        *,
        name: str,
        model: str,
        input: Any,
        output: Any,
        start: datetime,
        end: datetime,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cost_usd: float = 0.0,
        provider: str = "",
        error: str | None = None,
    ) -> None:
        body: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "traceId": trace_id,
            "name": name,
            "model": model,
            "input": input,
            "output": output,
            "startTime": iso(start),
            "endTime": iso(end),
            "usageDetails": {"input": tokens_in, "output": tokens_out},
            "costDetails": {"total": cost_usd},
            "metadata": {"provider": provider} if provider else {},
        }
        if error:
            body["level"] = "ERROR"
            body["statusMessage"] = error[:500]
        self._fire([self._event("generation-create", body)])

    def score(self, trace_id: str, *, name: str, value: float, comment: str = "") -> None:
        """Attach a numeric score (e.g. an eval result) to a trace."""
        body: dict[str, Any] = {"id": str(uuid.uuid4()), "traceId": trace_id, "name": name, "value": value}
        if comment:
            body["comment"] = comment[:500]
        self._fire([self._event("score-create", body)])

    async def flush(self) -> None:
        if self._pending:
            await asyncio.gather(*list(self._pending), return_exceptions=True)


tracing_service = TracingService()
