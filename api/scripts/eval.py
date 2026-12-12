"""Score MeGPT on the test set in tests/eval/testset.json.

    # Retrieval only (needs Qdrant + the embedding model; run inside the api container):
    docker compose exec api python scripts/eval.py

    # Keyword search only, no Qdrant or model needed (works anywhere):
    python scripts/eval.py --keyword-only

    # Full answers through a running API, graded by an LLM, scores sent to Langfuse:
    docker compose exec api python scripts/eval.py --answers http://localhost:8000

Retrieval: hit@1 / hit@5 = an expected entry is the first / in the top 5.
Answers: "fact" = the reply mentions one of the expected facts; "accurate" and
"human" are 1-5 grades from the grader model, given the expected entries as truth.
Questions marked holdout are paraphrases that don't appear in any entry's
example questions, so they show how well search generalises.
"""
import argparse
import asyncio
import json
import statistics
import sys
import uuid
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import settings  # noqa: E402
from services.bm25_service import BM25Service, load_persona  # noqa: E402
from services.knowledge_service import build_chunks  # noqa: E402

TESTSET = Path(__file__).resolve().parent.parent / "tests" / "eval" / "testset.json"


def persona_chunks() -> list[dict]:
    return [
        c
        for e in load_persona()
        for c in build_chunks(e["text"], e["source"], e["category"], e.get("title"), e.get("questions"))
    ]


def keyword_ranker():
    svc = BM25Service()
    svc.load(persona_chunks())

    async def rank(query: str, intent: str) -> tuple[list[str], float]:
        return [m["source"] for _, _, m in svc.search(query, 5)], 0.0

    return rank


def hybrid_ranker():
    from services.knowledge_service import refresh_keyword_index
    from services.retrieval_service import retrieve

    loaded = False

    async def rank(query: str, intent: str) -> tuple[list[str], float]:
        nonlocal loaded
        if not loaded:
            await refresh_keyword_index()
            loaded = True
        found = await retrieve(query, intent, top_k=5)
        return [m.get("source", "") for _, _, m in found.chunks], found.best_semantic

    return rank


async def eval_retrieval(tests: list[dict], rank) -> list[dict]:
    rows = []
    for t in tests:
        # Follow-ups are searched the way the judge should rewrite them.
        query = f"{t['after']} {t['q']}" if t.get("after") else t["q"]
        got, best = await rank(query, t.get("intent", "general"))
        rows.append({
            **t,
            "got": got,
            "best_semantic": best,
            "hit1": bool(got) and got[0] in t["expect"],
            "hit5": any(s in t["expect"] for s in got[:5]),
        })
    return rows


def summarise(rows: list[dict], key: str) -> str:
    def frac(sub):
        return f"{sum(r[key] for r in sub)}/{len(sub)}" if sub else "-"

    main = [r for r in rows if not r.get("holdout")]
    hold = [r for r in rows if r.get("holdout")]
    return f"{key}: all {frac(rows)}  main {frac(main)}  holdout {frac(hold)}"


GRADER = (
    "You grade answers from MeGPT, a chatbot that tells visitors about Prasanna R (PR) in third person. "
    "You get the visitor's question, the reference facts, and MeGPT's answer. Return JSON only: "
    '{"accurate": 1-5, "human": 1-5, "reason": "one short sentence"}. '
    "accurate: 5 = correct and answers the question using the reference; 3 = partly; 1 = wrong, invented, or dodges "
    "when the reference has the answer. Anything stated that the reference doesn't support counts against it. "
    "human: 5 = warm, specific, sounds like a person who knows him, leaves a memorable detail or a natural hook; "
    "3 = fine but generic; 1 = robotic, list-like, or padded."
)


async def grade(client: httpx.AsyncClient, question: str, answer: str, reference: str) -> dict:
    from services.llm_service import llm_service

    payload = {
        "model": settings.default_model,
        "messages": [
            {"role": "system", "content": GRADER},
            {"role": "user", "content": f"Question: {question}\n\nReference:\n{reference}\n\nAnswer:\n{answer}"},
        ],
        "temperature": 0.0,
        "max_tokens": 300,
    }
    try:
        resp, _ = await llm_service._post(payload, timeout=60.0)
        raw = resp.json()["choices"][0]["message"]["content"].strip().strip("`").removeprefix("json").strip()
        return json.loads(raw)
    except Exception as exc:
        return {"accurate": 0, "human": 0, "reason": f"grader failed: {exc}"}


async def eval_answers(tests: list[dict], api: str) -> list[dict]:
    from services.tracing_service import new_trace_id, tracing_service

    texts = {e["source"]: e["text"] for e in load_persona()}
    run = uuid.uuid4().hex[:8]
    rows = []
    async with httpx.AsyncClient(timeout=120.0) as client:
        for t in tests:
            session = f"eval-{run}-{t['id']}"
            if t.get("after"):
                await client.post(f"{api}/chat", json={"message": t["after"], "session_id": session, "incognito": True})
            r = await client.post(f"{api}/chat", json={"message": t["q"], "session_id": session, "incognito": True})
            answer = r.json().get("response", "") if r.is_success else f"HTTP {r.status_code}"
            reference = "\n".join(texts.get(s, "") for s in t["expect"])
            g = await grade(client, t["q"], answer, reference)
            fact = any(m.lower() in answer.lower() for m in t.get("must_any", []))
            row = {**t, "answer": answer, "fact": fact, **g}
            rows.append(row)
            print(f"{t['id']:4} fact={int(fact)} acc={g.get('accurate')} human={g.get('human')}  {t['q'][:50]}")

            trace = new_trace_id()
            tracing_service.trace(trace, session_id=f"eval-{run}", input=t["q"], output=answer, name="eval",
                                  tags=["eval", t["who"]], metadata={"id": t["id"], "run": run})
            tracing_service.score(trace, name="fact_hit", value=float(fact))
            for k in ("accurate", "human"):
                if isinstance(g.get(k), (int, float)):
                    tracing_service.score(trace, name=k, value=float(g[k]), comment=g.get("reason", ""))
    await tracing_service.flush()
    return rows


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keyword-only", action="store_true")
    ap.add_argument("--answers", metavar="API_URL", help="also send each question to this API and grade the answer")
    ap.add_argument("--out", default="eval_results.json")
    args = ap.parse_args()

    tests = json.loads(TESTSET.read_text(encoding="utf-8"))
    rank = keyword_ranker() if args.keyword_only else hybrid_ranker()
    rows = await eval_retrieval(tests, rank)
    for r in rows:
        mark = "    " if r["hit5"] else "MISS"
        print(f"{r['id']:4} {mark} sem={r['best_semantic']:.2f} {r['q'][:50]:50} -> {r['got'][:3]}")
    print("\n" + summarise(rows, "hit1"))
    print(summarise(rows, "hit5"))
    sems = [r["best_semantic"] for r in rows if r["best_semantic"]]
    if sems:
        print(f"best meaning-search score: min {min(sems):.2f}  median {statistics.median(sems):.2f}  "
              f"(RETRIEVAL_MIN_SCORE is {settings.retrieval_min_score})")

    if args.answers:
        print("\nAnswers:")
        ans = await eval_answers(tests, args.answers.rstrip("/"))
        acc = [a["accurate"] for a in ans if a.get("accurate")]
        hum = [a["human"] for a in ans if a.get("human")]
        print(f"\nfact hit {sum(a['fact'] for a in ans)}/{len(ans)}  "
              f"accurate avg {statistics.mean(acc) if acc else 0:.2f}  human avg {statistics.mean(hum) if hum else 0:.2f}")
        rows = ans

    Path(args.out).write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"\nDetails written to {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
