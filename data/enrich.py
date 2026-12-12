"""Step 3 of the data pipeline: score how complete each event is, and for the
incomplete ones go back to the web for the missing details.

1. Score every event 0-1 on the fields that matter for deciding to go
   (time, where, price, signup link, crowd size / duration).
2. For events under --threshold:
   a. Tavily extract on the event's own page (full text instead of a short snippet).
   b. If that page gives nothing useful, one targeted Tavily search for the event.
3. Claude reads the full text and fills in ONLY the missing fields.
   It can also mark an event cancelled / sold out if the page says so.

Reads and updates  data/events.json  and  shared/events.json  (adds `completeness`).

Run:
    uv run data/enrich.py --dry-run          # show scores and what would be enriched
    uv run data/enrich.py --max 5            # quick test
    uv run data/enrich.py                    # enrich everything under the threshold
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import anthropic
from anthropic import AsyncAnthropic
from dotenv import find_dotenv, load_dotenv
from tavily import AsyncTavilyClient

ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = ROOT / "data" / "events.json"
SHARED_FILE = ROOT / "shared" / "events.json"
TAXONOMY = json.loads((ROOT / "shared" / "taxonomy.json").read_text())
MIAMI_TZ = ZoneInfo("America/New_York")
MODEL = "claude-opus-5-5"
PAGE_CHARS = 6000  # how much page text Claude sees per event

# --- 1. Completeness score ------------------------------------------------------


def has_time(value: str | None) -> bool:
    return bool(value) and "T" in value and not value[11:16] == "00:00"


def completeness(e: dict) -> tuple[float, list[str]]:
    """Score 0-1 and the list of missing fields."""
    checks = []
    if e["kind"] == "event":
        checks.append(("start_time", 0.25, has_time(e["start"])))
    elif e["kind"] == "ongoing":
        checks.append(("dates", 0.25, bool(e["available_from"] or e["available_until"])))
    else:  # places: opening hours live in `recurring`
        checks.append(("hours", 0.25, bool(e["recurring"])))
    checks += [
        ("where", 0.25, bool(e["venue"]["neighborhood"] or e["venue"]["address"])),
        ("price", 0.25, e["price_level"] != "unknown"),
        ("signup_link", 0.15, e["kind"] == "place" or bool(e["signup"] and e["signup"]["url"])),
        ("crowd_or_duration", 0.10, e["crowd_size"] != "unknown" or e["duration"] != "unknown"),
    ]
    score = sum(w for _, w, ok in checks if ok)
    return round(score, 2), [name for name, _, ok in checks if not ok]


# --- 2. Fetch full page text ------------------------------------------------------


def window(text: str, title: str) -> str:
    """List pages hold many events: keep the text around this event's title."""
    if len(text) <= PAGE_CHARS:
        return text
    for probe in (title, title[:30], title.split(" at ")[0][:25]):
        i = text.lower().find(probe.lower())
        if i != -1:
            start = max(0, i - PAGE_CHARS // 3)
            return text[start:start + PAGE_CHARS]
    return text[:PAGE_CHARS]


async def fetch_pages(tavily: AsyncTavilyClient, urls: list[str]) -> dict[str, str]:
    texts: dict[str, str] = {}
    for i in range(0, len(urls), 20):  # extract takes up to 20 URLs per call
        try:
            response = await tavily.extract(urls=urls[i:i + 20], extract_depth="basic", format="markdown")
        except Exception as exc:
            print(f"  extract failed for {len(urls[i:i + 20])} pages: {type(exc).__name__}")
            continue
        for r in response.get("results", []):
            texts[r["url"]] = r.get("raw_content") or ""
    return texts


async def search_for(tavily: AsyncTavilyClient, e: dict, sem: asyncio.Semaphore) -> tuple[str, str] | None:
    """One targeted search when the event's own page didn't help."""
    venue = e["venue"]["name"] or ""
    day = (e["start"] or e["available_from"] or "")[:10]
    query = f"{e['title']} {venue} Miami {day} tickets".strip()
    async with sem:
        try:
            r = await tavily.search(query=query, max_results=3, search_depth="basic", include_raw_content="markdown")
        except Exception:
            return None
    for item in r.get("results", []):
        if item.get("raw_content"):
            return item["url"], item["raw_content"]
    return None


# --- 3. Claude fills the gaps -------------------------------------------------------

# check.py flag -> the missing detail to ask for.
FLAG_FIELDS = {"no_venue": "venue", "no_neighborhood": "neighborhood", "no_signup_link": "signup_link",
               "no_end_date": "end date", "low_confidence": "confirm date, time and place"}

FILL_FIELDS = {
    "start": "ISO 8601 with Miami offset, e.g. 2026-12-13T20:00:00-05:00",
    "end": "same format or null",
    "venue_name": "string or null",
    "venue_address": "street address or null",
    "neighborhood": "Miami neighborhood or city (Wynwood, Brickell, Miami Beach...) or null",
    "price_min": "number in USD or null",
    "price_max": "number in USD or null",
    "price_level": "one of: " + ", ".join(TAXONOMY["price_level"]["values"]),
    "signup_url": "URL to buy tickets / RSVP, or null",
    "available_until": "last day (YYYY-MM-DD) for exhibitions, films and other ongoing items, or null",
    "crowd_size": "one of: " + ", ".join(TAXONOMY["crowd_size"]["values"]),
    "duration": "one of: " + ", ".join(TAXONOMY["duration"]["values"]),
    "status": "one of: scheduled, changed, sold_out, cancelled",
    "page_matches_event": "true if the page is clearly about this event, else false",
}

SYSTEM = """You fill in missing details for events in Miami, using the full text of a web page.
Today is {today}. Use only facts stated on the page. If the page doesn't say, return null (or "unknown").
If the page is clearly about a different event, set page_matches_event to false and leave the rest null.
Reply with only a JSON object mapping each event id to its updates, no other text:
{{"<id>": {{{fields}}}}}"""


def event_brief(e: dict, missing: list[str]) -> str:
    return json.dumps({
        "id": e["id"], "title": e["title"], "kind": e["kind"], "start": e["start"],
        "available_from": e["available_from"], "venue": e["venue"]["name"], "missing": missing,
    }, ensure_ascii=False)


async def fill_batch(client: AsyncAnthropic, system: str, batch: list[tuple[dict, list[str], str, str]],
                     sem: asyncio.Semaphore) -> dict:
    parts = [f"<event>\n{event_brief(e, missing)}\nPAGE ({url}):\n{text}\n</event>"
             for e, missing, url, text in batch]
    async with sem:
        for _ in (1, 2):
            try:
                response = await client.beta.messages.create(
                    model=MODEL, max_tokens=8000, system=system,
                    messages=[{"role": "user", "content": "\n\n".join(parts)}],
                    output_config={"effort": "low"},
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                )
            except (anthropic.APIStatusError, anthropic.APIConnectionError) as exc:
                print(f"  Claude error: {type(exc).__name__}")
                continue
            if response.stop_reason == "refusal":
                return {}
            text = "".join(b.text for b in response.content if b.type == "text")
            try:
                return json.loads(text[text.find("{"): text.rfind("}") + 1])
            except json.JSONDecodeError:
                continue
    return {}


def merge(e: dict, upd: dict, url: str, now: str) -> list[str]:
    """Copy in only fields that were missing. Returns the names of fields filled."""
    if not isinstance(upd, dict) or upd.get("page_matches_event") is False:
        return []
    filled = []

    def take(key, current_missing, value, setter):
        if current_missing and value not in (None, "", "unknown"):
            setter(value)
            filled.append(key)

    take("start", not has_time(e["start"]) and e["kind"] == "event", upd.get("start"), lambda v: e.update(start=v))
    take("end", not e["end"], upd.get("end"), lambda v: e.update(end=v))
    take("available_until", e["kind"] == "ongoing" and not e.get("available_until"), upd.get("available_until"),
         lambda v: e.update(available_until=v))
    take("venue_name", not e["venue"]["name"], upd.get("venue_name"), lambda v: e["venue"].update(name=v))
    take("address", not e["venue"]["address"], upd.get("venue_address"), lambda v: e["venue"].update(address=v))
    take("neighborhood", not e["venue"]["neighborhood"], upd.get("neighborhood"),
         lambda v: e["venue"].update(neighborhood=v))
    take("price_min", e["price"]["min"] is None, upd.get("price_min"), lambda v: e["price"].update(min=v))
    take("price_max", e["price"]["max"] is None, upd.get("price_max"), lambda v: e["price"].update(max=v))
    for key in ("price_level", "crowd_size", "duration"):
        if upd.get(key) in TAXONOMY[key]["values"]:
            take(key, e[key] == "unknown", upd[key], lambda v, k=key: e.update({k: v}))
    if upd.get("signup_url") and not (e["signup"] and e["signup"]["url"]):
        e["signup"] = {"type": (e["signup"] or {}).get("type") or "ticket", "url": upd["signup_url"]}
        filled.append("signup_link")
    if upd.get("status") in ("changed", "sold_out", "cancelled"):
        e["status"] = upd["status"]
        filled.append(f"status={upd['status']}")
    if filled:
        e.setdefault("enriched_from", []).append(url)
        e["source"]["last_checked"] = now
        if url == e["source"]["url"] and e["confidence"] != "high" and not any(
                s in url for s in ("instagram.com", "x.com", "tiktok.com", "facebook.com")):
            e["confidence"] = "high" if e["confidence"] == "medium" else "medium"
    return filled


# --- Main ----------------------------------------------------------------------------


async def main_async(args: argparse.Namespace) -> None:
    data = json.loads(DATA_FILE.read_text())
    events = data["events"]
    now = datetime.now(MIAMI_TZ)

    todo = []
    for e in events:
        e["completeness"], missing = completeness(e)
        # Flags from check.py: things worth another look even when the score is fine.
        recheck = [FLAG_FIELDS[f] for f in e.get("flags", []) if f in FLAG_FIELDS and FLAG_FIELDS[f] not in missing]
        if e["completeness"] < args.threshold or recheck:
            todo.append((e, missing + recheck))
    todo.sort(key=lambda t: (not t[0].get("flags"), t[0]["completeness"]))  # flagged first
    todo = todo[: args.max] if args.max else todo
    avg = sum(e["completeness"] for e in events) / max(len(events), 1)
    flagged = sum(1 for e, _ in todo if e.get("flags"))
    print(f"{len(events)} events, average completeness {avg:.2f}; {len(todo)} to enrich "
          f"(under {args.threshold}, or flagged by check.py: {flagged}).")
    if args.dry_run:
        for e, missing in todo:
            print(f"  {e['completeness']:.2f}  {e['title'][:55]:55}  missing: {', '.join(missing)}")
        return

    tavily, claude = AsyncTavilyClient(), AsyncAnthropic()
    started = time.time()

    # a. The events' own pages
    urls = sorted({e["source"]["url"] for e, _ in todo})
    pages = await fetch_pages(tavily, urls)
    print(f"Read {len(pages)}/{len(urls)} source pages in full.")

    # b. A targeted search where the own page gave little
    sem = asyncio.Semaphore(5)
    need_search = [(e, m) for e, m in todo if len(pages.get(e["source"]["url"], "")) < 300]
    found = await asyncio.gather(*(search_for(tavily, e, sem) for e, _ in need_search))
    extra = {e["id"]: hit for (e, _), hit in zip(need_search, found) if hit}
    print(f"Searched for {len(need_search)} events with thin pages; found pages for {len(extra)}.")

    # c. Claude fills the gaps, 5 events per call
    jobs = []
    for e, missing in todo:
        if e["id"] in extra:
            url, text = extra[e["id"]]
        elif len(pages.get(e["source"]["url"], "")) >= 300:
            url, text = e["source"]["url"], pages[e["source"]["url"]]
        else:
            continue
        jobs.append((e, missing, url, window(text, e["title"])))
    system = SYSTEM.format(today=now.strftime("%A %B %d, %Y"),
                           fields=", ".join(f'"{k}": {v}' for k, v in FILL_FIELDS.items()))
    batches = [jobs[i:i + 5] for i in range(0, len(jobs), 5)]
    claude_sem = asyncio.Semaphore(8)
    replies = await asyncio.gather(*(fill_batch(claude, system, b, claude_sem) for b in batches))

    improved, filled_counts = 0, {}
    for batch, reply in zip(batches, replies):
        for e, _, url, _ in batch:
            filled = merge(e, reply.get(e["id"], {}), url, now.isoformat())
            if filled:
                improved += 1
                for f in filled:
                    filled_counts[f] = filled_counts.get(f, 0) + 1
            e["completeness"], _ = completeness(e)

    new_avg = sum(e["completeness"] for e in events) / max(len(events), 1)
    print(f"Improved {improved} events in {time.time() - started:.0f}s. Fields filled: {filled_counts}")
    print(f"Average completeness {avg:.2f} -> {new_avg:.2f}.")

    data["enriched_at"] = now.isoformat()
    DATA_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    shared = json.loads(SHARED_FILE.read_text())
    shared["events"] = events
    SHARED_FILE.write_text(json.dumps(shared, indent=2, ensure_ascii=False))
    print("Updated data/events.json and shared/events.json.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Fill in missing event details from full web pages.")
    parser.add_argument("--threshold", type=float, default=0.7, help="Enrich events scoring below this.")
    parser.add_argument("--max", type=int, help="Only enrich the N least complete events.")
    parser.add_argument("--dry-run", action="store_true", help="Show scores without fetching anything.")
    args = parser.parse_args()
    load_dotenv(find_dotenv())
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
