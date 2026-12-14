# How MeGPT works, explained like a good 10th-grade teacher would

You already know the shape of it (a chatbot, a database, an LLM). This guide is about the *why* behind each piece, with an analogy for each, and the numbers from this project so it never stays abstract.

---

## 0. The whole trip in one picture

A visitor types **"and before that?"**. Here is what happens, in order (`api/routers/chat.py → _prepare`):

```
question ─► 1. Judge (bouncer + receptionist)  ── off-topic? ──► canned reply, done
              │ rewrites "and before that?" into a full question, guesses the topic (intent)
              ▼
            2. Retrieval: two searches at once
              ├─ meaning search  (embeddings in Qdrant)
              └─ keyword search  (BM25 in memory)
              ▼
            3. Fusion (RRF) + topic boost ─► top 5 knowledge entries
              ▼
            4. Prompt = rules (system prompt) + those 5 entries + chat history + question
              ▼
            5. Answer model (gpt-oss-120b on Groq) writes the reply, streamed word by word
              ▼
            6. Save to PocketBase, trace to Langfuse, suggest 3 follow-up chips
```

**The analogy for the whole thing: an open-book exam.** The LLM is a fluent student who knows nothing about PR. Retrieval is the act of opening the right pages of the textbook (persona.json) and putting them on the desk. The system prompt is the exam rules ("answer only from the book"). Everything below is about opening the *right* pages, and making the student *obey* the rules.

---

## 1. Embeddings: turning meaning into coordinates

**What:** an embedding model (here `nomic-embed-text-v1.5`) turns a piece of text into a list of 768 numbers, a point in a 768-dimensional space. Texts with similar *meaning* land near each other, even with zero words in common.

**Analogy: GPS for meaning.** Chennai and Madras have different names but the same coordinates. "Does he cook?" and "Is he into food?" share no keywords, but land in the same neighbourhood of meaning-space.

**How "near" is measured: cosine similarity.** Picture each point as an arrow from the centre. Cosine similarity is how much two arrows point the same way: 1.0 = same direction, 0 = unrelated. In this project a good match scores about **0.6–0.75**.

**The prefix trick** (`embed_service.py`): nomic was trained with two "accents". Questions get `search_query:` in front, stored entries get `search_document:`. It's like telling the model "this is a question looking for an answer" versus "this is an answer waiting to be found". Skip the prefixes and the question and its answer land further apart.

**Why fastembed, locally:** the model runs inside the API process on the CPU. No API bill and no network hop, and the questions never leave the server.

## 2. Qdrant: the vector database

**What:** Qdrant stores each entry's 768 numbers plus its text and labels (`source`, `category`). Given a question's vector, it returns the closest stored vectors with their scores.

**Analogy: a librarian who shelves books by topic-neighbourhood, not alphabetically.** You describe what you want; she walks to the right neighbourhood and hands you the 15 nearest books. With millions of books she uses an index (HNSW, a "map of shortcuts between neighbourhoods") so she doesn't walk every aisle. With 62 entries she could check them all, but the same code scales.

## 3. BM25: old-school keyword search, and why we still need it

**What:** BM25 (`bm25_service.py`, written by hand here) scores entries by the question's words they contain.

**Analogy: the index at the back of a textbook**, made smarter by three rules:
1. **Rare words count more (IDF).** "HushKey" appears in 3 entries; "he" in all 62. Matching "HushKey" is strong evidence; matching "he" is none. (Stopwords like "he", "does", "what" are thrown away entirely.)
2. **Repeating a word has diminishing returns (k1 = 1.5).** Saying "coffee" five times doesn't make an entry five times more about coffee.
3. **Long entries don't win by being long (b = 0.75).** A 96-word entry naturally contains more words; BM25 discounts that.

It also does light **stemming** (`travelled → travel`, `cooking → cook`) so word forms match. His **name** is a stopword too: "Prasanna" is in every entry, so matching it told search nothing and kept dragging the bio card into every result.

**Why keep it next to embeddings?** Embeddings are great at *meaning* but fuzzy on *exact names*. Ask "What is TG Kiro CLI?" and meaning search sees "some Telegram tool thing"; BM25 sees the exact rare token `kiro` and nails it. Each covers the other's blind spot.

## 4. RRF: combining two rankings fairly

**Problem:** meaning search gives scores like 0.67; BM25 gives scores like 8.3. You can't add apples and oranges.

**RRF (Reciprocal Rank Fusion)** ignores the scores and uses only *positions*: an entry gets `1/(60 + rank)` from each list, summed. Rank 1 in both lists beats rank 1 in one list and absent from the other.

**Analogy: two judges at a talent show who use different scoring scales.** Instead of averaging their numbers, you ask each for their ranking and reward contestants both judges ranked high. The 60 is a "calm down" constant: it stops a single #1 vote from dominating.

**Topic boost** (`retrieval_service.py`): the judge guessed an intent (career, tech, personal…). Matching entries get a small +0.03 nudge *before* fusion. It's a nudge, not a filter: an earlier version filtered, and "about" entries vanished from personal questions.

## 5. Chunking and the shape of the data

**Chunking** = cutting documents into searchable pieces. Rule here: **one topic per entry, under 180 words**, so every entry is exactly one chunk (a test enforces this).

**Analogy: index cards, not a notebook.** If "coffee" sits in paragraph 7 of a 500-word "personal life" essay, the essay's single vector is a blurry average of everything in it, and the coffee signal drowns. A card titled "tea and coffee" is a sharp, findable point.

**The example-questions trick** (`knowledge_service.build_chunks`): each entry carries 3–4 questions a visitor might ask. They're added to the *searchable* text (`search_text`) but **not** to the text the LLM reads. **Analogy: a name tag with the questions people ask about you written on it.** That's exactly why `h3` ("Where can I see his code?") failed before: the contact card had the GitHub link but no question phrased that way, so it never surfaced. One added question fixed it.

**Why we went from 28 to 62 entries:** more cards = more specific matches. "Does he like biryani?" now hits a dedicated `food_opinions` card instead of a general food essay.

## 6. The judge: bouncer and receptionist in one call

`judge_message` in `llm_service.py` sends every question to a small, cheap model (`gpt-oss-20b`) that returns JSON with three jobs:
1. **Bouncer (verdict):** `pass` / `deflect` (off-topic) / `block` (prompt theft) / `playful` (jailbreak attempts get a roast). Only `pass` reaches the expensive model.
2. **Receptionist (rewritten_query):** follow-ups are useless to search on their own. "and before that?" has no searchable content. With the last few turns of chat, the judge rewrites it to "What was Prasanna R's role before Project Manager?". This is called **resolving references**: working out what "it", "that" and "before that" point to.
3. **Sorter (intent):** the topic used for the boost in section 4.

**Analogy:** the receptionist at a clinic who turns "it hurts again" into a proper note ("knee pain, recurring since last visit") before the doctor sees you.

**The receptionist can paraphrase too much.** "what is he bad at?" became "areas where Prasanna R is not strong", and the card that answers it (its example question is literally "What is he bad at?") dropped out of the top 5. The fix: meaning search uses the rewrite, but the visitor's **raw words also get a keyword search**, fused with RRF. Raw words like "bad", "biryani" or "open source" carry signal; content-free follow-ups like "and before that?" match nothing, so they add no noise.

**Only one verdict still gets a canned reply.** Early on, off-topic and playful messages were answered by the small guard model itself, which wrote flat lines ("I'm only familiar with Prasanna R…"). Now only `block` gets a canned line; `deflect` and `playful` go to the answer model with a note saying what the guard flagged, so even dodges come in the twin's voice.

## 7. Building the prompt

The answer model receives a **list of messages**:
- **System prompt** (`SYSTEM_PROMPT`): the rules: third person, 2–4 sentences, warm, facts only from context.
- **Date line**, an optional **voice-mode** rule, and the **context block**: the 5 retrieved entries numbered [1]…[5], plus live GitHub activity for tech/project questions.
- **Mode modifier** (professional/chill/flirty) as a second system message.
- The last 10 messages of **history**, then the **question**.

The model has no memory between requests. **Everything it knows about this conversation is re-sent every time.** Analogy: a brilliant consultant with amnesia; every meeting you hand them the full briefing folder.

## 8. How the LLM writes: tokens, temperature, reasoning

**Tokens:** models read and write in word-pieces (~¾ of a word each). Prices and limits are per token.

**Temperature: the dice.** At each step the model has a ranked list of possible next tokens. Temperature 0 always picks the top one (predictable, a bit flat). Higher temperatures roll dice weighted by probability (livelier, but more likely to wander). **This project's bug:** at 0.6, plus a prompt that demanded "one vivid detail: a story, a number, a quote", the model *invented* vivid details when the context had none: a 4 a.m. SQL index outage, a coffee research log. The fix had two halves: temperature 0.35, and the rule "the detail has to be in the context; otherwise the plain fact is the right answer". Rules shape what the model aims for; temperature controls how much it drifts.

**Hallucination** is the student writing confidently from imagination when the open book doesn't have the answer. The defences: good retrieval (the page is on the desk), strict rules, lower temperature, and evals that catch it (section 10).

**Reasoning tokens: the hidden scratchpad.** `gpt-oss` "thinks" before answering, and that thinking counts against `max_tokens`. We measured it at **700–1000 tokens** for a tiny JSON reply. With `max_tokens=300` the scratchpad ate the whole page, so the answer came back **empty** or **cut mid-word**. That broke 11 of 45 grades, and it was silently breaking the live judge too, which fell back to "pass, general topic" with no rewrite. **Analogy:** an exam where the rough-work counts toward your page limit; give a 300-word limit and the student uses it all on rough work. The fix: `_JSON_MAX_TOKENS = 1000`.

**Fallbacks:** if Groq rate-limits (HTTP 429), `_post` retries on OpenRouter, and `chat.py` walks a chain of models. Same API format, so switching providers is a config change.

**Streaming (SSE):** `/chat/stream` sends each token as it's generated (`data: {"token": ...}`), which is why the reply "types itself". The follow-up chips arrive *after* the `done` event, so you can type again immediately.

## 9. The confidence gate, and why it doesn't work yet

The idea: if the best meaning-search score is below `RETRIEVAL_MIN_SCORE` (0.55), warn the model "none of these is a strong match". **What we measured:** "What's the capital of France?" scores **0.58** and "What car does he drive?" **0.61**, while real questions score **0.59–0.75**. They overlap, so no threshold separates them. Embedding scores are **compressed**: everything about "a person" lands in roughly the same region of meaning-space.

Two more problems: the gate also counts *any* BM25 keyword match as "confident", and one shared word is enough for that. What actually saves us today is the **system prompt** ("say he hasn't shared that") plus the **judge** deflecting truly off-topic questions. The unanswerable test questions (`x1`–`x6`) measure exactly this.

## 10. Evals: how we know any of this works

`scripts/eval.py` runs `tests/eval/testset.json` (63 questions) in two layers:

**Retrieval (no LLM, cheap, deterministic):**
- **hit@1**: is a correct entry ranked first? **hit@5**: is one anywhere in the top 5 handed to the model?
- **Holdout questions** are phrased unlike any entry's example questions. **Analogy: an exam with unseen questions.** If only the practice questions pass, you memorised; holdouts show whether search *generalises*.

**Answers (expensive, slow, paced at one question per 26 s for Groq's free tier):**
- **fact hit**: does the reply contain an expected fact (e.g. "Flutter")? A crude string check, but objective.
- **LLM-as-judge**: a second model grades each reply 1–5 for *accurate* (no unsupported claims) and *human* (warm, specific). **Analogy: a teacher marking with an answer key.** It's not perfect (it docked `f3` for paraphrasing "technical calls" as "technical decisions"), so read the reasons, not just the averages.
- **Unanswerables** are graded on whether the bot declines honestly instead of making something up.

Golden rule: **change one thing, re-run, compare.** That loop is how every fix in this project was verified.

## 11. Tracing: the flight recorder

Langfuse records each request as a **trace** (one visitor question) holding **generations** (judge call, answer call, follow-up call), each with its input, output, tokens, cost and latency. When a reply is weird, you open the trace and see exactly which entries were retrieved and what the model was sent.

**Current state:** Langfuse shut down the old ingestion API this code uses on **16 Nov 2026** (it returns HTTP 410). Only scores still get through, so traces are being lost. The fix is to move `tracing_service.py` to Langfuse's OpenTelemetry endpoint. It's on the to-do list.

## 12. Why RAG and not "just paste everything in"?

The alternative, **CAG** (cache-augmented generation), puts the whole knowledge base in every prompt. Our 70 entries are about 4,700 words ≈ **6,300 tokens**. Groq's free tier allows about **8,000 tokens per minute**, so a single question would nearly use up a minute's budget. RAG sends 5 entries (~600 tokens) instead: cheaper, faster, and it scales to hundreds of entries.

**Analogy:** carrying the whole textbook into every exam versus carrying the right 5 pages. With a paid tier and prompt caching, CAG becomes a fair contender, and benchmarking the two is a good write-up for later.

## 13. Privacy: what lives where

- `api/data/persona.json` and `api/scripts/build_persona.py` are **gitignored**: the personal text stays on your machine and in Qdrant. The running API reads entries from **Qdrant**, not the file, so production doesn't need the file at all. To update production: run `build_persona.py`, then `reindex.py` against the server's Qdrant.
- `persona.example.json` (2 entries) shows the format in the public repo.
- A test (`test_no_private_topics_in_persona`) fails if a banned topic sneaks into the data (the list lives in the gitignored `api/data/private_terms.txt`). It already caught one: a "newsletter" question.
- Caveat: the old 28-entry file is still in **git history** and inside earlier **Docker images** pushed to GHCR. Removing it from those needs a history rewrite and deleting old image versions; that's your call.

---

## Results of this round

Numbers from 14 Dec 2026, 70 entries:

| | Before (28 entries) | After |
|---|---|---|
| Retrieval hit@1 (answerable) | 40/45 | **71/74** |
| Retrieval hit@5 (answerable) | 44/45 | **73/74** |
| Holdout hit@5 | 9/10 | **38/39** |
| Stress tests: accurate / human | 3.0 / 2.5 (guard answered them) | **~4.0 / ~4.4** |

What each fix taught:
- **Invented details** came from the prompt asking for "a vivid detail" plus temperature 0.6. Telling the model *where* colour may come from mattered more than the temperature.
- **Life without lies:** wit comes from framing true facts, and from jokes about the twin itself, which can't misstate anything about PR.
- **Measure the grader too.** It once marked true facts as invented because it only saw the expected entries, and it docked a correct follow-up because it never saw the previous question.
- **Stress tests found what normal questions never would:** the guard answering instead of the twin, and the rewrite paraphrasing away the key word.

## Glossary, one line each

| Term | One-liner |
|---|---|
| RAG | Retrieve relevant text, then let the LLM answer from it (open-book exam) |
| Embedding | Text turned into coordinates of meaning |
| Cosine similarity | How much two meaning-arrows point the same way |
| Vector DB (Qdrant) | Stores embeddings and finds the nearest ones fast |
| BM25 | Keyword scoring: rare words matter, repeats saturate, length is normalised |
| RRF | Merge rankings by position, not score |
| Chunk | One searchable piece of knowledge |
| Intent | The topic the judge guesses, used as a ranking nudge |
| Query rewriting | Turning "and before that?" into a full standalone question |
| Temperature | How much randomness the model uses when picking words |
| Reasoning tokens | The model's hidden scratchpad, counted against max_tokens |
| Hallucination | A confident claim that isn't backed by the context |
| hit@k | Was a right answer in the top k results? |
| Holdout | Test questions phrased unlike the training examples |
| LLM-as-judge | A model grading another model's answers against a reference |
| Trace | A recorded timeline of one request through the system |
| SSE | Server-sent events: streaming the reply token by token |
