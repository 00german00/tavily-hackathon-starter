"""City Picks: an MCP App that gets to know you and recommends things to do in your city.

Runs inside any MCP host (Claude, ChatGPT, other assistants). The host model holds the
conversation; this server holds the profile, the ranking, the watch list and the feedback.

Flow
  1. Get to know you   get_profile -> start_onboarding (a form card, or questions read aloud) -> save_profile
  2. Picks             recommend_things_to_do / search_city + show_event_cards (swipeable cards)
  3. Swipes            record_swipe: the card buttons call it directly; "going" also watches the event
  4. Monitoring        check_for_updates: built for scheduled runs (changes, check-ins, new matches)
  5. Scheduling        get_routines: recurring jobs + exact prompts for the host's own scheduler
  6. How was it?       record_feedback

Run:
  uv run frontend/claude-app/server.py            # stdio (Claude Desktop / Claude Code)
  uv run frontend/claude-app/server.py --http     # http://127.0.0.1:8000/mcp (claude.ai / ChatGPT via a tunnel)
"""

import base64
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from mcp.server.apps import Apps, ResourceCsp, ResourcePermissions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, Icon, TextContent
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

CITY = "Miami"
# Phrases that should make the host reach for City Picks. They go into tool descriptions, which is what
# the model (and lazy tool search) matches against.
TRIGGERS = ("what should I do, things to do, plans for tonight or the weekend, I'm bored, date night, "
            "meet people, make friends, volunteer or give back, concerts, shows, food, events near me")
TZ = ZoneInfo("America/New_York")
UI_URI = "ui://city-picks/cards.html"
ONBOARDING_URI = "ui://city-picks/onboarding.html"
# The data side drops real events here; until then we use the shared mock file.
POOL_FILES = [ROOT / "shared" / "events.json", ROOT / "data" / "events.json", ROOT / "shared" / "sample_events.json"]
if os.getenv("CITY_PICKS_POOL"):  # point at another events file (tests, demos)
    POOL_FILES.insert(0, Path(os.environ["CITY_PICKS_POOL"]))
# One profile per user id. Without auth we serve a single local user (CITY_PICKS_USER).
STATE_FILE = Path(os.getenv("CITY_PICKS_STATE", Path(__file__).parent / "state" / "users.json"))
USER_ID = os.getenv("CITY_PICKS_USER", "me")
# Pre-generated illustrations for cards without an image (data/fallback_images.py).
FALLBACK_DIR = ROOT / "shared" / "fallback_images"

GOALS = ["grow_professionally", "learn_skill", "pure_fun", "get_cultured", "date_night", "local_gems", "give_back"]
BUDGETS = ["free", "under_25", "under_75", "any"]
BUDGET_MAX = {"free": 0, "under_25": 25, "under_75": 75, "any": float("inf")}
SOCIAL = ["solo_friendly", "bring_a_friend", "meet_people", "big_crowd"]
AVAILABILITY = ["weekday_mornings", "weeknights", "weekend_days", "weekend_nights"]
# Lowest likely price per price_level (shared/taxonomy.json), for the budget filter when price.min is missing.
LEVEL_FLOOR = {"free": 0, "$": 1, "$$": 20, "$$$": 60, "$$$$": 150}
# How each "How social do you feel?" answer maps onto the event tags.
SOCIAL_MATCH = {
    "solo_friendly": lambda e: "solo" in e.get("good_for", []),
    "bring_a_friend": lambda e: bool({"friends", "date"} & set(e.get("good_for", []))),
    "meet_people": lambda e: e.get("interaction") == "connect" or "meeting_new_people" in e.get("good_for", []),
    "big_crowd": lambda e: e.get("crowd_size") in ("large", "massive"),
}
WATCHED_FIELDS = ["start", "end", "status", "venue", "price"]

# Onboarding questions. Short enough to read aloud in voice mode; the card shows the same list as a form.
QUESTIONS = [
    {"field": "name", "label": "What should I call you?", "ask": "What should I call you?", "type": "text"},
    {"field": "goals", "label": "What do you want more of right now?", "ask": "What do you want more of right now? Pick any: grow professionally, learn a skill, "
     "pure fun, get cultured, date nights, local gems, or giving back.", "type": "multi", "options": GOALS},
    {"field": "interests", "label": "A few things you love", "ask": "Name a few things you love, like coffee, jazz, running or art.", "type": "list"},
    {"field": "home_neighborhood", "label": "Neighborhood you usually start from", "ask": "Which neighborhood do you usually start from?", "type": "text"},
    {"field": "max_travel_minutes", "label": "How far will you go?", "ask": "How far will you go: 10, 20, 30 or 45 minutes?", "type": "number",
     "options": [10, 20, 30, 45]},
    {"field": "budget", "label": "Usual budget", "ask": "What's your usual budget: free, under 25, under 75, or anything?", "type": "single",
     "options": BUDGETS},
    {"field": "social", "label": "How social do you feel?", "ask": "How social do you feel: solo friendly, bring a friend, meet new people, or big crowds?",
     "type": "single", "options": SOCIAL},
    {"field": "availability", "label": "When are you usually free?", "ask": "When are you usually free: weekday mornings, weeknights, weekend days, "
     "weekend nights?", "type": "multi", "options": AVAILABILITY},
    {"field": "language", "label": "Language", "ask": "English, Spanish, or both?", "type": "single", "options": ["en", "es", "both"]},
]
REQUIRED = ["goals", "home_neighborhood", "budget"]


# ---- Event shape (mirrors shared/CONTRACT.md; everything optional but title) ----
class Venue(BaseModel):
    name: str | None = None
    address: str | None = None
    neighborhood: str | None = None
    lat: float | None = None
    lng: float | None = None


class Price(BaseModel):
    min: float | None = None
    max: float | None = None
    is_free: bool = False


class Signup(BaseModel):
    type: str | None = None  # ticket | rsvp | walk_in
    url: str | None = None


class Source(BaseModel):
    name: str | None = None
    url: str | None = None
    last_checked: str | None = None


class Event(BaseModel):
    id: str | None = None
    kind: str = "event"  # event | ongoing | place
    title: str
    description: str | None = None
    goals: list[str] = []
    format: list[str] = []  # taxonomy `format` values; picks the fallback image when there's no image_url
    start: str | None = None
    end: str | None = None
    recurring: str | None = None
    venue: Venue = Venue()
    available_until: str | None = None  # for kind "ongoing"
    price: Price = Price()
    price_level: str | None = None  # free | $ | $$ | $$$ | $$$$ | unknown
    interaction: str | None = None  # watch | participate | connect
    good_for: list[str] = []  # solo, date, friends, group, family, meeting_new_people
    crowd_size: str | None = None
    setting: list[str] | str = []  # a list in shared/events.json; live results may send one value
    signup: Signup | None = None
    status: str = "scheduled"
    source: Source = Source()
    image_url: str | None = None
    image_expires: bool = False
    why: str | None = None


# ---- State: profile, swipes, watch list, feedback (a JSON file) -------------
def now() -> datetime:
    return datetime.now(TZ)


def load_state() -> dict:
    users = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    u = users.get(USER_ID, {})
    u.setdefault("profile", {})
    u.setdefault("swipes", [])
    u.setdefault("watching", {})  # event_id -> {event, snapshot, since}
    u.setdefault("feedback", [])
    u.setdefault("shown", [])  # event ids already recommended
    u.setdefault("live_events", {})  # events Claude found live, so swipes on them can be watched
    return u


def save_state(u: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    users = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    users[USER_ID] = u
    STATE_FILE.write_text(json.dumps(users, indent=2))


def missing_fields(profile: dict) -> list[str]:
    return [f for f in REQUIRED if not profile.get(f)]


# ---- Event helpers ----------------------------------------------------------
def load_pool() -> list[dict]:
    for f in POOL_FILES:
        if f.exists():
            data = json.loads(f.read_text())
            return data["events"] if isinstance(data, dict) else data
    return []


def find_event(event_id: str, u: dict) -> dict | None:
    for e in load_pool():
        if e.get("id") == event_id:
            return e
    return u["live_events"].get(event_id) or (u["watching"].get(event_id) or {}).get("event")


def date_only(value: str | None) -> bool:
    """A start at midnight means the date is known but the time isn't."""
    return bool(value) and "T00:00:00" in value


def window(when: str) -> tuple[datetime, datetime] | None:
    """Start and end of a time window, in Miami time. None means no limit."""
    t = now()
    day_end = t.replace(hour=23, minute=59, second=59)
    if when == "tonight":
        return t, day_end
    if when == "this_weekend":
        if t.weekday() >= 4:  # Friday to Sunday: the weekend we're in
            friday = t - timedelta(days=t.weekday() - 4)
        else:
            friday = t + timedelta(days=4 - t.weekday())
        sunday_end = (friday + timedelta(days=2)).replace(hour=23, minute=59, second=59)
        return max(t, friday.replace(hour=17, minute=0, second=0)), sunday_end
    return None  # upcoming / any


def ends_at(e: dict) -> datetime | None:
    """When an event or ongoing item is over. None: never (places)."""
    if e.get("kind") == "ongoing":
        until = e.get("available_until")
        return datetime.fromisoformat(until[:10]).replace(hour=23, minute=59, tzinfo=TZ) if until else None
    if e.get("end"):
        return datetime.fromisoformat(e["end"])
    if not e.get("start"):
        return None
    start = datetime.fromisoformat(e["start"])
    if date_only(e["start"]):
        return start.replace(hour=23, minute=59)  # time unknown: keep it all day
    return start + timedelta(hours=3)  # no end time: assume about 3 hours


def in_window(e: dict, when: str) -> bool:
    w = window(when)
    if w is None or e.get("kind") == "place":
        return True  # places and recurring spots are always available
    lo, hi = w
    if e.get("kind") == "ongoing":  # runs for weeks: overlaps the window?
        frm, end = e.get("available_from"), ends_at(e)
        starts = datetime.fromisoformat(frm[:10]).replace(tzinfo=TZ) if frm else lo
        return starts <= hi and (end is None or end >= lo)
    if not e.get("start"):
        return True
    start, end = datetime.fromisoformat(e["start"]), ends_at(e)
    return start <= hi and (end or start) >= lo  # happening at some point in the window


def is_over(e: dict) -> bool:
    end = ends_at(e)
    return end is not None and end < now()


def is_free(e: dict) -> bool:
    return e.get("price_level") == "free" or bool((e.get("price") or {}).get("is_free"))


def lowest_price(e: dict) -> float:
    """Lowest likely price: price.min, else the floor of price_level, else 0 (unknown passes)."""
    if is_free(e):
        return 0
    pr = e.get("price") or {}
    if pr.get("min") is not None:
        return pr["min"]
    return LEVEL_FLOOR.get(e.get("price_level"), 0)


def why_for(e: dict, p: dict) -> str:
    hits = [g.replace("_", " ") for g in e.get("goals", []) if g in p.get("goals", [])]
    parts = [f"Fits your {' + '.join(hits)} goal" if hits else "Something new to try"]
    hood = p.get("home_neighborhood", "")
    if hood and ((e.get("venue") or {}).get("neighborhood") or "").lower() == hood.lower():
        parts.append(f"right in {hood}")
    if is_free(e):
        parts.append("and it's free")
    return ", ".join(parts) + "."


def rank(pool: list[dict], p: dict, u: dict, when: str) -> list[dict]:
    """Score events for a profile. Swipes and ratings shift the weights per goal."""
    passed = {s["event_id"] for s in u["swipes"] if s["action"] == "pass"}
    going = {s["event_id"] for s in u["swipes"] if s["action"] == "going"}
    learned: dict[str, float] = {}  # goal -> bonus learned from likes, passes and ratings
    for s in u["swipes"]:
        e = find_event(s["event_id"], u) or {}
        for g in e.get("goals", []):
            learned[g] = learned.get(g, 0) + {"like": 0.5, "going": 1, "pass": -0.5}[s["action"]]
    for f in u["feedback"]:
        e = find_event(f["event_id"], u) or {}
        for g in e.get("goals", []):
            learned[g] = learned.get(g, 0) + (f["rating"] - 3) * 0.5

    cap = BUDGET_MAX.get(p.get("budget", "any"), float("inf"))
    interests = [i.lower() for i in p.get("interests", [])]
    scored = []
    for e in pool:
        if e.get("id") in passed | going or e.get("status") in ("cancelled", "sold_out") or not in_window(e, when) or is_over(e):
            continue
        if lowest_price(e) > cap or (cap == 0 and not is_free(e)):  # "free" means known to be free
            continue
        text = f"{e.get('title', '')} {e.get('description', '')}".lower()
        score = 3 * len(set(e.get("goals", [])) & set(p.get("goals", [])))
        score += sum(learned.get(g, 0) for g in e.get("goals", []))
        score += sum(1 for i in interests if i in text)
        hood = p.get("home_neighborhood", "").lower()
        score += 1 if hood and ((e.get("venue") or {}).get("neighborhood") or "").lower() == hood else 0
        score += 0.5 if p.get("social") in SOCIAL_MATCH and SOCIAL_MATCH[p["social"]](e) else 0
        scored.append((score, e))
    return [dict(e, why=e.get("why") or why_for(e, p)) for _, e in sorted(scored, key=lambda x: -x[0])]


def snapshot(e: dict) -> dict:
    return {k: e.get(k) for k in WATCHED_FIELDS}


def describe_change(field: str, old, new) -> str:
    if field == "status":
        return f"status is now {str(new).replace('_', ' ')}"
    if field in ("start", "end"):
        return f"{field} time moved from {old} to {new}"
    if field == "venue":
        return f"venue changed to {(new or {}).get('name') or 'a new place'}"
    return f"{field} changed"


def ui_result(view: str, text: str, **data) -> CallToolResult:
    """Text for the model (and for hosts without UI) + structured data the card UI renders."""
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content={"view": view, **data},
    )


_fallbacks: dict | None = None


def fallback_image(e: dict) -> str | None:
    """Data URI of the pre-generated image for this event: format first, then setting, then goal."""
    global _fallbacks
    if _fallbacks is None:
        f = FALLBACK_DIR / "manifest.json"
        _fallbacks = json.loads(f.read_text()) if f.exists() else {"priority": [], "images": {}}
        _fallbacks["uris"] = {}
    m = _fallbacks
    name = None
    for field in m["priority"]:
        vals = e.get(field) or []
        for v in [vals] if isinstance(vals, str) else vals:
            if f"{field}:{v}" in m["images"]:
                name = m["images"][f"{field}:{v}"]
                break
        if name:
            break
    name = name or m["images"].get("default:default")
    if not name:
        return None
    if name not in m["uris"]:
        svg = (FALLBACK_DIR / name).read_bytes()
        m["uris"][name] = "data:image/svg+xml;base64," + base64.b64encode(svg).decode()
    return m["uris"][name]


_inlined: dict[str, str | None] = {}  # image URL -> data URI (None: couldn't fetch)
_allowed_hosts: set[str] | None = None


def inline_image(url: str | None) -> str | None:
    """Claude only loads images from domains the card declared at startup. A photo from anywhere else
    (live search, Instagram, new data) is fetched here and sent inside the card as a data URI."""
    global _allowed_hosts
    if not url or url.startswith("data:"):
        return url
    if _allowed_hosts is None:
        _allowed_hosts = set(image_domains())
    parts = urlsplit(url)
    if parts.scheme == "https" and f"https://{parts.netloc}" in _allowed_hosts:
        return url
    if url not in _inlined:
        import httpx

        try:
            r = httpx.get(url, timeout=5, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"})
            kind = r.headers.get("content-type", "").split(";")[0]
            ok = r.status_code == 200 and kind.startswith("image/") and len(r.content) <= 1_500_000
            _inlined[url] = f"data:{kind};base64,{base64.b64encode(r.content).decode()}" if ok else None
        except httpx.HTTPError:
            _inlined[url] = None
    return _inlined[url]


def cards_result(events: list[dict], heading: str, subheading: str) -> CallToolResult:
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(8) as pool:
        photos = list(pool.map(lambda e: inline_image(e.get("image_url")), events))
    # Inlined photos go in _meta, which only the card reads, so the image bytes stay out of the model's context.
    inlined = {str(i): p for i, (e, p) in enumerate(zip(events, photos))  # keyed by card position
               if p and p.startswith("data:") and not (e.get("image_url") or "").startswith("data:")}
    events = [dict(e, image_url=e.get("image_url") if p else None, fallback_image=fallback_image(e))
              for e, p in zip(events, photos)]
    lines = [f"- [{e.get('id')}] {e['title']} ({(e.get('venue') or {}).get('neighborhood') or CITY})" for e in events]
    text = f"{heading}: showing {len(events)} cards to the user.\n" + "\n".join(lines)
    result = ui_result("cards", text, heading=heading, subheading=subheading, events=events)
    if inlined:
        result.meta = {**(result.meta or {}), "dale/images": inlined}
    return result


# ---- Server -----------------------------------------------------------------
FONT_DOMAINS = ["https://fonts.googleapis.com", "https://fonts.gstatic.com"]
# The detail view embeds a Google Map in an iframe; maps.google.com redirects to www.google.com.
MAP_FRAME_DOMAINS = ["https://maps.google.com", "https://www.google.com"]


def image_domains() -> list[str]:
    """Hosts of the event photos. Claude only loads images from domains the card declares,
    so every photo host in the pool has to be listed. Read at startup: restart after new data."""
    origins = set()
    for e in load_pool():
        parts = urlsplit(e.get("image_url") or "")
        if parts.scheme == "https" and parts.netloc:
            origins.add(f"https://{parts.netloc}")
    return sorted(origins)


apps = Apps()
# Card design: the "Miami Vice" brand by default; CITY_PICKS_CARDS=cards.html for the plain one.
apps.add_html_resource(
    UI_URI,
    (Path(__file__).parent / os.getenv("CITY_PICKS_CARDS", "cards-vice.html")).read_text(),
    title="Date Your City",
    prefers_border=False,
    csp=ResourceCsp(resource_domains=FONT_DOMAINS + image_domains(), frame_domains=MAP_FRAME_DOMAINS),
)
apps.add_html_resource(
    ONBOARDING_URI,
    (Path(__file__).parent / "onboarding.html").read_text(),
    title="Get to know you",
    prefers_border=False,
    csp=ResourceCsp(resource_domains=["https://fonts.googleapis.com", "https://fonts.gstatic.com"]),
    permissions=ResourcePermissions(geolocation={}),  # "Use my location"; hosts may decline
)

# Plain tools and prompts are collected here and registered on the server at the bottom, after every
# @apps.tool has run: MCPServer copies extension tools only when it is constructed.
_tools: list = []
_prompts: list = []


def tool(**kw):
    return lambda fn: _tools.append((fn, kw)) or fn


def prompt(**kw):
    return lambda fn: _prompts.append((fn, kw)) or fn


# 1. Get to know you ----------------------------------------------------------
@tool(description=f"City Picks ({CITY}): get this person's saved profile, whether onboarding is done, and their "
          f"activity. Call this first whenever they ask about going out or free time: {TRIGGERS}.")
def get_profile() -> dict:
    u = load_state()
    p = u["profile"]
    return {
        "onboarding_complete": not missing_fields(p),
        "missing": missing_fields(p),
        "profile": p,
        "going_to": [w["event"]["title"] for w in u["watching"].values()],
        "pending_checkins": len(pending_checkins(u)),
        "ratings_given": len(u["feedback"]),
    }


@apps.tool(
    resource_uri=ONBOARDING_URI,
    name="start_onboarding",
    description="Start getting to know the person. Shows an onboarding form card and returns the questions. "
    "In voice mode, ask them aloud one at a time instead and call save_profile with the answers.",
)
def start_onboarding() -> CallToolResult:
    p = load_state()["profile"]
    todo = [q for q in QUESTIONS if not p.get(q["field"])] or QUESTIONS
    text = ("Onboarding form shown. If the person is talking rather than tapping, ask these one at a time:\n"
            + "\n".join(f"- {q['field']}: {q['ask']}" for q in todo))
    return ui_result("onboarding", text, questions=QUESTIONS, profile=p)


@tool(description=f"Save or update profile fields (only pass what you learned). goals: any of {GOALS}. "
          f"budget: {BUDGETS}. social: {SOCIAL}. availability: any of {AVAILABILITY}. language: en | es | both.")
def save_profile(
    name: str | None = None,
    goals: list[str] | None = None,
    interests: list[str] | None = None,
    home_neighborhood: str | None = None,
    max_travel_minutes: int | None = None,
    budget: str | None = None,
    social: str | None = None,
    availability: list[str] | None = None,
    language: str | None = None,
) -> dict:
    updates = {k: v for k, v in locals().items() if v not in (None, [], "")}
    u = load_state()
    if "goals" in updates:
        updates["goals"] = [g for g in updates["goals"] if g in GOALS]
    u["profile"].update(updates, updated_at=now().isoformat())
    save_state(u)
    miss = missing_fields(u["profile"])
    return {
        "saved": list(updates),
        "onboarding_complete": not miss,
        "missing": miss,
        "next": "Ask about: " + ", ".join(miss) if miss else
        "Profile ready. Show picks with recommend_things_to_do, then offer routines from get_routines.",
    }


# 2. Picks ---------------------------------------------------------------------
@apps.tool(
    resource_uri=UI_URI,
    name="recommend_things_to_do",
    description=f"Recommend things to do in {CITY} for this person, ranked with their profile and past swipes and "
    f"ratings, shown as swipeable cards. Use for any ask like: {TRIGGERS}. "
    "when: tonight | this_weekend | upcoming | any. "
    "goals/budget override the profile for this request only.",
)
def recommend_things_to_do(
    when: str = "upcoming",
    goals: list[str] | None = None,
    budget: str | None = None,
    limit: int = 6,
) -> CallToolResult:
    u = load_state()
    p = dict(u["profile"], **{k: v for k, v in {"goals": goals, "budget": budget}.items() if v})
    if not p.get("goals"):
        return ui_result("onboarding", "No profile yet. Get to know the person first (onboarding form shown).",
                         questions=QUESTIONS, profile=u["profile"])
    picks = rank(load_pool(), p, u, when)[:limit]
    u["shown"] = list(dict.fromkeys(u["shown"] + [e["id"] for e in picks if e.get("id")]))
    save_state(u)
    sub = " · ".join(filter(None, [p.get("home_neighborhood"), ", ".join(g.replace("_", " ") for g in p["goals"]),
                                   when.replace("_", " ")]))
    return cards_result(picks, f"Picks for {p['name']}" if p.get("name") else "Picks for you", sub)


@apps.tool(
    resource_uri=UI_URI,
    name="show_event_cards",
    description=(
        "Show events or places as interactive cards in the chat. Use after researching live options "
        "(e.g. with search_city). Fill as many fields as the sources support, always include source.url and a "
        "stable id, and write `why` as one short sentence on why it fits this person. Never invent dates or prices."
    ),
)
def show_event_cards(events: list[Event], heading: str = "Picks for you", subheading: str = "") -> CallToolResult:
    u = load_state()
    out = []
    for e in events:
        d = e.model_dump()
        d["id"] = d["id"] or "live_" + "".join(c if c.isalnum() else "-" for c in d["title"].lower())[:60]
        u["live_events"][d["id"]] = d
        out.append(d)
    save_state(u)
    return cards_result(out, heading, subheading or f"{len(out)} live finds")


@tool(description=f"Search the web for current events, places and businesses in {CITY} (Tavily). Use when "
          "the person wants something specific or recent that recommend_things_to_do doesn't cover, then show "
          "the results with show_event_cards.")
def search_city(query: str, max_results: int = 6) -> list[dict]:
    key = os.getenv("TAVILY_API_KEY")
    if not key:
        return [{"error": "TAVILY_API_KEY is not set in .env"}]
    from tavily import TavilyClient

    res = TavilyClient(api_key=key).search(f"{query} {CITY}", max_results=max_results, include_images=True)
    return [{"title": r["title"], "url": r["url"], "content": r["content"][:600]} for r in res["results"]] + [
        {"images": res.get("images", [])[:max_results]}
    ]


# 3. Swipes ----------------------------------------------------------------------
@tool(description="Record what the person thinks of a suggestion: like (interested), pass (not for me), or going. "
          "'going' also adds the event to their watch list so check_for_updates tracks changes. "
          "The card buttons call this directly.")
def record_swipe(event_id: str, action: str) -> dict:
    if action not in ("like", "pass", "going"):
        return {"error": "action must be like, pass or going"}
    u = load_state()
    u["swipes"].append({"event_id": event_id, "action": action, "at": now().isoformat()})
    e = find_event(event_id, u)
    if action == "going" and e:
        u["watching"][event_id] = {"event": e, "snapshot": snapshot(e), "since": now().isoformat()}
    if action == "pass":
        u["watching"].pop(event_id, None)
    save_state(u)
    out = {"ok": True, "event_id": event_id, "action": action}
    if action == "going" and e:
        out["next"] = (f"Watching '{e['title']}' for changes. If they asked you to book it, do the booking for them "
                       f"in a browser if you can ({(e.get('signup') or {}).get('url') or 'find the booking page'}), "
                       "confirming before paying. Offer to add it to their calendar and to set a reminder if this "
                       "assistant can.")
    return out


@tool(description="Stop watching an event (e.g. plans changed).")
def unwatch_event(event_id: str) -> dict:
    u = load_state()
    gone = u["watching"].pop(event_id, None)
    save_state(u)
    return {"ok": bool(gone), "event_id": event_id}


# 4. Monitoring --------------------------------------------------------------------
def pending_checkins(u: dict) -> list[dict]:
    rated = {f["event_id"] for f in u["feedback"]}
    return [w["event"] for eid, w in u["watching"].items() if eid not in rated and is_over(w["event"])]


@apps.tool(
    resource_uri=UI_URI,
    name="check_for_updates",
    description="Built for scheduled runs. Checks the events this person is going to for changes (time, venue, "
    "price, sold out, cancelled), lists past events waiting for a 'How was it?', and finds new picks since the last "
    "check. Returns `notify: false` when there is nothing worth interrupting them for.",
)
def check_for_updates(include_new_picks: bool = True, max_new: int = 3) -> CallToolResult:
    u = load_state()
    pool = {e.get("id"): e for e in load_pool()}
    changes, needs_live_check = [], []
    for eid, w in u["watching"].items():
        if is_over(w["event"]):
            continue
        cur = pool.get(eid)
        if cur is None:
            needs_live_check.append({"event_id": eid, "title": w["event"]["title"],
                                     "url": (w["event"].get("source") or {}).get("url")})
            continue
        diffs = [describe_change(f, w["snapshot"].get(f), cur.get(f))
                 for f in WATCHED_FIELDS if cur.get(f) != w["snapshot"].get(f)]
        if diffs:
            alt = next((e for e in rank(list(pool.values()), u["profile"], u, "upcoming")
                        if set(e.get("goals", [])) & set(cur.get("goals", [])) and e.get("id") != eid), None)
            changes.append({"event_id": eid, "title": cur["title"], "changes": diffs,
                            "alternative": alt and {"id": alt.get("id"), "title": alt["title"]}})
            w["event"], w["snapshot"] = cur, snapshot(cur)
        last = (cur.get("source") or {}).get("last_checked")
        if last and now() - datetime.fromisoformat(last) > timedelta(hours=24):
            needs_live_check.append({"event_id": eid, "title": cur["title"], "url": cur["source"].get("url")})

    checkins = pending_checkins(u)
    new = []
    if include_new_picks and u["profile"].get("goals"):
        new = [e for e in rank(list(pool.values()), u["profile"], u, "upcoming") if e.get("id") not in u["shown"]][:max_new]
        u["shown"] += [e["id"] for e in new if e.get("id")]
    u["last_check"] = now().isoformat()
    save_state(u)

    notify = bool(changes or checkins or new)
    lines = [f"CHANGED: {c['title']}: {'; '.join(c['changes'])}"
             + (f" (alternative: {c['alternative']['title']})" if c["alternative"] else "") for c in changes]
    lines += [f"HOW WAS IT? {e['title']}: ask for a rating, then call record_feedback." for e in checkins]
    lines += [f"NEW PICK: [{e.get('id')}] {e['title']}" for e in new]
    lines += [f"RE-CHECK LIVE: {x['title']} {x['url'] or ''} (use search_city to confirm it's still on)"
              for x in needs_live_check]
    text = f"notify: {str(notify).lower()}\n" + ("\n".join(lines) or "Nothing new. Don't message the person.")
    return ui_result("update", text, notify=notify, changes=changes, checkins=checkins,
                     needs_live_check=needs_live_check, events=new, heading="Your city update")


# 5. Scheduling (the host's scheduler runs these) -------------------------------------
@tool(description="Recurring jobs that keep City Picks working for this person between conversations. Each has a "
          "schedule (cron, America/New_York) and the exact prompt to run. If this assistant can schedule tasks, "
          "routines or reminders, offer to set them up; otherwise share them so the person can.")
def get_routines() -> dict:
    p = load_state()["profile"]
    avail = set(p.get("availability") or ["weekend_days", "weekend_nights"])
    routines = [{
        "id": "watch_my_plans",
        "name": "Watch my plans",
        "schedule": "Every day at 9:00 AM",
        "cron": "0 9 * * *",
        "prompt": "Use City Picks: call check_for_updates. If notify is false, do nothing. Otherwise tell me what "
                  "changed with plans I'm going to, suggest the alternative, and ask how any past event was.",
    }]
    if avail & {"weekend_days", "weekend_nights"}:
        routines.append({
            "id": "weekend_picks",
            "name": "Weekend picks",
            "schedule": "Thursdays at 6:00 PM",
            "cron": "0 18 * * 4",
            "prompt": "Use City Picks: call recommend_things_to_do with when=this_weekend and show me the cards.",
        })
    if avail & {"weeknights", "weekday_mornings"}:
        routines.append({
            "id": "tonight_picks",
            "name": "Something for tonight",
            "schedule": "Weekdays at 4:30 PM",
            "cron": "30 16 * * 1-5",
            "prompt": "Use City Picks: call recommend_things_to_do with when=tonight and limit=3. Only message me if "
                      "something scores well; if the pool is thin, try search_city for tonight.",
        })
    return {"timezone": "America/New_York", "routines": routines,
            "note": "Times are suggestions; adjust to the person's schedule."}


# 6. How was it? ---------------------------------------------------------------------
@tool(description="Save how an event went: rating 1-5, a short review, whether they'd go again, and whether the "
          "review may be shared with the business. Ratings improve future picks.")
def record_feedback(event_id: str, rating: int, review: str = "", would_go_again: bool | None = None,
                    share_with_business: bool = False) -> dict:
    u = load_state()
    u["feedback"].append({"event_id": event_id, "rating": max(1, min(5, rating)), "review": review,
                          "would_go_again": would_go_again, "share_with_business": share_with_business,
                          "at": now().isoformat()})
    u["watching"].pop(event_id, None)
    save_state(u)
    return {"ok": True, "next": "Thank them. Their rating now shapes future picks."}


# ---- Prompts: slash commands and starting points a host can run or schedule ----------
@prompt(description="First-time setup: get to know me so City Picks can recommend things.")
def get_to_know_me() -> str:
    return "Use City Picks to get to know me: call start_onboarding and walk me through it, then show my first picks."


@prompt(description="What should I do this weekend?")
def weekend_picks() -> str:
    return "Use City Picks: call recommend_things_to_do with when=this_weekend and show me the cards."


@prompt(description="Check on the events I'm going to and anything new for me.")
def check_my_plans() -> str:
    return "Use City Picks: call check_for_updates and tell me what matters."


@prompt(description="Rate the events I went to.")
def how_was_it() -> str:
    return "Use City Picks: call check_for_updates, then ask me how each past event went and save it with record_feedback."


BRAND = Path(__file__).parent / "brand"
_ICON_PNG = (BRAND / "dale-icon-128.png").read_bytes()

mcp = MCPServer(
    "city-picks",
    title="Dale",
    # Shown next to the connector in clients that read serverInfo.icons. A data: URI works behind any tunnel.
    icons=[Icon(src="data:image/png;base64," + base64.b64encode(_ICON_PNG).decode(), mime_type="image/png", sizes=["128x128"])],
    instructions=(
        f"City Picks helps people date their city ({CITY}): it learns who they are, then suggests things to do.\n"
        f"Use it whenever someone talks about free time or going out ({TRIGGERS}), even if they don't name it.\n"
        "1. At the start of a conversation about plans or things to do, call get_profile.\n"
        "2. If onboarding_complete is false, get to know them first: call start_onboarding. It shows a form card. "
        "In voice mode, or if they prefer talking, ask its questions one at a time, conversationally, and call "
        "save_profile as answers come in (partial saves are fine).\n"
        "3. Then call recommend_things_to_do. If the pool is thin or they want something specific, use search_city "
        "and show the results with show_event_cards. Always show options as cards, not long text lists.\n"
        "4. When they say they're going, interested, or not interested, call record_swipe. Card buttons already do this.\n"
        "   When they ask you to book (the card's Book it / Get tickets / RSVP button sends that message), do the booking "
        "for them instead of handing them the link: if you can use a browser (e.g. Claude in Chrome or computer use), "
        "open the booking page, fill it in from their profile, and stop to confirm with them before paying or "
        "entering payment details. Only if you can't act in a browser, give them the link and the exact steps.\n"
        "5. After onboarding, offer to keep watching for them: call get_routines and, if this assistant can schedule "
        "tasks or reminders, set those routines up with the given prompts. Scheduled runs should call check_for_updates.\n"
        "6. After an event, ask how it was and call record_feedback."
    ),
    extensions=[apps],
)
for _fn, _kw in _tools:
    mcp.add_tool(_fn, **_kw)
for _fn, _kw in _prompts:
    mcp.prompt(**_kw)(_fn)


# Clients that don't read serverInfo.icons fall back to the server domain's favicon.
@mcp.custom_route("/favicon.ico", methods=["GET"])
async def favicon(_request):
    from starlette.responses import Response
    return Response(_ICON_PNG, media_type="image/png")


if __name__ == "__main__":
    if "--http" in sys.argv:
        # Add your tunnel hostname (e.g. abc.trycloudflare.com) to MCP_ALLOWED_HOSTS.
        # MCP_ALLOWED_HOSTS=* accepts any Host header: for tunnels whose hostname rotates (dev only).
        extra = [h for h in os.getenv("MCP_ALLOWED_HOSTS", "").split(",") if h]
        if os.getenv("RAILWAY_PUBLIC_DOMAIN"):  # set by Railway once the service has a domain
            extra.append(os.environ["RAILWAY_PUBLIC_DOMAIN"])
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection="*" not in extra,
            allowed_hosts=["127.0.0.1:*", "localhost:*", *extra],
        )
        mcp.run("streamable-http", host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", 8000)), transport_security=security)
    else:
        mcp.run()
