"""Step 4 of the data pipeline: check the events, fix what code can decide, flag the rest.

Runs after enrich.py (and before images.py). Facts beat tags: when a tag contradicts the
event's own numbers, the numbers win.

Fixes (in place):
- price_level from the real price (lowest price, taxonomy ranges)
- duration from start and end times; time_of_day includes the start hour
- titles: drops " | extra text", "Tickets" and a trailing year; ALL CAPS -> Title Case
- neighborhoods: known spellings ("Downtown Miami" -> Downtown); plain "Miami" -> empty
- duplicates: same day and nearly the same title (or same venue) -> one event. The same show
  at several times from one source becomes one event with `showtimes`.

Flags (`flags` on each event; enrich.py re-checks flagged events first):
  no_venue, no_neighborhood, no_signup_link, no_end_date, low_confidence

Reads and updates  data/events.json  and  shared/events.json.

Run:
    uv run data/check.py
    uv run data/check.py --dry-run     # report only, change nothing
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "data"))
from enrich import completeness  # noqa: E402
from recommend import HOODS  # noqa: E402

FILES = [ROOT / "data" / "events.json", ROOT / "shared" / "events.json"]
MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec")
SHOWTIME_WORDS = re.compile(r"\s*\((?:matinee|evening|afternoon|morning|night|early show|late show|\d{1,2}(?::\d\d)?\s*[ap]m)\)", re.I)
CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}
HOOD_ALIASES = {
    "downtown miami": "Downtown", "miami design district": "Design District", "design district miami": "Design District",
    "south beach, miami beach": "South Beach", "mid-town": "Midtown", "midtown miami": "Midtown",
    "wynwood arts district": "Wynwood", "little havana, miami": "Little Havana",
}
TOO_VAGUE = {"miami", "miami, fl", "miami-dade", "miami dade", "south florida", "miami-dade county"}
RECHECK_FLAGS = ["no_venue", "no_neighborhood", "no_signup_link", "no_end_date", "low_confidence"]


def dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def has_time(value: str | None) -> bool:
    return bool(value) and "T00:00:00" not in value


# --- Fixes for single events -------------------------------------------------------


def price_level_from(price: dict) -> str | None:
    low = price.get("min") if price.get("min") is not None else price.get("max")
    if low is None:
        return None
    if low == 0 and not price.get("max"):
        return "free"
    return "$" if low < 20 else "$$" if low <= 60 else "$$$" if low <= 150 else "$$$$"


def duration_from(start: datetime, end: datetime) -> str | None:
    hours = (end - start).total_seconds() / 3600
    if hours <= 0 or hours > 24:
        return None
    return "under_1h" if hours < 1 else "1_3h" if hours <= 3 else "half_day" if hours <= 6 else "full_day"


def time_of_day_from(start: datetime) -> str:
    h = start.hour
    return "morning" if h < 12 else "afternoon" if h < 17 else "evening" if h < 21 else "late_night"


def clean_title(title: str) -> str:
    t = title.split(" | ")[0]
    t = re.sub(r"\s*[-–—:]\s*tickets?\b.*$", "", t, flags=re.I)
    t = re.sub(r"\s*\(?\b(?:get\s+)?tickets?\)?\s*$", "", t, flags=re.I)
    year = re.search(r"\s*\(?\b20\d\d\)?\s*$", t)
    if year and not t[: year.start()].lower().rstrip(" ,").endswith(MONTHS):  # keep "December 2026"
        t = t[: year.start()]
    t = t.strip(" -–—:|")
    if t.isupper() and len(t) > 3:
        t = t.title()
    return t or title


def fix_event(e: dict, fixes: Counter) -> None:
    level = price_level_from(e["price"] or {})
    if level and level != e["price_level"]:
        e["price_level"] = level
        fixes["price_level from price"] += 1

    start, end = dt(e["start"]), dt(e["end"])
    if has_time(e["start"]) and has_time(e["end"]) and e["duration"] != "multi_session":
        d = duration_from(start, end)
        if d and d != e["duration"]:
            e["duration"] = d
            fixes["duration from start/end"] += 1
    if has_time(e["start"]):
        tod = time_of_day_from(start)
        if tod not in e["time_of_day"]:
            e["time_of_day"] = sorted(set(e["time_of_day"]) | {tod})
            fixes["time_of_day from start"] += 1

    title = clean_title(e["title"])
    if title != e["title"]:
        e["title"] = title
        fixes["title cleaned"] += 1

    hood = (e["venue"].get("neighborhood") or "").strip()
    if hood.lower() in TOO_VAGUE:
        e["venue"]["neighborhood"] = None
        fixes["vague neighborhood removed"] += 1
    elif hood.lower() in HOOD_ALIASES:
        e["venue"]["neighborhood"] = HOOD_ALIASES[hood.lower()]
        fixes["neighborhood spelling"] += 1


def flags_for(e: dict) -> list[str]:
    v, flags = e["venue"], []
    if not v.get("name") and not v.get("address"):
        flags.append("no_venue")
    if (v.get("neighborhood") or "").lower() not in HOODS:
        flags.append("no_neighborhood")  # no travel time without a known neighborhood
    if e["planning"] in ("book_ahead", "sells_out") and not (e.get("signup") or {}).get("url"):
        flags.append("no_signup_link")
    if e["kind"] == "ongoing" and not e.get("available_until"):
        flags.append("no_end_date")
    if e["confidence"] == "low":
        flags.append("low_confidence")
    return flags


# --- Duplicates and showtimes ------------------------------------------------------


def norm_title(title: str) -> str:
    t = SHOWTIME_WORDS.sub("", title).lower().replace("@", " at ")
    t = re.sub(r"\b(the|live|presents?)\b", " ", t)
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def same_thing(a: dict, b: dict) -> bool:
    if a["kind"] != b["kind"] or (a["start"] or "")[:10] != (b["start"] or "")[:10]:
        return False
    sim = SequenceMatcher(None, norm_title(a["title"]), norm_title(b["title"])).ratio()
    va, vb = (a["venue"].get("name") or "").lower(), (b["venue"].get("name") or "").lower()
    same_venue = bool(va and vb) and SequenceMatcher(None, va, vb).ratio() > 0.8
    if not a["start"]:  # ongoing items and places: only near-identical titles
        return sim >= 0.92
    return sim >= 0.85 or (sim >= 0.6 and same_venue)


def domain(url: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", url or "").split("/")[0]


def keeper_rank(e: dict) -> tuple:
    return (has_time(e["start"]), e.get("completeness", 0), CONFIDENCE_RANK[e["confidence"]])


def fill_from(keeper: dict, other: dict) -> None:
    for key in ("name", "address", "neighborhood", "lat", "lng"):
        if not keeper["venue"].get(key) and other["venue"].get(key):
            keeper["venue"][key] = other["venue"][key]
    for key in ("min", "max"):
        if keeper["price"].get(key) is None and other["price"].get(key) is not None:
            keeper["price"][key] = other["price"][key]
    if not (keeper.get("signup") or {}).get("url") and (other.get("signup") or {}).get("url"):
        keeper["signup"] = other["signup"]
    for key in ("end", "image_url", "available_until"):
        if not keeper.get(key) and other.get(key):
            keeper[key] = other[key]
    if keeper["price_level"] == "unknown":
        keeper["price_level"] = other["price_level"]


def merge_duplicates(events: list[dict], fixes: Counter, report: list[str]) -> list[dict]:
    groups: list[list[dict]] = []
    for e in events:
        for g in groups:
            if any(same_thing(e, x) for x in g):
                g.append(e)
                break
        else:
            groups.append([e])

    out = []
    for g in groups:
        if len(g) == 1:
            out.append(g[0])
            continue
        g.sort(key=keeper_rank, reverse=True)
        keeper, others = g[0], g[1:]
        times = sorted({x["start"] for x in g if has_time(x["start"])})
        same_source = len({domain(x["source"]["url"]) for x in g}) == 1
        identical = len({norm_title(x["title"]) for x in g}) == 1
        if same_source and identical and len(times) == len(g) > 1:
            keeper["showtimes"] = times
            keeper["start"] = times[0]
            keeper["title"] = SHOWTIME_WORDS.sub("", keeper["title"])
            fixes["showtimes combined"] += len(others)
            report.append(f"showtimes: {keeper['title'][:45]} ({len(times)} times)")
        else:
            fixes["duplicates merged"] += len(others)
            report.append(f"duplicate: {keeper['title'][:40]} <- " + "; ".join(x["title"][:30] for x in others))
        for x in others:
            fill_from(keeper, x)
            seen = keeper.setdefault("also_seen_at", [])
            for url in [x["source"]["url"]] + x.get("also_seen_at", []):
                if url not in seen and url != keeper["source"]["url"]:
                    seen.append(url)
        out.append(keeper)
    return out


# --- Main --------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description="Check events: fix what code can decide, flag the rest.")
    parser.add_argument("--dry-run", action="store_true", help="Print the report without changing files.")
    args = parser.parse_args()

    events = json.loads(FILES[0].read_text())["events"]
    before = len(events)
    fixes, report = Counter(), []
    for e in events:
        fix_event(e, fixes)
        e["completeness"], _ = completeness(e)
    events = merge_duplicates(events, fixes, report)
    flag_counts = Counter()
    for e in events:
        e["completeness"], _ = completeness(e)
        e["flags"] = flags_for(e)
        flag_counts.update(e["flags"])

    print(f"Checked {before} events -> {len(events)} after merging.")
    print("Fixed:" if fixes else "Fixed: nothing")
    for name, n in fixes.most_common():
        print(f"  {n:3}  {name}")
    for line in report:
        print(f"       {line}")
    print("Flagged (enrich.py re-checks these first):")
    for name in RECHECK_FLAGS:
        print(f"  {flag_counts[name]:3}  {name}")

    if args.dry_run:
        print("Dry run: no files changed.")
        return
    for path in FILES:
        doc = json.loads(path.read_text())
        doc["events"] = events
        path.write_text(json.dumps(doc, indent=2, ensure_ascii=False))
    print("Updated data/events.json and shared/events.json.")


if __name__ == "__main__":
    main()
