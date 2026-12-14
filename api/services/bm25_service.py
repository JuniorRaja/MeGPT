import json
import logging
import math
import re
from collections import defaultdict
from pathlib import Path

logger = logging.getLogger(__name__)

_DATA_PATH = Path(__file__).parent.parent / "data" / "persona.json"

# Words that carry no meaning for search (his name is in every entry). Without this, "he", "his", "does"
# dominate the score and short questions match random entries.
_STOPWORDS = frozenset(
    """a an the is are was were be been being am of to in on for and or but with
    what whats which who whom whose how does do did done he his him her she it its
    this that these those me my i you your we our they them their can could would
    should will shall has have had there here any some from at by as into than then
    so if about tell know like just also very much more most all
    prasanna rajendran pr""".split()
)

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9+#.]*")


def _stem(word: str) -> str:
    """Very light suffix stripping so 'cooking' matches 'cook', 'travelled' 'travel'."""
    for suffix in ("ations", "ation", "ingly", "ing", "edly", "ed", "ies", "es", "s", "ly"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            word = word[: -len(suffix)]
            if suffix == "ies":
                word += "y"
            break
    if len(word) > 4 and word[-1] == word[-2] and word[-1] in "lpt":
        word = word[:-1]  # travell -> travel, shipp -> ship
    return word


def tokenize(text: str) -> list[str]:
    text = text.lower().replace("’", "'").replace("'s", " ")
    tokens = []
    for tok in _TOKEN_RE.findall(text):
        tok = tok.rstrip(".")
        if len(tok) < 2 or tok in _STOPWORDS:
            continue
        tokens.append(_stem(tok))
    return tokens


def reciprocal_rank_fusion(
    ranked_lists: list[list[tuple[str, float, dict]]],
    k: int = 60,
    top_n: int = 5,
) -> list[tuple[str, float, dict]]:
    rrf_scores: dict[str, float] = defaultdict(float)
    metadata_by_text: dict[str, dict] = {}

    for ranked in ranked_lists:
        for rank, (text, _score, meta) in enumerate(ranked, start=1):
            rrf_scores[text] += 1.0 / (k + rank)
            if text not in metadata_by_text:
                metadata_by_text[text] = meta

    sorted_results = sorted(rrf_scores.items(), key=lambda x: x[1], reverse=True)
    return [
        (text, score, metadata_by_text[text])
        for text, score in sorted_results[:top_n]
    ]


def load_persona(path: Path | None = None) -> list[dict]:
    path = path or _DATA_PATH
    if not path.exists():
        logger.warning("persona.json not found at %s — BM25 corpus is empty", path)
        return []
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class BM25Service:
    """Keyword search.

    Starts with persona.json so it works before Qdrant is reachable. At API
    startup (and after every /ingest) it is reloaded from everything stored in
    Qdrant, so text added through /ingest is searchable by keyword too.
    """

    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self.corpus: list[dict] = []
        self.tokenized_corpus: list[list[str]] = []
        self.doc_freqs: dict[str, int] = defaultdict(int)
        self.doc_lengths: list[int] = []
        self.avgdl: float = 0.0
        self.n: int = 0
        self.load(load_persona(_DATA_PATH))

    def load(self, docs: list[dict]) -> None:
        """Replace the corpus. Each doc needs "text"; "source", "category",
        "title", "questions" and "search_text" are optional."""
        docs = [d for d in docs if d.get("text")]
        tokenized = [tokenize(self._index_text(d)) for d in docs]
        freqs: dict[str, int] = defaultdict(int)
        for tokens in tokenized:
            for term in set(tokens):
                freqs[term] += 1
        lengths = [len(t) for t in tokenized]
        # Swap in one go so a search running in another thread never sees a half-built index.
        self.corpus, self.tokenized_corpus, self.doc_freqs = docs, tokenized, freqs
        self.doc_lengths, self.n = lengths, len(docs)
        self.avgdl = sum(lengths) / self.n if self.n else 0.0

    @staticmethod
    def _index_text(doc: dict) -> str:
        if doc.get("search_text"):
            return doc["search_text"]
        parts = [
            doc.get("title") or doc.get("source", "").replace("_", " "),
            " ".join(doc.get("questions") or []),
            doc["text"],
        ]
        return " ".join(p for p in parts if p)

    def _idf(self, term: str) -> float:
        df = self.doc_freqs.get(term, 0)
        # standard BM25 IDF with smoothing to avoid log(0)
        return math.log((self.n - df + 0.5) / (df + 0.5) + 1)

    def _score(self, query_terms: list[str], doc_idx: int) -> float:
        tokens = self.tokenized_corpus[doc_idx]
        dl = self.doc_lengths[doc_idx]
        tf_map: dict[str, int] = defaultdict(int)
        for tok in tokens:
            tf_map[tok] += 1

        score = 0.0
        for term in query_terms:
            if term not in tf_map:
                continue
            tf = tf_map[term]
            idf = self._idf(term)
            numerator = tf * (self.k1 + 1)
            denominator = tf + self.k1 * (1 - self.b + self.b * dl / self.avgdl)
            score += idf * (numerator / denominator)
        return score

    def search(self, query: str, top_k: int = 15) -> list[tuple[str, float, dict]]:
        """Return up to top_k matches. Docs with no matching word are left out,
        so they can't sneak into the fused results."""
        if not self.corpus:
            return []

        query_terms = list(dict.fromkeys(tokenize(query)))
        raw_scores = [(i, self._score(query_terms, i)) for i in range(self.n)]
        raw_scores = [s for s in raw_scores if s[1] > 0.0]
        raw_scores.sort(key=lambda x: x[1], reverse=True)
        top = raw_scores[:top_k]
        if not top:
            return []

        max_score = top[0][1]
        results = []
        for idx, score in top:
            doc = self.corpus[idx]
            meta = {
                "source": doc.get("source", ""),
                "category": doc.get("category", ""),
                "chunk_index": doc.get("chunk_index", idx),
            }
            results.append((doc["text"], score / max_score, meta))
        return results


bm25_service = BM25Service()
