"""Step 2 of the data pipeline: Claude reads collected pages in batches and turns them
into tagged events in the shared contract's shape, then code checks and cleans them.

Reads   data/raw/<latest>/pages.json            (from data/collect.py)
Writes  data/events.json                        all kept events + what was dropped and why
        shared/events.json                      the events, for the frontend

Run:
    uv run data/extract.py --max-pages 10           # quick test: one small batch
    uv run data/extract.py                          # top 200 pages
    uv run data/extract.py --max-pages 500 --raw data/raw/2026-12-12_140042
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import anthropic
from anthropic import AsyncAnthropic
from dotenv import find_dotenv, load_dotenv
from pydantic import BaseModel, create_model

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"
TAXONOMY = json.loads((ROOT / "shared" / "taxonomy.json").read_text())
MIAMI_TZ = ZoneInfo("America/New_York")
MODEL = "claude-opus-5-5"
DAYS_AHEAD = 90  # ignore events further out than this

# --- Output schema for Claude, built from shared/taxonomy.json -----------------


def lit(name: str):
    return Literal[tuple(TAXONOMY[name]["values"])]


# Tag fields are plain strings here (a schema with every allowed value is too large for
# structured outputs). The allowed values go in the prompt, and clean_tags() drops anything else.
TAG_FIELDS = [k for k in TAXONOMY if not k.startswith("_") and k != "kind"]
one = {k: (str, ...) for k in TAG_FIELDS if TAXONOMY[k]["pick"] == "one"}
many = {k: (list[str], ...) for k in TAG_FIELDS if TAXONOMY[k]["pick"] == "many"}

Item = create_model(
    "Item",
    source_url=(str, ...),
    kind=(lit("kind"), ...),
    title=(str, ...),
    description=(str, ...),
    start=(Optional[str], ...),
    end=(Optional[str], ...),
    available_from=(Optional[str], ...),
    available_until=(Optional[str], ...),
    recurring=(Optional[str], ...),
    venue_name=(Optional[str], ...),
    venue_address=(Optional[str], ...),
    neighborhood=(Optional[str], ...),
    other_venue_names=(list[str], ...),
    price_min=(Optional[float], ...),
    price_max=(Optional[float], ...),
    signup_type=(Optional[str], ...),  # cleaned to ticket / rsvp / walk_in in to_contract()
    signup_url=(Optional[str], ...),
    business_name=(Optional[str], ...),
    business_website=(Optional[str], ...),
    **one,
    **many,
)


class Skipped(BaseModel):
    source_url: str
    reason: str


class BatchResult(BaseModel):
    items: list[Item]  # type: ignore[valid-type]
    skipped: list[Skipped]


# --- Prompt --------------------------------------------------------------------

SYSTEM = """You turn web search results into events for Dale, an app that helps people in Miami find things to do.

Today is {today} (Miami time). For each page you get its URL, title and a text snippet.

Return items for real things a person in the Miami area can go to:
- kind "event": a specific date and time on or after today, within the next {days} days.
- kind "ongoing": available over a date range that hasn't ended (a movie run, an exhibition, a light show).
- kind "place": a specific business worth visiting any time (a coffee roaster, a studio).
One page can hold several items (a calendar or "this weekend" roundup): return each one, all with that page's source_url.

Skip (list in "skipped" with a short reason): past events, pages outside Miami-Dade County (Miami Beach, Coral Gables and other Miami-Dade cities are fine; Fort Lauderdale is not), news, general articles with no specific item, pages where you can't tell when or where it happens.

Rules:
- Use only facts in the snippet. Don't invent addresses, prices or times. Use null or "unknown" when the page doesn't say.
- Dates: ISO 8601 with the Miami offset (-05:00 in winter), e.g. 2026-12-13T09:00:00-05:00. "This Saturday" means the next Saturday from today. If only a day is known, use the date with no time for available_from/until, or T00:00:00 for start.
- Tags: pick only from the allowed values. Pick every value that clearly applies; leave lists empty if unsure.
- price_level: free, $ under $20, $$ $20-60, $$$ $60-150, $$$$ over $150.
- interaction: watch = spectator, participate = hands-on, connect = socializing is the point.
- confidence: high = official event or venue page with clear details; medium = listing site or article; low = social media post or unclear details.
- description: 1-2 plain sentences on what it is.

Allowed tag values (one = a single value, many = a list):
{tag_values}"""


def tag_values_text() -> str:
    return "\n".join(f"- {k} ({TAXONOMY[k]['pick']}): {', '.join(TAXONOMY[k]['values'])}" for k in TAG_FIELDS)


def clean_tags(item: dict) -> int:
    """Drop tag values not in the taxonomy. Returns how many were dropped."""
    bad = 0
    for k in TAG_FIELDS:
        allowed = TAXONOMY[k]["values"]
        if TAXONOMY[k]["pick"] == "one":
            if item[k] not in allowed:
                item[k] = "unknown" if "unknown" in allowed else allowed[-1]
                bad += 1
        else:
            keep = [v for v in dict.fromkeys(item[k]) if v in allowed]
            bad += len(item[k]) - len(keep)
            item[k] = keep
    return bad


def batch_prompt(pages: list[dict]) -> str:
    parts = []
    for i, p in enumerate(pages, 1):
        parts.append(f"<page {i}>\nURL: {p['url']}\nTITLE: {p['title']}\nSNIPPET: {p['content']}\n</page {i}>")
    return "\n\n".join(parts)


# --- Calling Claude ------------------------------------------------------------


# The full event schema is too large for structured outputs ("compiled grammar is too large"),
# so Claude writes JSON as text and we validate it with the same pydantic model.
FORMAT_NOTE = (
    "\n\nReply with only a JSON object, no other text: "
    '{"items": [ ... ], "skipped": [{"source_url": "...", "reason": "..."}]}. '
    "Each item has exactly these keys:\n" + json.dumps(list(Item.model_fields))
)


def parse_reply(text: str) -> BatchResult:
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in reply")
    data = json.loads(text[start:end + 1])
    items = []
    for raw_item in data.get("items", []):  # fill missing keys so one sloppy item doesn't sink the batch
        for key, field in Item.model_fields.items():
            raw_item.setdefault(key, [] if "list" in str(field.annotation) else None)
        for key in TAG_FIELDS:
            if raw_item[key] is None and TAXONOMY[key]["pick"] == "one":
                raw_item[key] = "unknown"
        items.append(raw_item)
    return BatchResult.model_validate({"items": items, "skipped": data.get("skipped", [])})


async def read_batch(client: AsyncAnthropic, system: str, pages: list[dict], sem: asyncio.Semaphore,
                     n: int, total: int) -> tuple[list[dict], list[dict], str | None]:
    async with sem:
        started = time.time()
        error = None
        for attempt in (1, 2):
            try:
                response = await client.beta.messages.create(
                    model=MODEL,
                    max_tokens=16000,
                    system=system + FORMAT_NOTE,
                    messages=[{"role": "user", "content": batch_prompt(pages)}],
                    output_config={"effort": "low"},
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",
                )
            except anthropic.APIStatusError as exc:
                error = f"API error {exc.status_code}: {exc.message}"
                continue
            except anthropic.APIConnectionError as exc:
                error = f"connection error: {exc}"
                continue
            if response.stop_reason == "refusal":
                return [], [], "refused"
            if response.stop_reason == "max_tokens":
                error = "reply cut off (try a smaller --batch-size)"
                continue
            text = "".join(b.text for b in response.content if b.type == "text")
            try:
                out = parse_reply(text)
            except Exception as exc:  # bad JSON or wrong shape: try once more
                error = f"could not read reply: {type(exc).__name__}: {str(exc)[:200]}"
                continue
            print(f"  batch {n}/{total}: {len(out.items)} items, {len(out.skipped)} skipped, "
                  f"{time.time() - started:.0f}s")
            return [i.model_dump() for i in out.items], [s.model_dump() for s in out.skipped], None
        print(f"  batch {n}/{total}: failed ({error[:80]})")
        return [], [], error


# --- Checks and cleanup in code -------------------------------------------------


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=MIAMI_TZ)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60]


def check(item: dict, now: datetime, valid_urls: set[str]) -> str | None:
    """Return a reason to drop the item, or None to keep it."""
    if item["source_url"] not in valid_urls:
        return "source_url not one of the pages"
    if item["kind"] == "event":
        start = parse_dt(item["start"])
        if not start:
            return "event without a clear start date"
        end = parse_dt(item["end"]) or start + timedelta(hours=3)
        if end < now:
            return "already over"
        if start > now + timedelta(days=DAYS_AHEAD):
            return f"more than {DAYS_AHEAD} days away"
    if item["kind"] == "ongoing":
        until = parse_dt(item["available_until"])
        if until and until < now - timedelta(days=1):
            return "run already ended"
    return None


def signup_kind(value: str | None) -> str | None:
    v = (value or "").lower().replace("-", "_").replace(" ", "_")
    if not v or v in ("none", "null", "unknown"):
        return None
    if "rsvp" in v or "register" in v or "free" in v:
        return "rsvp"
    if "walk" in v or "door" in v or "drop" in v:
        return "walk_in"
    return "ticket"


def to_contract(item: dict, collected_at: str) -> dict:
    item["signup_type"] = signup_kind(item["signup_type"])
    when = item["start"] or item["available_from"] or ""
    host = urlparse(item["source_url"]).netloc.removeprefix("www.")
    return {
        "id": f"{item['kind']}_{slug(item['title'])}_{when[:10]}".rstrip("_"),
        "kind": item["kind"],
        "title": item["title"],
        "description": item["description"],
        "goals": item["goals"],
        "topics": item["topics"],
        "start": item["start"],
        "end": item["end"],
        "available_from": item["available_from"],
        "available_until": item["available_until"],
        "recurring": item["recurring"],
        "time_of_day": item["time_of_day"],
        "venue": {"name": item["venue_name"], "address": item["venue_address"],
                  "neighborhood": item["neighborhood"], "lat": None, "lng": None},
        "other_venues": [{"name": n, "address": None, "neighborhood": None, "lat": None, "lng": None}
                         for n in item["other_venue_names"]],
        "price": {"min": item["price_min"], "max": item["price_max"]},
        "price_level": item["price_level"],
        "payment": item["payment"],
        "planning": item["planning"],
        "signup": ({"type": item["signup_type"], "url": item["signup_url"]}
                   if item["signup_type"] or item["signup_url"] else None),
        "interaction": item["interaction"],
        "good_for": item["good_for"],
        "crowd_size": item["crowd_size"],
        "energy": item["energy"],
        "duration": item["duration"],
        "dress": item["dress"],
        "language": item["language"],
        "format": item["format"],
        "setting": item["setting"],
        "audience": item["audience"],
        "vibe": item["vibe"],
        "food_drink": item["food_drink"],
        "special": item["special"],
        "organizer": item["organizer"],
        "business": ({"name": item["business_name"], "website": item["business_website"]}
                     if item["business_name"] else None),
        "status": "scheduled",
        "confidence": item["confidence"],
        "source": {"name": host, "url": item["source_url"], "last_checked": collected_at},
        "image_url": None,
        "why": None,
    }


CONFIDENCE_RANK = {"high": 3, "medium": 2, "low": 1}


def dedupe(events: list[dict]) -> tuple[list[dict], int]:
    """Same title and same day: keep the most trusted one, remember the other sources."""
    kept: dict[str, dict] = {}
    for e in events:
        key = e["id"]
        if key not in kept:
            e["also_seen_at"] = []
            kept[key] = e
            continue
        current = kept[key]
        if CONFIDENCE_RANK[e["confidence"]] > CONFIDENCE_RANK[current["confidence"]]:
            e["also_seen_at"] = current["also_seen_at"] + [current["source"]["url"]]
            kept[key] = e
        else:
            current["also_seen_at"].append(e["source"]["url"])
    return list(kept.values()), len(events) - len(kept)


# --- Main ----------------------------------------------------------------------


async def main_async(args: argparse.Namespace) -> None:
    raw = Path(args.raw) if args.raw else sorted(p for p in RAW_DIR.iterdir() if p.is_dir())[-1]
    pages = json.loads((raw / "pages.json").read_text())[: args.max_pages]
    collected_at = json.loads((raw / "summary.json").read_text())["collected_at"]
    now = datetime.now(MIAMI_TZ)

    batches = [pages[i:i + args.batch_size] for i in range(0, len(pages), args.batch_size)]
    print(f"Reading {len(pages)} pages from {raw.name} in {len(batches)} batches ({MODEL}).")

    system = SYSTEM.format(today=now.strftime("%A %B %d, %Y"), days=DAYS_AHEAD, tag_values=tag_values_text())
    client = AsyncAnthropic()
    sem = asyncio.Semaphore(args.parallel)
    results = await asyncio.gather(*(read_batch(client, system, b, sem, n, len(batches))
                                     for n, b in enumerate(batches, 1)))

    valid_urls = {p["url"] for p in pages}
    kept, dropped, failed, bad_tags = [], [], [], 0
    for (items, skipped, error), batch in zip(results, batches):
        if error:
            failed.append({"error": error, "urls": [p["url"] for p in batch]})
        dropped += [{"url": s["source_url"], "reason": s["reason"], "by": "claude"} for s in skipped]
        for item in items:
            bad_tags += clean_tags(item)
            reason = check(item, now, valid_urls)
            if reason:
                dropped.append({"url": item["source_url"], "title": item["title"], "reason": reason, "by": "check"})
            else:
                kept.append(to_contract(item, collected_at))

    events, merged = dedupe(kept)
    events.sort(key=lambda e: e["start"] or e["available_from"] or "9999")

    note = f"Real events extracted by data/extract.py from {raw.name}. Shape: shared/CONTRACT.md."
    (ROOT / "shared" / "events.json").write_text(json.dumps(
        {"_note": note, "generated_at": now.isoformat(), "events": events}, indent=2, ensure_ascii=False))
    (ROOT / "data" / "events.json").write_text(json.dumps(
        {"generated_at": now.isoformat(), "raw": raw.name, "pages_read": len(pages),
         "kept": len(events), "duplicates_merged": merged, "dropped": dropped, "failed_batches": failed,
         "events": events}, indent=2, ensure_ascii=False))

    by_kind: dict[str, int] = {}
    for e in events:
        by_kind[e["kind"]] = by_kind.get(e["kind"], 0) + 1
    print(f"\nKept {len(events)} items {by_kind}; merged {merged} duplicates; dropped {len(dropped)}; "
          f"removed {bad_tags} tag values not in the taxonomy.")
    if failed:
        print(f"{len(failed)} batches failed (see data/events.json).")
    print("Wrote shared/events.json (for the frontend) and data/events.json (with drop reasons).")


def main() -> None:
    parser = argparse.ArgumentParser(description="Turn collected pages into tagged events with Claude.")
    parser.add_argument("--raw", help="A data/raw/<timestamp> folder. Default: the latest.")
    parser.add_argument("--max-pages", type=int, default=200, help="Read only the top N pages by relevance.")
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--parallel", type=int, default=8, help="Batches sent to Claude at once.")
    args = parser.parse_args()

    load_dotenv(find_dotenv())
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
