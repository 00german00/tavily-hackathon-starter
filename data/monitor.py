"""Daily Tavily monitor: re-read the pages of events people are going to, and record what changed.

A Tavily extract monitor (see .agents/skills, tavily-monitor):
  - URLs: each watched event's own page (its sign-up page, else its source page).
  - Tavily extract with the event's title as the query, so on a calendar or list page we only
    keep the part about this event. Its sha256 is the snapshot.
  - Alert when: that hash changed since the last run, AND Claude, reading the new text, finds the
    event's time, price or status (sold out, cancelled) is different from our data.
    A page that couldn't be read this run is not an alert: it keeps its old snapshot.
  - Changes go into data/events.json and shared/events.json (status "changed", "sold_out" or
    "cancelled", plus the new fields), and every page read sets source.last_checked.
    The Dale server's check_for_updates compares these to what the person saw, and tells them.

Which events: the ones marked "going" in the Dale server's state file, if it's on this machine
(frontend/claude-app/state/users.json, or CITY_PICKS_STATE). Otherwise every event in the next
--days days (default 7), so the data stays fresh for whoever is going.

Cadence: daily. The first run only saves the baseline in monitors/Dale watched events/.
Cost: 1 Tavily extract per event (basic), and one Claude call for the pages that changed.

Run:
    uv run data/monitor.py              # check, update events, save the new snapshot
    uv run data/monitor.py --dry-run    # report changes only
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import anthropic
from dotenv import find_dotenv, load_dotenv
from tavily import TavilyClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "data"))
from images import LIST_PAGE  # noqa: E402

FILES = [ROOT / "data" / "events.json", ROOT / "shared" / "events.json"]
MONITOR_DIR = ROOT / "monitors" / "Dale watched events"
SNAPSHOT = MONITOR_DIR / "snapshot.json"
STATE_FILE = Path(os.getenv("CITY_PICKS_STATE", ROOT / "frontend" / "claude-app" / "state" / "users.json"))
TZ = ZoneInfo("America/New_York")
MODEL = "claude-opus-5-5"

CHECK_PROMPT = """You keep a Miami events app up to date. For each event you get what we have on file and
the text of its page as it reads today. Report only real changes the page clearly states:
- status: "cancelled", "sold_out", "postponed" or null (no change). Sold out only if no tickets at all.
- start / end: new ISO 8601 times with the -05:00 offset, only if the date or time moved. Else null.
- price_min / price_max: new numbers in USD, only if the page clearly shows a different price. Else null.
- note: what changed in under 12 words, or null.
If the page doesn't mention the event, or you're unsure, return all nulls.
Reply with only JSON: {"<id>": {"status": ..., "start": ..., "end": ..., "price_min": ..., "price_max": ..., "note": ...}}"""


def now() -> datetime:
    return datetime.now(TZ)


def is_over(e: dict) -> bool:
    end = e.get("end") or e.get("start")
    if e.get("available_until"):
        return date.fromisoformat(e["available_until"][:10]) < now().date()
    if not end:
        return False
    if len(end) == 10:
        return date.fromisoformat(end) < now().date()
    return datetime.fromisoformat(end) < now()


def page_of(e: dict) -> str | None:
    """The page that speaks for this event: its sign-up page, else where we found it."""
    signup = (e.get("signup") or {}).get("url")
    if signup and not LIST_PAGE.search(signup):
        return signup
    return (e.get("source") or {}).get("url") or signup


def watched_ids() -> set[str] | None:
    if not STATE_FILE.exists():
        return None
    users = json.loads(STATE_FILE.read_text())
    return {eid for u in users.values() for eid in (u.get("watching") or {})}


def pick_events(events: list[dict], days: int) -> tuple[list[dict], str]:
    ids = watched_ids()
    if ids is not None:
        return [e for e in events if e["id"] in ids and not is_over(e)], f"{len(ids)} watched in {STATE_FILE.name}"
    horizon = (now() + timedelta(days=days)).date().isoformat()
    soon = [e for e in events if not is_over(e) and e.get("status") != "cancelled"
            and ((e.get("start") or "")[:10] <= horizon or e.get("kind") == "ongoing")]
    return soon, f"no watch list here, so every event in the next {days} days"


def read_page(tavily: TavilyClient, e: dict) -> dict | None:
    """The part of the event's page about this event, via Tavily extract."""
    url = page_of(e)
    if not url:
        return None
    try:
        res = tavily.extract(urls=[url], query=e["title"], chunks_per_source=3, extract_depth="basic",
                             format="text", timeout=30)
    except Exception:
        return None
    pages = res.get("results") or []
    text = (pages[0].get("raw_content") or "").strip() if pages else ""
    if not text:
        return None
    text = re.sub(r"\s+", " ", text)[:4000]
    return {"url": url, "sha256": hashlib.sha256(text.encode()).hexdigest(), "text": text}


def ask_claude(client: anthropic.Anthropic, items: list[tuple[dict, dict]]) -> dict:
    lines = []
    for e, page in items:
        have = {k: e.get(k) for k in ("start", "end", "status")} | {"price": e.get("price"),
                                                                      "venue": (e.get("venue") or {}).get("name")}
        lines.append(f'## {e["id"]}\nTitle: {e["title"]}\nOn file: {json.dumps(have)}\nPage ({page["url"]}):\n{page["text"]}')
    for attempt in (1, 2):
        try:
            response = client.beta.messages.create(
                model=MODEL, max_tokens=8000, system=CHECK_PROMPT,
                messages=[{"role": "user", "content": "\n\n".join(lines)}],
                output_config={"effort": "low"},
                betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            )
        except anthropic.APIError as exc:
            print(f"  Claude error ({type(exc).__name__}){', retrying' if attempt == 1 else ''}")
            continue
        if response.stop_reason == "refusal":
            return {}
        text = "".join(b.text for b in response.content if b.type == "text")
        match = re.search(r"\{.*\}", text, re.S)
        try:
            return json.loads(match.group(0)) if match else {}
        except json.JSONDecodeError:
            continue
    return {}


def apply(e: dict, found: dict) -> list[str]:
    """Write Claude's findings into the event. Returns what changed, in words."""
    said, moved = [], False  # moved: a value we had is now different (not just filled in)
    status = found.get("status")
    if status in ("cancelled", "sold_out") and e.get("status") != status:
        e["status"] = status
        said.append(status.replace("_", " "))
    for f in ("start", "end"):
        new = found.get(f)
        if new and new != e.get(f):
            try:
                datetime.fromisoformat(new)
            except ValueError:
                continue
            said.append(f"{f} {e.get(f)} -> {new}")
            moved |= e.get(f) is not None
            e[f] = new
    price = dict(e.get("price") or {})
    for k in ("min", "max"):
        new = found.get(f"price_{k}")
        if isinstance(new, (int, float)) and new != price.get(k):
            said.append(f"price {k} {price.get(k)} -> {new}")
            moved |= price.get(k) is not None
            price[k] = new
    if price != (e.get("price") or {}):
        e["price"] = price
    if moved and e.get("status") == "scheduled":
        e["status"] = "changed"
    if status == "postponed":
        e["status"] = "changed"
        said.append("postponed")
    return said


def main() -> None:
    parser = argparse.ArgumentParser(description="Re-read watched events' pages and record changes.")
    parser.add_argument("--days", type=int, default=7, help="Without a watch list: events in the next N days.")
    parser.add_argument("--dry-run", action="store_true", help="Report only; change nothing.")
    args = parser.parse_args()
    load_dotenv(find_dotenv())
    tavily, claude = TavilyClient(), anthropic.Anthropic()

    events = json.loads(FILES[0].read_text())["events"]
    todo, why = pick_events(events, args.days)
    print(f"Checking {len(todo)} events ({why}) with Tavily extract...")
    with ThreadPoolExecutor(max_workers=8) as pool:
        pages = dict(zip([e["id"] for e in todo], pool.map(lambda e: read_page(tavily, e), todo)))

    old = json.loads(SNAPSHOT.read_text()) if SNAPSHOT.exists() else None
    before = {p["id"]: p for p in (old or {}).get("pages", [])}
    read = {i: p for i, p in pages.items() if p}
    changed_pages = [e for e in todo if e["id"] in read and e["id"] in before
                     and read[e["id"]]["sha256"] != before[e["id"]]["sha256"]]
    print(f"Read {len(read)} of {len(todo)} pages. "
          + ("First run: saving the baseline." if old is None
             else f"{len(changed_pages)} changed since {old['ran_at']}; Claude reads those..."))

    alerts = []
    if changed_pages:
        found = ask_claude(claude, [(e, read[e["id"]]) for e in changed_pages])
        for e in changed_pages:
            said = apply(e, found.get(e["id"]) or {})
            if said:
                alerts.append((e, said, (found.get(e["id"]) or {}).get("note")))
    stamp = now().isoformat()
    for e in todo:
        if e["id"] in read:
            e.setdefault("source", {})["last_checked"] = stamp

    for e, said, note in alerts:
        print(f"  CHANGED {e['title']}: {'; '.join(said)}" + (f" ({note})" if note else ""))
    if old is not None and not alerts:
        print("  No changes to report.")
    if args.dry_run:
        print("Dry run: events and snapshot not changed.")
        return

    # Keep the old snapshot for pages that couldn't be read this run.
    keep = {i: p for i, p in before.items() if i not in read and i in pages}
    MONITOR_DIR.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(json.dumps({
        "ran_at": now().date().isoformat(), "kind": "extract",
        "pages": [{"id": i, "url": p["url"], "sha256": p["sha256"], "excerpt": p["text"][:300]}
                  for i, p in sorted({**keep, **read}.items())],
    }, indent=2, ensure_ascii=False))
    for path in FILES:
        doc = json.loads(path.read_text())
        doc["events"] = events
        path.write_text(json.dumps(doc, indent=2, ensure_ascii=False))
    print(f"Saved {SNAPSHOT.relative_to(ROOT)}; updated last_checked"
          + (f" and {len(alerts)} changed events" if alerts else "") + " in the events files.")


if __name__ == "__main__":
    main()
