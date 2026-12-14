# MeGPT — Digital Twin of Prasanna R

A production-grade personal AI twin that answers questions about Prasanna R (PR) — his work, skills, projects, opinions, travel, and interests. Powered by RAG over a personal knowledge base with a Claude-style UI.

---

## What is this?

MeGPT is a RAG-based chatbot that:
- Embeds and stores PR's personal knowledge (bios, projects, writing, talks) in Qdrant
- Retrieves relevant context for each query and feeds it to an LLM on Groq (OpenRouter as fallback), called directly
- Maintains conversation sessions in PocketBase
- Traces every request in Langfuse Cloud for observability (judge + answer generations, tokens, cost)
- Serves a polished Next.js UI with 3 visual themes (Claude, GPT, Grok)

---

## Tech Stack

| Layer       | Technology                          |
|-------------|-------------------------------------|
| Frontend    | Next.js 14 App Router + Tailwind    |
| Backend     | FastAPI (Python 3.11)               |
| Vector DB   | Qdrant                              |
| LLM         | Groq gpt-oss-120b (OpenRouter fallback), OpenAI-compatible API |
| Voice       | Groq Whisper (STT), Fish Audio (TTS), browser voice fallback |
| Tracing     | Langfuse Cloud (ingestion API)      |
| Storage     | PocketBase                          |
| Embeddings  | fastembed (nomic-embed-text-v1.5-Q) |
| Infra       | Docker Compose                      |

---

## Local Setup

### Prerequisites
- Docker & Docker Compose
- Node.js 20+
- Python 3.11+

### 1. Clone and configure

```bash
git clone https://github.com/JuniorRaja/MeGPT
cd MeGPT
cp .env.example .env
# Edit .env — fill in GROQ_API_KEY at minimum
```

### 2. Start infrastructure

```bash
docker compose up -d qdrant pocketbase
```

### 3. Start the API

```bash
cd api
uv venv .venv --python 3.11
source .venv/bin/activate   # Windows: .\.venv\Scripts\activate
uv pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

### 4. Start the UI

```bash
cd ui
cp .env.local.example .env.local
npm install
npm run dev
```

Visit http://localhost:3000

### 5. Load the knowledge base

The knowledge lives in `api/data/persona.json`. Each entry has a `source` id, a
`category`, a `title`, a few example `questions` a visitor might ask, and the `text`
(one topic per entry, under 180 words). See `api/data/persona.example.json` for the format.

**The real file is private and gitignored**, and so is `api/scripts/build_persona.py`,
which writes it. The running API reads the knowledge from Qdrant, not from the file,
so production never needs it: build it locally, then reindex against the server's Qdrant.
`tests/test_retrieval.py` fails if a banned private topic gets into the data.

Load it into Qdrant (safe to re-run: each source replaces its old chunks):

```bash
python scripts/build_persona.py                              # private: writes data/persona.json
docker compose exec api python scripts/reindex.py            # persona.json (+ any extra JSON files you pass)
docker compose exec api python scripts/reindex.py --wipe     # start clean after changing the embedding model
docker compose restart api                                   # reload keyword search
```

To add one entry without a redeploy, call `/ingest` with the admin key. Sending the
same `source` again replaces it.

```bash
curl -X POST http://localhost:8000/ingest \
  -H "Content-Type: application/json" -H "X-Admin-Key: $ADMIN_API_KEY" \
  -d '{"source": "bio", "category": "about", "title": "Who he is",
       "questions": ["who is PR?"], "text": "Prasanna R is a lead backend engineer..."}'
```

### 6. Check answer quality

`api/tests/eval/testset.json` holds 45 visitor questions with the entries that should
answer them (10 are "holdout" paraphrases).

```bash
cd api && python scripts/eval.py --keyword-only                          # offline, keyword search only
docker compose exec api python scripts/eval.py                           # full search; prints score spread for RETRIEVAL_MIN_SCORE
docker compose exec api python scripts/eval.py --answers http://localhost:8000   # real answers, graded, scores sent to Langfuse
```

---

## Environment Variables

| Variable                 | Description                              |
|--------------------------|------------------------------------------|
| `LLM_PROVIDER`           | Primary LLM provider: `groq` (default) or `openrouter` |
| `GROQ_API_KEY`           | Groq key: LLM + speech-to-text (Whisper) |
| `OPENROUTER_API_KEY`     | Optional fallback LLM provider           |
| `DEFAULT_MODEL`          | Answer model (default `openai/gpt-oss-120b`) |
| `JUDGE_MODEL`            | Guard/judge model (default `openai/gpt-oss-20b`) |
| `LANGFUSE_PUBLIC_KEY`    | Langfuse Cloud public key (empty = tracing off) |
| `LANGFUSE_SECRET_KEY`    | Langfuse Cloud secret key                |
| `LANGFUSE_HOST`          | Langfuse host (default: cloud.langfuse.com) |
| `POCKETBASE_URL`         | PocketBase URL (0.23+; in prod, the VM's existing PocketBase) |
| `PB_SUPERUSER_EMAIL`     | PocketBase superuser email (api logs in with it) |
| `PB_SUPERUSER_PASSWORD`  | PocketBase superuser password            |
| `QDRANT_URL`             | Qdrant server URL                        |
| `EMBED_MODEL`            | fastembed model name for embeddings      |
| `FISH_AUDIO_API_KEY`     | Fish Audio key for text-to-speech        |
| `FISH_AUDIO_VOICE_ID`    | Fish Audio voice id                      |
| `ADMIN_API_KEY`          | Required header (`X-Admin-Key`) for `/ingest`; empty = ingest off |
| `RETRIEVAL_MIN_SCORE`    | Meaning-search score below which an answer counts as low confidence (default 0.55) |
| `NEXT_PUBLIC_API_URL`    | FastAPI URL visible from the browser     |
| `NEXT_PUBLIC_SHOW_FLIRTY_MODE` | UI build arg; `true` shows the Flirty mode button (hidden by default) |

---

## 8-Week Roadmap

### Week 1 — Foundation
- [x] Project scaffold: FastAPI + Next.js + Docker Compose
- [x] Qdrant collection setup and ingest pipeline
- [x] PocketBase schema: sessions, messages, feedback

### Week 2 — Knowledge Base
- [x] Ingest PR's bio, resume, project descriptions, blog posts
- [x] Tune chunking strategy (size, overlap, metadata)
- [ ] Test retrieval quality with 20 benchmark queries

### Week 3 — Chat Quality
- [x] Multi-turn conversation with session memory
- [x] System prompt iteration and persona tuning
- [x] Model routing (fast for simple, deep for complex)

### Week 4 — UI Polish
- [x] Streaming responses (SSE)
- [x] Sidebar: real chat history from PocketBase
- [ ] Mobile-responsive layout
- [x] Keyboard shortcuts (Enter to send, Shift+Enter newline)

### Week 5 — Observability
- [x] Langfuse traces for every request
- [x] Cost tracking per session
- [ ] Feedback loop: thumbs → PocketBase → Langfuse scores

### Week 6 — Deployment
- [x] Dockerize API + UI
- [ ] Deploy to Railway or Fly.io
- [ ] Custom domain + HTTPS
- [x] Rate limiting and basic auth for public access

### Week 7 — Enrichment
- [ ] Auto-ingest from Notion (PR's notes)
- [ ] Calendar availability endpoint ("Can I schedule a call?")
- [ ] GitHub activity ingestion (recent repos, READMEs)

### Week 8 — Launch
- [ ] Public launch page with embed widget
- [ ] Share link per conversation
- [ ] Analytics dashboard (queries/day, top topics, avg cost)
- [ ] README and documentation
