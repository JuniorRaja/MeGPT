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
python -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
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

### 5. Ingest your knowledge

```bash
curl -X POST http://localhost:8000/ingest \
  -H "Content-Type: application/json" \
  -d '{"text": "Prasanna R is a full-stack engineer and product builder...", "source": "bio", "category": "about"}'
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
| `NEXT_PUBLIC_API_URL`    | FastAPI URL visible from the browser     |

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
