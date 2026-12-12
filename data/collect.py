"""Step 1 of the data pipeline: collect raw search results about Miami events and places.

Runs Tavily searches by goal (city-wide) and by neighborhood, then saves everything
raw to data/raw/<timestamp>/ so later steps (extract, check, tag) can be re-run
without paying for the searches again.

Run:
    uv run data/collect.py --dry-run            # show the queries, spend nothing
    uv run data/collect.py --limit 3            # quick test: first 3 queries
    uv run data/collect.py                      # full run
    uv run data/collect.py --goals give_back date_night --depth advanced

Credits: "basic" search = 1 credit per query, "advanced" = 2.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import find_dotenv, load_dotenv
from tavily import AsyncTavilyClient

MIAMI_TZ = ZoneInfo("America/New_York")
RAW_DIR = Path(__file__).parent / "raw"

# --- What to search for. Edit freely. ---------------------------------------

# Search terms per goal (goal names match shared/CONTRACT.md).
GOAL_QUERIES: dict[str, list[str]] = {
    "grow_professionally": ["networking events", "tech meetup", "professional workshop"],
    "learn_skill": ["classes and workshops", "run club", "language exchange"],
    "pure_fun": ["things to do this weekend", "live music", "trivia night"],
    "get_cultured": ["art gallery opening", "museum events", "cultural festival"],
    "date_night": ["date night ideas", "sunset events"],
    "local_gems": ["local coffee roaster", "pop-up market local makers"],
    "give_back": ["volunteer events", "beach cleanup", "community garden volunteer"],
}

NEIGHBORHOODS = ["Wynwood", "Brickell", "Little Havana", "Coconut Grove", "Miami Beach"]

# Trusted sources from data/sources.md, searched on their own as well.
TRUSTED_DOMAINS = [
    "events.miamibeachfl.gov",
    "themiamiguide.com",
    "miaminewtimes.com",
    "miamigov.com",
    "miamidade.gov",
]

# ---------------------------------------------------------------------------


def build_queries(goals: list[str], neighborhoods: list[str], month: str) -> list[dict]:
    """Each query: {id, query, goal, neighborhood, include_domains}."""
    queries = []
    for goal in goals:
        for term in GOAL_QUERIES[goal]:
            queries.append({"query": f"{term} Miami {month}", "goal": goal, "neighborhood": None})
    for hood in neighborhoods:
        queries.append({"query": f"events in {hood} Miami {month}", "goal": None, "neighborhood": hood})
    queries.append(
        {"query": f"Miami events {month}", "goal": None, "neighborhood": None,
         "include_domains": TRUSTED_DOMAINS}
    )
    for q in queries:
        q.setdefault("include_domains", None)
        q["id"] = slug(q["query"] + ("-trusted" if q["include_domains"] else ""))
    return queries


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80]


async def run_query(client: AsyncTavilyClient, q: dict, depth: str, sem: asyncio.Semaphore) -> dict:
    kwargs = {
        "query": q["query"],
        "search_depth": depth,
        "max_results": 10,
        "time_range": "month",  # pages published in the last month
        "country": "united states",
    }
    if q["include_domains"]:
        kwargs["include_domains"] = q["include_domains"]
    async with sem:
        try:
            response = await client.search(**kwargs)
            return {**q, "ok": True, "response": response}
        except Exception as exc:  # keep going if one query fails
            return {**q, "ok": False, "error": f"{type(exc).__name__}: {exc}"}


def save(results: list[dict], started: datetime) -> Path:
    out = RAW_DIR / started.strftime("%Y-%m-%d_%H%M%S")
    (out / "searches").mkdir(parents=True, exist_ok=True)

    # One file per search, exactly as Tavily returned it.
    for r in results:
        (out / "searches" / f"{r['id']}.json").write_text(json.dumps(r, indent=2, ensure_ascii=False))

    # One merged list of unique pages, noting which searches found each one.
    pages: dict[str, dict] = {}
    for r in results:
        if not r["ok"]:
            continue
        for item in r["response"].get("results", []):
            page = pages.setdefault(item["url"], {
                "url": item["url"],
                "title": item.get("title"),
                "content": item.get("content"),
                "score": item.get("score"),
                "found_by": [],
            })
            page["found_by"].append({"query": r["query"], "goal": r["goal"], "neighborhood": r["neighborhood"]})
            page["score"] = max(page["score"] or 0, item.get("score") or 0)
    page_list = sorted(pages.values(), key=lambda p: -(p["score"] or 0))
    (out / "pages.json").write_text(json.dumps(page_list, indent=2, ensure_ascii=False))

    summary = {
        "collected_at": started.isoformat(),
        "queries": len(results),
        "failed": [r["query"] for r in results if not r["ok"]],
        "unique_pages": len(page_list),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    return out


async def main_async(args: argparse.Namespace) -> None:
    started = datetime.now(MIAMI_TZ)
    month = started.strftime("%B %Y")
    queries = build_queries(args.goals, args.neighborhoods, month)
    if args.limit:
        queries = queries[: args.limit]

    cost = len(queries) * (2 if args.depth == "advanced" else 1)
    print(f"{len(queries)} searches, about {cost} Tavily credits ({args.depth}).")
    if args.dry_run:
        for q in queries:
            print(f"  - {q['query']}" + ("  [trusted sources only]" if q["include_domains"] else ""))
        return

    client = AsyncTavilyClient()
    sem = asyncio.Semaphore(5)  # at most 5 searches at once
    results = await asyncio.gather(*(run_query(client, q, args.depth, sem) for q in queries))

    out = save(list(results), started)
    summary = json.loads((out / "summary.json").read_text())
    print(f"Done: {summary['unique_pages']} unique pages from {summary['queries']} searches.")
    if summary["failed"]:
        print(f"Failed searches ({len(summary['failed'])}): {summary['failed']}")
    print(f"Saved to {out.relative_to(Path.cwd()) if out.is_relative_to(Path.cwd()) else out}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect raw Miami event search results with Tavily.")
    parser.add_argument("--goals", nargs="+", default=list(GOAL_QUERIES), choices=list(GOAL_QUERIES))
    parser.add_argument("--neighborhoods", nargs="*", default=NEIGHBORHOODS)
    parser.add_argument("--depth", choices=["basic", "advanced"], default="basic")
    parser.add_argument("--limit", type=int, help="Only run the first N searches (for testing).")
    parser.add_argument("--dry-run", action="store_true", help="Print the searches without running them.")
    args = parser.parse_args()

    load_dotenv(find_dotenv())
    if not args.dry_run and not os.getenv("TAVILY_API_KEY"):
        sys.exit("TAVILY_API_KEY is missing. Add it to .env.")
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
