import asyncio
import logging
from datetime import datetime, timezone

import httpx

from config import settings

logger = logging.getLogger(__name__)

_SESSIONS = "MeGPT_sessions"
_MESSAGES = "MeGPT_messages"

# "created" is an autodate field: PocketBase stamps it on insert.
# (The old schema used type "datetime", which PocketBase rejects, so the
# collections were never created on a fresh install.)
# We still send "created" on insert: an autodate field ignores it, and an
# older collection where "created" is a plain date field gets a value, so
# sorting by "created" keeps working on an existing PocketBase.
_COLLECTIONS: dict[str, list[dict]] = {
    _SESSIONS: [
        {"name": "session_id", "type": "text", "required": True},
        {"name": "title", "type": "text", "required": False},
        {"name": "incognito", "type": "bool", "required": False},
        {"name": "created", "type": "autodate", "onCreate": True, "onUpdate": False},
    ],
    _MESSAGES: [
        {"name": "session_id", "type": "text", "required": True},
        {"name": "role", "type": "text", "required": True},
        {"name": "content", "type": "text", "required": True},
        {"name": "model_used", "type": "text", "required": False},
        {"name": "cost_usd", "type": "number", "required": False},
        {"name": "tokens_in", "type": "number", "required": False},
        {"name": "tokens_out", "type": "number", "required": False},
        {"name": "feedback", "type": "number", "required": False},
        {"name": "created", "type": "autodate", "onCreate": True, "onUpdate": False},
    ],
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%fZ")


def _q(value: str) -> str:
    """Escape a value for use inside a double-quoted PocketBase filter string."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


class PocketBaseService:
    """PocketBase client authenticated as a superuser.

    Logs in with PB_SUPERUSER_EMAIL / PB_SUPERUSER_PASSWORD and logs in again
    whenever PocketBase answers 401/403 (expired token). Falls back to a
    hand-pasted POCKETBASE_TOKEN only when no credentials are set.
    """

    def __init__(self) -> None:
        self.base_url = settings.pocketbase_url.rstrip("/")
        self._token: str = settings.pocketbase_token
        self._login_lock = asyncio.Lock()
        self.last_error: str = ""

    # ── auth ────────────────────────────────────────────────────────────────

    @property
    def _can_login(self) -> bool:
        return bool(settings.pb_superuser_email and settings.pb_superuser_password)

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"} if self._token else {}

    async def _login(self, client: httpx.AsyncClient, stale_token: str | None) -> bool:
        async with self._login_lock:
            if self._token and self._token != stale_token:
                return True  # another request already refreshed it
            try:
                resp = await client.post(
                    f"{self.base_url}/api/collections/_superusers/auth-with-password",
                    json={
                        "identity": settings.pb_superuser_email,
                        "password": settings.pb_superuser_password,
                    },
                )
            except httpx.RequestError as exc:
                self.last_error = f"login failed: {exc}"
                logger.warning("PocketBase %s", self.last_error)
                return False
            if resp.status_code != 200:
                self.last_error = f"login failed: http {resp.status_code}"
                logger.warning("PocketBase %s: %s", self.last_error, resp.text[:200])
                return False
            self._token = resp.json().get("token", "")
            self.last_error = ""
            logger.info("PocketBase superuser login ok")
            return bool(self._token)

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        async with httpx.AsyncClient(timeout=10.0) as client:
            if not self._token and self._can_login:
                await self._login(client, stale_token=None)
            token_used = self._token
            resp = await client.request(method, f"{self.base_url}{path}", headers=self._headers, **kwargs)
            if resp.status_code in (401, 403) and self._can_login:
                if await self._login(client, stale_token=token_used):
                    resp = await client.request(
                        method, f"{self.base_url}{path}", headers=self._headers, **kwargs
                    )
            if resp.status_code in (401, 403):
                self.last_error = f"not authorized (http {resp.status_code}); check PB_SUPERUSER_EMAIL/PASSWORD"
            return resp

    # ── schema ──────────────────────────────────────────────────────────────

    async def ensure_schema_fields(self) -> bool:
        """Create collections if missing, then add any missing fields. Returns True on success."""
        ok = True
        try:
            for name, fields in _COLLECTIONS.items():
                resp = await self._request("GET", f"/api/collections/{name}")
                if resp.status_code == 404:
                    create = await self._request(
                        "POST", "/api/collections", json={"name": name, "type": "base", "fields": fields}
                    )
                    if create.status_code in (200, 201):
                        logger.info("Created collection: %s", name)
                    else:
                        ok = False
                        logger.warning("Failed to create %s: %s %s", name, create.status_code, create.text[:300])
                    continue
                if resp.status_code != 200:
                    ok = False
                    logger.warning("Could not fetch %s schema: %s", name, resp.status_code)
                    continue
                schema = resp.json()
                existing = {f["name"] for f in schema.get("fields", [])}
                to_add = [f for f in fields if f["name"] not in existing]
                if not to_add:
                    continue
                patch = await self._request(
                    "PATCH", f"/api/collections/{name}", json={"fields": schema.get("fields", []) + to_add}
                )
                if patch.status_code in (200, 204):
                    logger.info("Added fields to %s: %s", name, [f["name"] for f in to_add])
                else:
                    ok = False
                    logger.warning("Failed to patch %s: %s %s", name, patch.status_code, patch.text[:300])
        except Exception as exc:
            ok = False
            self.last_error = f"schema check failed: {exc}"
            logger.exception("ensure_schema_fields failed (non-fatal)")
        return ok

    async def ensure_schema_with_retry(self, attempts: int = 15, delay: float = 2.0) -> None:
        """Run at startup in the background: PocketBase may still be booting."""
        for i in range(attempts):
            if await self.ensure_schema_fields():
                return
            await asyncio.sleep(delay)
        logger.error("PocketBase schema not ready after %d attempts: %s", attempts, self.last_error)

    async def status(self) -> str:
        """'ok' when PocketBase is up, we are authorized and the collections exist."""
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                health = await client.get(f"{self.base_url}/api/health")
            if health.status_code != 200:
                return f"http {health.status_code}"
            resp = await self._request("GET", f"/api/collections/{_SESSIONS}/records", params={"perPage": 1})
            if resp.status_code == 200:
                return "ok"
            if resp.status_code == 404:
                return "up, but collections missing"
            return self.last_error or f"http {resp.status_code}"
        except Exception as exc:
            return f"error: {exc}"

    # ── records ─────────────────────────────────────────────────────────────

    async def save_message(
        self,
        session_id: str,
        role: str,
        content: str,
        model_used: str = "",
        cost_usd: float = 0.0,
        tokens_in: int = 0,
        tokens_out: int = 0,
    ) -> str | None:
        try:
            resp = await self._request(
                "POST",
                f"/api/collections/{_MESSAGES}/records",
                json={
                    "session_id": session_id,
                    "role": role,
                    "content": content,
                    "model_used": model_used,
                    "cost_usd": cost_usd,
                    "tokens_in": tokens_in,
                    "tokens_out": tokens_out,
                    "created": _now(),
                },
            )
            resp.raise_for_status()
            return resp.json().get("id")
        except Exception:
            logger.exception("save_message failed")
            return None

    async def ensure_session(self, session_id: str, title: str = "", incognito: bool = False) -> None:
        try:
            resp = await self._request(
                "GET",
                f"/api/collections/{_SESSIONS}/records",
                params={"filter": f'session_id="{_q(session_id)}"', "perPage": 1},
            )
            resp.raise_for_status()
            if resp.json().get("totalItems", 0) == 0:
                create = await self._request(
                    "POST",
                    f"/api/collections/{_SESSIONS}/records",
                    json={"session_id": session_id, "title": title, "incognito": incognito, "created": _now()},
                )
                create.raise_for_status()
        except Exception:
            logger.exception("ensure_session failed")

    async def get_sessions(self, limit: int = 30) -> list[dict]:
        try:
            resp = await self._request(
                "GET",
                f"/api/collections/{_SESSIONS}/records",
                params={"sort": "-created", "perPage": limit, "page": 1, "filter": "incognito=false"},
            )
            resp.raise_for_status()
            items = resp.json().get("items", [])
            logger.info("get_sessions returned %d items", len(items))
            return items
        except Exception as e:
            logger.exception("get_sessions failed: %s", e)
            return []

    async def get_messages(self, session_id: str) -> list[dict]:
        try:
            resp = await self._request(
                "GET",
                f"/api/collections/{_MESSAGES}/records",
                params={"filter": f'session_id="{_q(session_id)}"', "sort": "+created", "perPage": 200},
            )
            resp.raise_for_status()
            items = resp.json().get("items", [])
            logger.info("get_messages for %s: %d items", session_id, len(items))
            return items
        except Exception as e:
            logger.exception("get_messages failed: %s", e)
            return []

    async def get_all_stats(self) -> list[dict]:
        """Return lightweight cost/token data for all messages (client-side summing)."""
        try:
            resp = await self._request(
                "GET",
                f"/api/collections/{_MESSAGES}/records",
                params={"perPage": 1000, "page": 1, "fields": "cost_usd,tokens_in,tokens_out"},
            )
            resp.raise_for_status()
            return resp.json().get("items", [])
        except Exception as e:
            logger.exception("get_all_stats failed: %s", e)
            return []

    async def save_feedback(self, message_id: str, rating: int) -> bool:
        if not message_id or not message_id.isalnum():  # PocketBase ids are alphanumeric
            return False
        try:
            resp = await self._request(
                "PATCH",
                f"/api/collections/{_MESSAGES}/records/{message_id}",
                json={"feedback": rating},
            )
            resp.raise_for_status()
            return True
        except Exception:
            logger.exception("save_feedback failed")
            return False


pocketbase_service = PocketBaseService()
