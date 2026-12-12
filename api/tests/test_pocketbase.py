"""Integration test against a real PocketBase.

Skipped unless PB_TEST_URL is set, e.g.:
  PB_TEST_URL=http://127.0.0.1:8090 PB_TEST_EMAIL=admin@test.local PB_TEST_PASSWORD=... pytest tests/test_pocketbase.py
"""
import os
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

pytestmark = pytest.mark.skipif(not os.getenv("PB_TEST_URL"), reason="PB_TEST_URL not set")


@pytest.fixture
def pb(monkeypatch):
    from config import settings
    from services.pocketbase_service import PocketBaseService

    monkeypatch.setattr(settings, "pocketbase_url", os.environ["PB_TEST_URL"])
    monkeypatch.setattr(settings, "pb_superuser_email", os.environ["PB_TEST_EMAIL"])
    monkeypatch.setattr(settings, "pb_superuser_password", os.environ["PB_TEST_PASSWORD"])
    monkeypatch.setattr(settings, "pocketbase_token", "")
    return PocketBaseService()


async def test_round_trip(pb):
    assert await pb.ensure_schema_fields()
    assert await pb.status() == "ok"

    sid = f'test-{uuid.uuid4()}"quote'
    await pb.ensure_session(sid, title="round trip")
    await pb.ensure_session(sid, title="duplicate")  # must not create a second session
    user_id = await pb.save_message(sid, "user", "hi")
    bot_id = await pb.save_message(sid, "assistant", "hello", model_used="m", cost_usd=0.001, tokens_in=10, tokens_out=2)
    assert user_id and bot_id
    assert await pb.save_feedback(bot_id, 1)

    msgs = await pb.get_messages(sid)
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[1]["feedback"] == 1
    assert sum(1 for s in await pb.get_sessions(limit=200) if s["session_id"] == sid) == 1


async def test_relogin_after_expired_token(pb):
    assert await pb.ensure_schema_fields()
    pb._token = "expired.invalid.token"
    assert await pb.status() == "ok"
    assert pb._token != "expired.invalid.token"


async def test_incognito_sessions_hidden(pb):
    assert await pb.ensure_schema_fields()
    sid = f"incognito-{uuid.uuid4()}"
    await pb.ensure_session(sid, incognito=True)
    assert all(s["session_id"] != sid for s in await pb.get_sessions(limit=200))
