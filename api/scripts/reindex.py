"""Rebuild the knowledge base in Qdrant from JSON files.

Run inside the api container (it talks to Qdrant directly, no HTTP or key needed):

    docker compose exec api python scripts/reindex.py              # persona.json, replace those sources
    docker compose exec api python scripts/reindex.py --wipe       # empty the collection first
    docker compose exec api python scripts/reindex.py extra.json   # also load more files from data/

Each JSON file is a list of entries:
    {"source": "...", "category": "...", "title": "...", "questions": ["..."], "text": "..."}

Use --wipe once after upgrading: older vectors were made without the
"search_document:" prefix and mix badly with new ones. --wipe refuses to run
when Qdrant holds sources that are not in the files, unless you add --force,
so text added only through /ingest isn't lost by accident.
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.knowledge_service import build_chunks, refresh_keyword_index, store_chunks  # noqa: E402
from services.qdrant_service import qdrant_service  # noqa: E402

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def load_entries(names: list[str]) -> list[dict]:
    entries: list[dict] = []
    for name in names:
        path = Path(name) if Path(name).is_absolute() else DATA_DIR / name
        items = json.loads(path.read_text(encoding="utf-8"))
        for e in items:
            if not e.get("text") or e["text"].startswith("TODO:"):
                print(f"  skip  {path.name}: {e.get('source')!r} (empty or TODO)")
                continue
            entries.append(e)
        print(f"{path.name}: {len(items)} entries")
    seen: dict[str, int] = {}
    for e in entries:
        seen[e["source"]] = seen.get(e["source"], 0) + 1
    dupes = [s for s, n in seen.items() if n > 1]
    if dupes:
        sys.exit(f"Duplicate source names (each source must be unique): {dupes}")
    return entries


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", default=["persona.json"])
    ap.add_argument("--wipe", action="store_true", help="delete every vector first")
    ap.add_argument("--force", action="store_true", help="allow --wipe to drop sources not in the files")
    args = ap.parse_args()

    files = args.files if "persona.json" in args.files else ["persona.json", *args.files]
    entries = load_entries(files)
    await qdrant_service.ensure_collection()

    if args.wipe:
        existing = {p.get("source") for p in await qdrant_service.all_payloads()}
        extra = sorted(s for s in existing - {e["source"] for e in entries} if s)
        if extra and not args.force:
            sys.exit(
                f"Qdrant also holds sources not in these files: {extra}\n"
                "Add them to a JSON file and pass it, or re-run with --force to drop them."
            )
        await qdrant_service.recreate_collection()
        print("Collection wiped.")

    total = 0
    for e in entries:
        chunks = build_chunks(e["text"], e["source"], e["category"], e.get("title"), e.get("questions"))
        n = await store_chunks(chunks, replace_source=e["source"])
        total += n
        print(f"  ok    [{e['category']:8}] {e['source']:28} {n} chunk(s)")

    print(f"\nStored {total} chunks. Qdrant now holds {await qdrant_service.count()} vectors.")
    print(
        f"Keyword index here: {await refresh_keyword_index()} chunks. "
        "Restart the api (docker compose restart api) so the running server reloads it."
    )


if __name__ == "__main__":
    asyncio.run(main())
