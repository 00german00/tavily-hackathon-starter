"""Step 1 of the data pipeline: collect raw search results about Miami events and places.

Runs Tavily searches by goal (city-wide), by neighborhood, and by niche interest
(hackathons, wine tastings, pottery classes...), including searches limited to the
sites where niche events get posted (Luma, Devpost, Meetup, Eventbrite...), and
public posts on social media (Instagram, X, TikTok, Linktree) and nightlife sites
(Resident Advisor, Dice, Posh, Fever).
Saves everything raw to data/raw/<timestamp>/ so later steps (extract, check, tag)
can be re-run without paying for the searches again.

Run:
    uv run data/collect.py --dry-run            # show the queries, spend nothing
    uv run data/collect.py --limit 3            # quick test: first 3 queries
    uv run data/collect.py                      # full run
    uv run data/collect.py --goals give_back date_night --depth advanced
    uv run data/collect.py --goals --neighborhoods --interests hackathons wine --channels   # niche only
    uv run data/collect.py --goals --neighborhoods --interests --channels social_media     # social only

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

# Sites where niche events are posted. Broad searches rarely reach these.
PLATFORMS: dict[str, list[str]] = {
    "tech": ["lu.ma", "devpost.com", "eventbrite.com", "meetup.com"],
    "social": ["meetup.com", "partiful.com", "eventbrite.com", "lu.ma"],
    "food_drink": ["localwineevents.com", "totalwine.com", "resy.com", "eventbrite.com"],
    "classes": ["eventbrite.com", "meetup.com", "lu.ma"],
}

# Niche interests: searched by name on the open web, and on their platform if one is set.
# Later, onboarding interests can choose which of these to run.
INTERESTS: dict[str, dict] = {
    "hackathons":    {"goal": "grow_professionally", "terms": ["hackathon"], "platform": "tech"},
    "startups":      {"goal": "grow_professionally", "terms": ["startup pitch night", "founder meetup"], "platform": "tech"},
    "wine":          {"goal": "date_night", "terms": ["wine tasting"], "platform": "food_drink"},
    "food":          {"goal": "date_night", "terms": ["supper club", "pop-up dinner"], "platform": "food_drink"},
    "craft_beer":    {"goal": "pure_fun", "terms": ["brewery event"], "platform": None},
    "coffee":        {"goal": "local_gems", "terms": ["coffee cupping", "specialty coffee event"], "platform": None},
    "art_classes":   {"goal": "learn_skill", "terms": ["pottery class", "painting class"], "platform": "classes"},
    "dance":         {"goal": "learn_skill", "terms": ["salsa class"], "platform": "classes"},
    "fitness":       {"goal": "learn_skill", "terms": ["outdoor yoga", "run club"], "platform": "social"},
    "books":         {"goal": "get_cultured", "terms": ["book club", "author talk"], "platform": "social"},
    "film":          {"goal": "get_cultured", "terms": ["film screening"], "platform": None},
    "comedy":        {"goal": "pure_fun", "terms": ["comedy open mic"], "platform": None},
    "games":         {"goal": "pure_fun", "terms": ["board game night", "chess club"], "platform": "social"},
    "languages":     {"goal": "learn_skill", "terms": ["language exchange"], "platform": "social"},
}

# Channels: public posts and listings on social media and nightlife sites.
# Tavily searches indexed public posts (it can't browse a hashtag page like the app does).
# Social posts are messy (dates in images, "this Saturday"), so later steps should trust them less.
CHANNELS: dict[str, dict] = {
    "social_media": {
        "sites": ["instagram.com", "x.com", "tiktok.com", "linktr.ee"],
        "terms": [
            "#miamievents this weekend",
            "Miami pop-up this weekend",
            "Miami weekend lineup things to do",
            "Miami event rescheduled OR cancelled",  # feeds the change check later
        ],
        "goal": None,
        "time_range": "week",  # posts go stale fast
    },
    "nightlife": {
        "sites": ["ra.co", "dice.fm", "posh.vip", "feverup.com"],
        "terms": ["Miami party", "Miami live music", "Miami DJ set"],
        "goal": "pure_fun",
        "time_range": "month",
    },
}

# ---------------------------------------------------------------------------


def build_queries(goals: list[str], neighborhoods: list[str], interests: list[str],
                  channels: list[str], month: str) -> list[dict]:
    """Each query: {id, query, goal, interest, channel, neighborhood, include_domains, time_range}."""
    queries = []
    for goal in goals:
        for term in GOAL_QUERIES[goal]:
            queries.append({"query": f"{term} Miami {month}", "goal": goal})
    for hood in neighborhoods:
        queries.append({"query": f"events in {hood} Miami {month}", "neighborhood": hood})
    queries.append({"query": f"Miami events {month}", "include_domains": TRUSTED_DOMAINS})

    for name in interests:
        spec = INTERESTS[name]
        for term in spec["terms"]:
            queries.append({"query": f"{term} Miami {month}", "goal": spec["goal"], "interest": name})
        if spec["platform"]:
            # No month in the text: event pages on these sites often don't spell it out.
            queries.append({"query": f"{spec['terms'][0]} Miami", "goal": spec["goal"], "interest": name,
                            "include_domains": PLATFORMS[spec["platform"]]})

    for name in channels:
        spec = CHANNELS[name]
        for term in spec["terms"]:
            queries.append({"query": term, "goal": spec["goal"], "channel": name,
                            "include_domains": spec["sites"], "time_range": spec["time_range"]})

    unique: dict[str, dict] = {}
    for q in queries:
        for key in ("goal", "interest", "channel", "neighborhood", "include_domains"):
            q.setdefault(key, None)
        q.setdefault("time_range", "month")
        q["id"] = slug(q["query"] + ("-sites" if q["include_domains"] else ""))
        unique.setdefault(q["id"], q)  # the same search from a goal and an interest runs once
    return list(unique.values())


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80]


async def run_query(client: AsyncTavilyClient, q: dict, depth: str, sem: asyncio.Semaphore) -> dict:
    kwargs = {
        "query": q["query"],
        "search_depth": depth,
        "max_results": 10,
        "time_range": q["time_range"],  # only pages published recently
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
            page["found_by"].append({"query": r["query"], "goal": r["goal"], "interest": r["interest"],
                                     "channel": r["channel"], "neighborhood": r["neighborhood"],
                                     "sites_only": bool(r["include_domains"])})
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
    queries = build_queries(args.goals, args.neighborhoods, args.interests, args.channels, month)
    if args.limit:
        queries = queries[: args.limit]

    cost = len(queries) * (2 if args.depth == "advanced" else 1)
    print(f"{len(queries)} searches, about {cost} Tavily credits ({args.depth}).")
    if args.dry_run:
        for q in queries:
            sites = f"  [only {', '.join(q['include_domains'])}]" if q["include_domains"] else ""
            print(f"  - {q['query']}{sites}")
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
    # Pass a flag with no values to skip that group, e.g. --goals --neighborhoods (interests only).
    parser.add_argument("--goals", nargs="*", default=list(GOAL_QUERIES), choices=list(GOAL_QUERIES))
    parser.add_argument("--neighborhoods", nargs="*", default=NEIGHBORHOODS)
    parser.add_argument("--interests", nargs="*", default=list(INTERESTS), choices=list(INTERESTS))
    parser.add_argument("--channels", nargs="*", default=list(CHANNELS), choices=list(CHANNELS))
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
