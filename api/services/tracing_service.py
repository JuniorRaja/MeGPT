"""Langfuse Cloud tracing over OpenTelemetry (OTLP/HTTP JSON).

Langfuse shut down the old /api/public/ingestion API on 2026-11-16 for traces
and generations. Spans now go to /api/public/otel/v1/traces, with Langfuse's
`langfuse.*` span attributes. Scores still use the ingestion API (still allowed).

One trace per chat request: a root span ("chat", holds the trace input/output)
plus one child generation per LLM call (judge + answer). Langfuse reads trace
name and session from each span, so generations wait until trace() gives them,
then all spans go out together. Later generations (follow-ups) reuse them. Fire-and-forget:
tracing never blocks or breaks a chat. Disabled when LANGFUSE_PUBLIC_KEY /
SECRET_KEY are empty.
"""
import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx

from config import settings

logger = logging.getLogger(__name__)

_OTEL_PATH = "/api/public/otel/v1/traces"
_SCORE_PATH = "/api/public/ingestion"
_KIND_INTERNAL = 1
_STATUS_ERROR = 2


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _nanos(ts: datetime) -> str:
    return str(int(ts.timestamp() * 1_000_000_000))


def new_trace_id() -> str:
    """32 hex chars: a valid OpenTelemetry trace id, used as-is by Langfuse."""
    return uuid.uuid4().hex


def _trace_hex(trace_id: str) -> str:
    return trace_id.replace("-", "").lower()


def _root_span_id(trace_id: str) -> str:
    return _trace_hex(trace_id)[:16]


def _new_span_id() -> str:
    return uuid.uuid4().hex[:16]


def _json(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, default=str, ensure_ascii=False)


def _attr(key: str, value: Any) -> dict[str, Any]:
    """String attribute; non-strings are JSON-encoded (as the Langfuse SDK does)."""
    return {"key": key, "value": {"stringValue": _json(value)}}


def _str_array(key: str, values: list[str]) -> dict[str, Any]:
    return {"key": key, "value": {"arrayValue": {"values": [{"stringValue": v} for v in values]}}}


def _metadata_attrs(prefix: str, metadata: dict[str, Any] | None) -> list[dict[str, Any]]:
    # Langfuse decodes one JSON value per metadata key.
    return [
        {"key": f"{prefix}.{k}", "value": {"stringValue": json.dumps(v, default=str, ensure_ascii=False)}}
        for k, v in (metadata or {}).items()
    ]


class TracingService:
    def __init__(self) -> None:
        self._pending: set[asyncio.Task] = set()
        # trace_id -> generation spans waiting for trace() (name + session).
        self._waiting: dict[str, list[dict[str, Any]]] = {}
        # trace_id -> trace-level attributes, for generations sent after trace().
        self._done: dict[str, list[dict[str, Any]]] = {}

    @property
    def enabled(self) -> bool:
        return bool(settings.langfuse_public_key and settings.langfuse_secret_key)

    def _url(self, path: str) -> str:
        return f"{settings.langfuse_host.rstrip('/')}{path}"

    async def _post(self, path: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    self._url(path),
                    auth=(settings.langfuse_public_key, settings.langfuse_secret_key),
                    json=payload,
                    headers=headers,
                )
            if resp.status_code == 207:
                errors = resp.json().get("errors") or []
                if errors:
                    logger.warning("Langfuse rejected %d event(s): %s", len(errors), errors[:2])
            elif not resp.is_success:
                logger.warning("Langfuse %s %s: %s", path, resp.status_code, resp.text[:200])
            elif path == _OTEL_PATH:
                partial = (resp.json() or {}).get("partialSuccess") or {}
                if partial.get("rejectedSpans"):
                    logger.warning("Langfuse rejected spans: %s", partial)
        except Exception as exc:  # never let tracing break a request
            logger.warning("Langfuse export failed: %s", exc)

    def _fire(self, path: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        if not self.enabled:
            return
        try:
            task = asyncio.get_running_loop().create_task(self._post(path, payload, headers))
        except RuntimeError:
            return
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    def _export(self, spans: list[dict[str, Any]]) -> None:
        if not spans:
            return
        payload = {
            "resourceSpans": [{
                "resource": {"attributes": [_attr("service.name", "megpt-api")]},
                "scopeSpans": [{"scope": {"name": "megpt"}, "spans": spans}],
            }]
        }
        self._fire(_OTEL_PATH, payload, {"x-langfuse-ingestion-version": "4"})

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
        """Send the root span. Its input/output become the trace's input/output."""
        if not self.enabled:
            return
        end = _now()
        children = self._waiting.pop(trace_id, [])
        start_ns = min([int(c["startTimeUnixNano"]) for c in children] + [int(_nanos(end))])
        trace_attrs = [_attr("langfuse.trace.name", name), _attr("session.id", session_id)]
        if tags:
            trace_attrs.append(_str_array("langfuse.trace.tags", [t for t in tags if t]))
        trace_attrs += _metadata_attrs("langfuse.trace.metadata", metadata)
        attrs = [_attr("langfuse.observation.type", "span"), *trace_attrs]
        if input is not None:
            attrs.append(_attr("langfuse.observation.input", input))
        if output is not None:
            attrs.append(_attr("langfuse.observation.output", output))
        root = {
            "traceId": _trace_hex(trace_id),
            "spanId": _root_span_id(trace_id),
            "name": name,
            "kind": _KIND_INTERNAL,
            "startTimeUnixNano": str(start_ns),
            "endTimeUnixNano": _nanos(end),
            "attributes": attrs,
        }
        for child in children:
            child["attributes"] += trace_attrs
        if len(self._done) > 500:
            self._done.clear()
        self._done[trace_id] = trace_attrs
        self._export([root, *children])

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
        if not self.enabled:
            return
        attrs = [
            _attr("langfuse.observation.type", "generation"),
            _attr("langfuse.observation.model.name", model),
            _attr("langfuse.observation.input", input),
            _attr("langfuse.observation.usage_details", {"input": tokens_in, "output": tokens_out}),
            _attr("langfuse.observation.cost_details", {"total": cost_usd}),
        ]
        if output is not None:
            attrs.append(_attr("langfuse.observation.output", output))
        if provider:
            attrs += _metadata_attrs("langfuse.observation.metadata", {"provider": provider})
        span: dict[str, Any] = {
            "traceId": _trace_hex(trace_id),
            "spanId": _new_span_id(),
            "parentSpanId": _root_span_id(trace_id),
            "name": name,
            "kind": _KIND_INTERNAL,
            "startTimeUnixNano": _nanos(start),
            "endTimeUnixNano": _nanos(end),
            "attributes": attrs,
        }
        if error:
            attrs.append(_attr("langfuse.observation.level", "ERROR"))
            attrs.append(_attr("langfuse.observation.status_message", error[:500]))
            span["status"] = {"code": _STATUS_ERROR, "message": error[:500]}
        if trace_id in self._done:  # trace already sent: send now with its attributes
            span["attributes"] += self._done[trace_id]
            self._export([span])
            return
        if len(self._waiting) > 200:  # traces that never finished: send them as they are
            self._flush_waiting()
        self._waiting.setdefault(trace_id, []).append(span)

    def score(self, trace_id: str, *, name: str, value: float, comment: str = "") -> None:
        """Attach a numeric score (e.g. an eval result) to a trace."""
        body: dict[str, Any] = {"id": str(uuid.uuid4()), "traceId": _trace_hex(trace_id), "name": name, "value": value}
        if comment:
            body["comment"] = comment[:500]
        event = {"id": str(uuid.uuid4()), "timestamp": _now().isoformat(), "type": "score-create", "body": body}
        self._fire(_SCORE_PATH, {"batch": [event]})

    def _flush_waiting(self) -> None:
        waiting, self._waiting = self._waiting, {}
        for spans in waiting.values():
            self._export(spans)

    async def flush(self) -> None:
        self._flush_waiting()
        if self._pending:
            await asyncio.gather(*list(self._pending), return_exceptions=True)


tracing_service = TracingService()
