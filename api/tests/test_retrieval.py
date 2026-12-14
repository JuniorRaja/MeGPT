"""Tests for the retrieval and ingest changes: tokenizer, chunking, stable ids,
intent boost, hybrid retrieve, judge history, follow-up chips and ingest auth.
Everything here runs offline (no model download, no Qdrant, no API keys)."""
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))

from config import settings
from services import retrieval_service
from services.bm25_service import BM25Service, _stem, load_persona, tokenize
from services.knowledge_service import build_chunks, split_into_chunks, title_for
from services.llm_service import _history_block, judge_message, suggest_followups
from services.qdrant_service import point_id
from services.retrieval_service import boost_by_intent, retrieve

TESTSET = Path(__file__).parent / "eval" / "testset.json"


def _llm_mock(content: str):
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json.return_value = {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 10},
    }
    resp.headers = MagicMock()
    resp.headers.get.return_value = None
    client = AsyncMock()
    client.post = AsyncMock(return_value=resp)
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=client)
    cm.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=cm), client


@pytest.fixture
def groq_key(monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "test-key")
    monkeypatch.setattr(settings, "openrouter_api_key", "")
    monkeypatch.setattr(settings, "llm_provider", "groq")


# ─── Tokenizer ───────────────────────────────────────────────────────────────

class TestTokenizer:
    def test_drops_stopwords_and_punctuation(self):
        assert tokenize("What is he working on?") == ["work"]

    def test_lowercases(self):
        assert tokenize("HushKey") == tokenize("hushkey")

    def test_light_stemming_matches_plurals_and_ing(self):
        assert _stem("projects") == _stem("project")
        assert _stem("building") == _stem("build")
        assert _stem("travelled") == _stem("travel")

    def test_short_words_untouched(self):
        assert _stem("is") == "is"

    def test_empty(self):
        assert tokenize("") == []


# ─── Chunking ────────────────────────────────────────────────────────────────

class TestChunking:
    def test_short_text_is_one_chunk(self):
        assert split_into_chunks("One short paragraph.") == ["One short paragraph."]

    def test_paragraphs_packed_up_to_limit(self):
        text = "\n\n".join(["word " * 50] * 5)
        chunks = split_into_chunks(text, chunk_words=120, overlap=10)
        assert len(chunks) == 3
        assert all(len(c.split()) <= 120 for c in chunks)

    def test_long_paragraph_windows_overlap(self):
        words = [f"w{i}" for i in range(400)]
        chunks = split_into_chunks(" ".join(words), chunk_words=180, overlap=30)
        assert len(chunks) == 3
        first, second = chunks[0].split(), chunks[1].split()
        assert first[-30:] == second[:30]

    def test_nothing_lost(self):
        words = [f"w{i}" for i in range(400)]
        joined = " ".join(split_into_chunks(" ".join(words)))
        assert all(w in joined.split() for w in words)

    def test_title_for(self):
        assert title_for("career_timeline") == "Career timeline"
        assert title_for("x", "Given title ") == "Given title"

    def test_build_chunks_fields(self):
        chunks = build_chunks("Text here.", "hushkey", "projects", "HushKey", ["is it open source?"])
        c = chunks[0]
        assert c["text"] == "HushKey: Text here."
        assert "open source" in c["search_text"]
        assert "open source" not in c["text"]
        assert (c["source"], c["category"], c["chunk_index"]) == ("hushkey", "projects", 0)

    def test_empty_text_gives_no_chunks(self):
        assert build_chunks("   ", "s", "about") == []


# ─── Stable ids ──────────────────────────────────────────────────────────────

class TestPointId:
    def test_same_source_and_index_same_id(self):
        assert point_id({"source": "bio", "chunk_index": 0}) == point_id({"source": "bio", "chunk_index": 0})

    def test_different_index_different_id(self):
        assert point_id({"source": "bio", "chunk_index": 0}) != point_id({"source": "bio", "chunk_index": 1})

    def test_no_source_is_random(self):
        assert point_id({}) != point_id({})


# ─── Intent boost and hybrid retrieve ────────────────────────────────────────

class TestRetrieve:
    def test_boost_moves_matching_category_up_without_dropping_others(self):
        hits = [("a", 0.70, {"category": "about"}), ("b", 0.68, {"category": "career"})]
        out = boost_by_intent(hits, "career")
        assert [t for t, _, _ in out] == ["b", "a"]
        assert len(out) == 2

    def test_general_intent_unchanged(self):
        hits = [("a", 0.7, {"category": "about"})]
        assert boost_by_intent(hits, "general") == hits

    def test_personal_intent_includes_about(self):
        hits = [("a", 0.60, {"category": "tech"}), ("b", 0.58, {"category": "about"})]
        assert boost_by_intent(hits, "personal")[0][0] == "b"

    async def test_retrieve_fuses_and_flags_confidence(self, monkeypatch):
        semantic = [("s1", 0.81, {"source": "bio", "category": "about"})]
        monkeypatch.setattr(retrieval_service.embed_service, "embed_query", AsyncMock(return_value=[0.0] * 3))
        monkeypatch.setattr(retrieval_service.qdrant_service, "search_with_scores", AsyncMock(return_value=semantic))
        monkeypatch.setattr(retrieval_service.bm25_service, "search", lambda q, k: [])
        found = await retrieve("who is he", "general", top_k=3)
        assert found.best_semantic == 0.81
        assert found.low_confidence is False
        assert found.chunks[0][2]["source"] == "bio"

    async def test_retrieve_low_confidence_when_nothing_matches(self, monkeypatch):
        monkeypatch.setattr(retrieval_service.embed_service, "embed_query", AsyncMock(return_value=[0.0]))
        monkeypatch.setattr(retrieval_service.qdrant_service, "search_with_scores",
                            AsyncMock(return_value=[("x", 0.2, {"source": "x"})]))
        monkeypatch.setattr(retrieval_service.bm25_service, "search", lambda q, k: [])
        found = await retrieve("favourite pokemon", "general")
        assert found.low_confidence is True

    async def test_retrieve_searches_without_category_filter(self, monkeypatch):
        search = AsyncMock(return_value=[])
        monkeypatch.setattr(retrieval_service.embed_service, "embed_query", AsyncMock(return_value=[0.0]))
        monkeypatch.setattr(retrieval_service.qdrant_service, "search_with_scores", search)
        monkeypatch.setattr(retrieval_service.bm25_service, "search", lambda q, k: [])
        await retrieve("career", "career")
        assert search.call_args.kwargs.get("category_filter") is None


# ─── Judge sees the conversation ─────────────────────────────────────────────

class TestJudgeHistory:
    def test_history_block_empty(self):
        assert _history_block(None) == ""

    def test_history_block_keeps_last_turns_and_trims(self):
        history = [{"role": "user", "content": f"msg {i} " + "x" * 500} for i in range(6)]
        block = _history_block(history, turns=2, chars=50)
        assert "msg 4" in block and "msg 5" in block and "msg 3" not in block
        assert all(len(line) <= 60 for line in block.splitlines()[1:3])

    async def test_judge_sends_history(self, groq_key):
        payload = {"verdict": "pass", "reply": "", "intent": "projects",
                   "rewritten_query": "Is Prasanna R's HushKey open source?"}
        factory, client = _llm_mock(json.dumps(payload))
        history = [{"role": "user", "content": "tell me about HushKey"},
                   {"role": "assistant", "content": "HushKey is his password manager."}]
        with patch("services.llm_service.httpx.AsyncClient", factory):
            _, _, _, rewritten, *_ = await judge_message("is it open source?", history=history)
        sent = client.post.call_args.kwargs["json"]["messages"][1]["content"]
        assert "HushKey is his password manager" in sent
        assert sent.endswith("is it open source?")
        assert "HushKey" in rewritten


# ─── Follow-up chips ─────────────────────────────────────────────────────────

class TestFollowups:
    async def test_parses_three(self, groq_key):
        factory, _ = _llm_mock(json.dumps({"suggestions": ["a?", "b?", "c?", "d?"]}))
        with patch("services.llm_service.httpx.AsyncClient", factory):
            out = await suggest_followups("q", "a")
        assert out == ["a?", "b?", "c?"]

    async def test_never_raises(self, groq_key):
        factory, _ = _llm_mock("not json")
        with patch("services.llm_service.httpx.AsyncClient", factory):
            assert await suggest_followups("q", "a") == []


# ─── Ingest needs the admin key ──────────────────────────────────────────────

@pytest.fixture
def ingest_client(monkeypatch):
    from routers import ingest as ingest_router
    monkeypatch.setattr(ingest_router, "store_chunks", AsyncMock(return_value=1))
    monkeypatch.setattr(ingest_router, "refresh_keyword_index", AsyncMock(return_value=1))
    app = FastAPI()
    app.state.limiter = ingest_router.limiter
    app.include_router(ingest_router.router, prefix="/ingest")
    return TestClient(app)


BODY = {"text": "PR likes filter coffee.", "source": "test_src", "category": "personal"}


class TestIngestAuth:
    def test_disabled_without_key(self, ingest_client, monkeypatch):
        monkeypatch.setattr(settings, "admin_api_key", "")
        assert ingest_client.post("/ingest", json=BODY).status_code == 403

    def test_wrong_key(self, ingest_client, monkeypatch):
        monkeypatch.setattr(settings, "admin_api_key", "secret")
        r = ingest_client.post("/ingest", json=BODY, headers={"X-Admin-Key": "nope"})
        assert r.status_code == 401

    def test_right_key(self, ingest_client, monkeypatch):
        monkeypatch.setattr(settings, "admin_api_key", "secret")
        r = ingest_client.post("/ingest", json=BODY, headers={"X-Admin-Key": "secret"})
        assert r.status_code == 201


# ─── Offline regression on the test set ──────────────────────────────────────

needs_persona = pytest.mark.skipif(not load_persona(), reason="data/persona.json is private and not in git")


@needs_persona
class TestKeywordRegression:
    """Keyword search alone over persona.json. Guards against a change that
    quietly breaks retrieval. Baseline before this work: 21/35 in the top 5."""

    @pytest.fixture(scope="class")
    @classmethod
    def ranked(cls):
        svc = BM25Service()
        svc.load([
            c for e in load_persona()
            for c in build_chunks(e["text"], e["source"], e["category"], e.get("title"), e.get("questions"))
        ])
        tests = json.loads(TESTSET.read_text(encoding="utf-8"))
        out = []
        for t in tests:
            q = f"{t['after']} {t['q']}" if t.get("after") else t["q"]
            got = [m["source"] for _, _, m in svc.search(q, 5)]
            if t["expect"]:  # unanswerable questions have nothing to find
                out.append((t, any(s in t["expect"] for s in got)))
        return out

    def test_testset_sources_exist(self):
        sources = {e["source"] for e in load_persona()}
        for t in json.loads(TESTSET.read_text(encoding="utf-8")):
            assert set(t["expect"]) <= sources, t["id"]

    def test_main_set_top5(self, ranked):
        main = [hit for t, hit in ranked if not t.get("holdout")]
        assert sum(main) >= 30, f"{sum(main)}/{len(main)}"

    def test_holdout_top5(self, ranked):
        hold = [hit for t, hit in ranked if t.get("holdout")]
        assert sum(hold) >= 5, f"{sum(hold)}/{len(hold)}"

    def test_every_persona_entry_has_title_and_questions(self):
        for e in load_persona():
            assert e.get("title"), e["source"]
            assert e.get("questions"), e["source"]

    def test_persona_entries_are_well_formed(self):
        entries = load_persona()
        assert len({e["source"] for e in entries}) == len(entries), "duplicate source"
        for e in entries:
            assert e["category"] in {"about", "career", "tech", "learning", "projects", "personal", "contact"}, e["source"]
            assert len(build_chunks(e["text"], e["source"], e["category"])) == 1, f"{e['source']} splits into chunks"

    def test_no_private_topics_in_persona(self):
        # Topics kept out of the public bot. The list itself is private (gitignored).
        path = Path(__file__).resolve().parent.parent / "data" / "private_terms.txt"
        if not path.exists():
            pytest.skip("data/private_terms.txt is private and not in git")
        banned = [w.strip().lower() for w in path.read_text(encoding="utf-8").splitlines() if w.strip()]
        text = json.dumps(load_persona()).lower()
        assert [b for b in banned if b in text] == []
