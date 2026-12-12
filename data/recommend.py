"""Step 4 of the data pipeline: rank events for one person, and learn from what they do.

How it works
  1. Filter: not over, not cancelled, within budget, within travel time, in the time window.
  2. Score: goals, topics, how they like to interact, who they go with, local boost,
     how complete and trustworthy the info is, plus LEARNED preferences.
  3. Learn: every swipe and rating moves a score for each tag on that event
     ("setting:beach", "audience:kids_likely", "crowd_size:massive"...).
     Rules on top: 3+ passes and no likes on a tag -> strong penalty;
     a bad rating whose review mentions kids / crowds / noise -> penalty on that tag.
  4. Explore: every 5th card is something outside their pattern, so they don't get stuck.
  5. Explain: each card gets a plain "why", and the feed lists what it learned.

Run:
    uv run data/recommend.py --demo                  # watch the feed adapt for two made-up users
    uv run data/recommend.py --serve                 # local API for the frontend on :8787

API:
    POST /recommend  {"profile": {...}, "history": {"swipes": [...], "feedback": [...]},
                      "when": "today" | "tonight" | "weekend" | "next_2_weeks" | "any", "limit": 20}
    -> {"events": [... each with "why", "score", "travel_minutes"], "learned": ["..."]}
    Shapes of profile / swipes / feedback: shared/CONTRACT.md.
"""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
EVENTS_FILE = ROOT / "shared" / "events.json"
MIAMI_TZ = ZoneInfo("America/New_York")

# Rough neighborhood centers, for travel time estimates (no map API needed for the demo).
HOODS = {
    "brickell": (25.760, -80.193), "downtown": (25.775, -80.193), "overtown": (25.786, -80.203),
    "wynwood": (25.801, -80.199), "edgewater": (25.800, -80.189), "midtown": (25.809, -80.193),
    "design district": (25.813, -80.193), "little haiti": (25.830, -80.195), "little river": (25.844, -80.195),
    "allapattah": (25.815, -80.224), "little havana": (25.766, -80.219), "coconut grove": (25.728, -80.243),
    "coral gables": (25.721, -80.268), "key biscayne": (25.693, -80.163), "miami beach": (25.790, -80.130),
    "south beach": (25.780, -80.131), "north beach": (25.858, -80.121), "bal harbour": (25.892, -80.127),
    "north miami": (25.890, -80.186), "aventura": (25.956, -80.139), "miami gardens": (25.942, -80.245),
    "hialeah": (25.857, -80.278), "doral": (25.819, -80.355), "kendall": (25.679, -80.317),
    "homestead": (25.468, -80.477), "pinecrest": (25.667, -80.308), "north miami beach": (25.933, -80.163),
    "south miami": (25.707, -80.293), "miami shores": (25.863, -80.192), "sunset harbour": (25.795, -80.143),
    "glenvar heights": (25.707, -80.326), "upper east side": (25.835, -80.184), "surfside": (25.878, -80.125),
    "sunny isles beach": (25.943, -80.123), "cutler bay": (25.578, -80.346), "palmetto bay": (25.621, -80.324),
    "miami lakes": (25.909, -80.309), "westchester": (25.748, -80.327), "virginia key": (25.736, -80.155),
    "sweetwater": (25.763, -80.373), "north bay village": (25.846, -80.154),
}
PRICE_ORDER = ["free", "$", "$$", "$$$", "$$$$"]
LEARN_FIELDS = ["format", "setting", "audience", "vibe", "topics", "special", "food_drink",
                "crowd_size", "interaction", "energy", "price_level", "organizer"]
SWIPE_WEIGHT = {"going": 2.0, "like": 1.0, "save": 0.5, "pass": -1.0}
RATING_WEIGHT = {5: 2.0, 4: 1.0, 3: 0.0, 2: -2.0, 1: -3.0}
# Review words -> the tag they blame (a simple stand-in; Claude can read reviews later).
REVIEW_BLAME = {
    ("kid", "child", "children", "stroller", "toddler"): "audience:kids_likely",
    ("crowded", "packed", "too many people", "line was"): "crowd_size:large",
    ("loud", "noisy", "couldn't hear"): "vibe:wild",
    ("expensive", "overpriced", "pricey"): "price_level:$$$",
    ("sand", "beach", "sunburn"): "setting:beach",
}

# --- Small helpers -----------------------------------------------------------------


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=MIAMI_TZ)


def travel_minutes(home: str | None, hood: str | None) -> int | None:
    a, b = HOODS.get((home or "").lower()), HOODS.get((hood or "").lower())
    if not a or not b:
        return None
    km = math.dist((a[0] * 111, a[1] * 100), (b[0] * 111, b[1] * 100))
    return round(km * 2.2 + 5)  # ~27 km/h city driving + parking


def tags_of(e: dict) -> list[str]:
    out = []
    for f in LEARN_FIELDS:
        values = e.get(f) if isinstance(e.get(f), list) else [e.get(f)]
        out += [f"{f}:{v}" for v in values if v and v != "unknown"]
    return out


def window(when: str, now: datetime) -> tuple[datetime, datetime]:
    day_end = now.replace(hour=23, minute=59, second=59)
    if when == "today":
        return now, day_end
    if when == "tonight":
        return max(now, now.replace(hour=17, minute=0)), day_end + timedelta(hours=4)
    if when == "weekend":
        if now.weekday() >= 4:  # already Friday-Sunday: this weekend
            friday = (now - timedelta(days=now.weekday() - 4)).replace(hour=17, minute=0, second=0)
        else:
            friday = (now + timedelta(days=4 - now.weekday())).replace(hour=17, minute=0, second=0)
        start = max(now, friday)
        sunday_end = (friday + timedelta(days=2)).replace(hour=23, minute=59)
        return start, sunday_end
    if when == "next_2_weeks":
        return now, now + timedelta(days=14)
    return now, now + timedelta(days=365)


def happens_in(e: dict, start: datetime, end: datetime) -> bool:
    if e["kind"] == "place":
        return True
    if e["kind"] == "ongoing":
        a = parse_dt(e["available_from"]) or start
        b = (parse_dt(e["available_until"]) or end) + timedelta(days=1)
        return a <= end and b >= start
    s = parse_dt(e["start"])
    if not s:
        return False
    if s.hour == 0 and s.minute == 0:  # date only: count the whole day
        return s.date() >= start.date() and s.date() <= end.date()
    return start - timedelta(hours=2) <= s <= end


# --- Learning ------------------------------------------------------------------------


def learn(history: dict, events_by_id: dict) -> tuple[dict, list[str]]:
    """Turn swipes and feedback into a score per tag, plus plain-language notes."""
    weight: dict[str, float] = defaultdict(float)
    pos: dict[str, int] = defaultdict(int)
    neg: dict[str, int] = defaultdict(int)
    blamed: dict[str, str] = {}

    for s in history.get("swipes", []):
        e = events_by_id.get(s["event_id"])
        if not e:
            continue
        w = SWIPE_WEIGHT.get(s["action"], 0)
        for t in tags_of(e):
            weight[t] += w * 0.3
            (pos if w > 0 else neg)[t] += 1 if w else 0

    for f in history.get("feedback", []):
        e = events_by_id.get(f["event_id"])
        if not e:
            continue
        w = RATING_WEIGHT.get(int(f.get("rating", 3)), 0)
        for t in tags_of(e):
            weight[t] += w * 0.5
        review = (f.get("review") or "").lower()
        if w < 0:
            for words, tag in REVIEW_BLAME.items():
                if any(word in review for word in words):
                    weight[tag] -= 6
                    blamed[tag] = review

    notes = []
    # Strong rule only for tags people actually react to (not "chill" or "all ages",
    # which most events share), and only the most-passed ones.
    rule_fields = ("setting", "format", "audience", "topics", "crowd_size")
    candidates = sorted((t for t in weight if t.split(":")[0] in rule_fields
                         and t not in ("setting:outdoor", "setting:indoor", "audience:all_ages")
                         and neg[t] >= 3 and pos[t] == 0), key=lambda t: -neg[t])
    for t in candidates[:3]:
        weight[t] -= 5
        notes.append(f"Fewer {label(t)}: you passed on {neg[t]} of them.")
    for tag, review in blamed.items():
        notes.append(f"Avoiding {label(tag)}, from your review: \"{review[:60]}\".")
    for t, w in sorted(weight.items(), key=lambda x: -x[1])[:2]:
        if w >= 1.5 and pos[t] >= 2:
            notes.append(f"More {label(t)}: you keep saying yes to them.")
    return dict(weight), notes


def label(tag: str) -> str:
    field, value = tag.split(":", 1)
    nice = value.replace("_", " ")
    return {
        "setting": f"{nice} events", "audience": "events where kids are likely" if value == "kids_likely"
        else f"{nice} events", "crowd_size": f"{nice}-crowd events", "format": f"{nice}s",
        "topics": f"{nice} events", "vibe": f"{nice} events", "price_level": f"{nice} events",
    }.get(field, f"{nice} events")


# --- Ranking ---------------------------------------------------------------------------


def score(e: dict, profile: dict, learned: dict, minutes: int | None) -> tuple[float, list[str]]:
    s, why = 0.0, []
    goals = set(profile.get("goals", [])) & set(e["goals"])
    if goals:
        s += 3 * len(goals)
        why.append("Fits your goal: " + ", ".join(g.replace("_", " ") for g in goals))
    topics = set(profile.get("topics", [])) & set(e["topics"])
    if topics:
        s += 2 * len(topics)
        why.append("You like " + ", ".join(topics))
    if profile.get("interaction") and profile["interaction"] == e["interaction"]:
        s += 1.5
        why.append({"watch": "Sit back and enjoy", "participate": "Hands-on",
                    "connect": "Easy to meet people"}[e["interaction"]])
    together = set(profile.get("good_for", [])) & set(e["good_for"])
    if together:
        s += 1
        why.append("Good " + ("on your own" if "solo" in together else "for a " + sorted(together)[0]
                              if "date" in together else "with " + sorted(together)[0].replace("_", " ")))
    if e["organizer"] == "local_independent":
        s += 0.5
        why.append("Local business")
    if e["price_level"] == "free":
        why.append("Free")
    if minutes is not None:
        why.append(f"About {minutes} min away")
    s += 1.0 * e.get("completeness", 0.5)
    s += {"high": 0.5, "medium": 0, "low": -0.5}[e["confidence"]]
    s += sum(learned.get(t, 0) for t in tags_of(e))
    return s, why


def recommend(events: list[dict], profile: dict, history: dict | None = None, when: str = "any",
              limit: int = 20, now: datetime | None = None) -> dict:
    now = now or datetime.now(MIAMI_TZ)
    history = history or {}
    by_id = {e["id"]: e for e in events}
    learned, notes = learn(history, by_id)
    seen = {s["event_id"] for s in history.get("swipes", [])}
    start, end = window(when, now)
    max_price = profile.get("max_price_level", "$$$$")

    ranked, explore = [], []
    for e in events:
        if e["id"] in seen or e["status"] in ("cancelled", "sold_out") or not happens_in(e, start, end):
            continue
        if e["price_level"] in PRICE_ORDER and PRICE_ORDER.index(e["price_level"]) > PRICE_ORDER.index(max_price):
            continue
        minutes = travel_minutes(profile.get("home_neighborhood"), e["venue"].get("neighborhood"))
        if minutes is not None and minutes > profile.get("max_travel_minutes", 999):
            continue
        s, why = score(e, profile, learned, minutes)
        card = {**e, "score": round(s, 2), "travel_minutes": minutes, "why": " · ".join(why[:3]) or None}
        # Explore pool: things they haven't shown an opinion on, outside their goals.
        if not set(profile.get("goals", [])) & set(e["goals"]) and sum(learned.get(t, 0) for t in tags_of(e)) >= 0:
            explore.append(card)
        ranked.append(card)

    ranked.sort(key=lambda c: -c["score"])
    explore.sort(key=lambda c: -c["completeness"])
    feed, used = [], set()
    for card in ranked:
        if len(feed) % 5 == 4:  # every 5th card: something different
            pick = next((x for x in explore if x["id"] not in used), None)
            if pick:
                feed.append({**pick, "why": "Something different: " + (pick["why"] or "worth a try")})
                used.add(pick["id"])
        if card["id"] not in used:
            feed.append(card)
            used.add(card["id"])
        if len(feed) >= limit:
            break
    return {"events": feed[:limit], "learned": notes}


def load_events() -> list[dict]:
    return json.loads(EVENTS_FILE.read_text())["events"]


# --- Demo --------------------------------------------------------------------------------


def show(title: str, result: dict, n: int = 6) -> None:
    print(f"\n{title}")
    for c in result["events"][:n]:
        tags = ",".join(c["setting"][:2] + c["audience"][:1])
        print(f"  {c['score']:6.1f}  {c['title'][:48]:48}  [{tags}]  {c['why'] or ''}"[:150])
    for note in result["learned"]:
        print(f"  * {note}")


def demo() -> None:
    events = load_events()
    by_id = {e["id"]: e for e in events}

    def has(e, field, value):
        return value in (e[field] if isinstance(e[field], list) else [e[field]])

    # 1. The beach-hater: keeps passing on beach / outdoor events.
    profile = {"goals": ["pure_fun", "get_cultured"], "topics": [], "home_neighborhood": "Brickell",
               "max_travel_minutes": 60, "max_price_level": "$$$$", "interaction": "watch", "good_for": ["friends"]}
    before = recommend(events, profile, when="any")
    show("BEACH-HATER, before any swipes:", before)
    beachy = [e for e in events if has(e, "setting", "beach") or has(e, "setting", "waterfront")
              or (has(e, "setting", "outdoor") and has(e, "setting", "park"))][:4]
    history = {"swipes": [{"event_id": e["id"], "action": "pass"} for e in beachy]}
    print(f"\n  ...passes on {len(beachy)} beach/park events: " + "; ".join(e["title"][:30] for e in beachy))
    show("BEACH-HATER, after:", recommend(events, profile, history, when="any"))

    # 2. Hated an event with kids.
    profile2 = {"goals": ["pure_fun", "date_night"], "topics": ["art"], "home_neighborhood": "Wynwood",
                "max_travel_minutes": 60, "max_price_level": "$$$$", "interaction": "participate",
                "good_for": ["date"]}
    show("DATE-NIGHT USER, before:", recommend(events, profile2, when="any"))
    kid_event = next((e for e in events if has(e, "audience", "kids_likely")), None)
    if kid_event:
        history2 = {"swipes": [{"event_id": kid_event["id"], "action": "going"}],
                    "feedback": [{"event_id": kid_event["id"], "rating": 1,
                                  "review": "Way too many kids running around, not a date night at all"}]}
        print(f"\n  ...went to \"{kid_event['title'][:45]}\", rated it 1/5: too many kids")
        show("DATE-NIGHT USER, after:", recommend(events, profile2, history2, when="any"))


# --- Local API ---------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        self._send(204, {})

    def do_GET(self):
        if self.path.startswith("/events"):
            self._send(200, {"events": load_events()})
        else:
            self._send(200, {"ok": True, "try": "POST /recommend or GET /events"})

    def do_POST(self):
        if not self.path.startswith("/recommend"):
            return self._send(404, {"error": "not found"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or "{}")
            result = recommend(load_events(), body.get("profile", {}), body.get("history"),
                               body.get("when", "any"), int(body.get("limit", 20)))
            self._send(200, result)
        except Exception as exc:
            self._send(400, {"error": f"{type(exc).__name__}: {exc}"})


def main() -> None:
    parser = argparse.ArgumentParser(description="Rank events for a person and learn from feedback.")
    parser.add_argument("--demo", action="store_true", help="Show the feed adapting for two made-up users.")
    parser.add_argument("--serve", action="store_true", help="Run the local API for the frontend.")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    if args.serve:
        print(f"Recommender API on http://localhost:{args.port}  (POST /recommend, GET /events)")
        HTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
    else:
        demo()


if __name__ == "__main__":
    main()
