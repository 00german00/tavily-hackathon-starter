"""Step 3d of the data pipeline: find an allowed image for every event that still has none.

Runs after images.py. First it re-checks the images we have: Claude's cards only load https
images, so http addresses are upgraded, and images that don't load are replaced.

Then, for each event without an image, it gathers candidates, best match first:
  1. event_page        the event's own page (Tavily search: title, venue, date) -> its share image
  2. performer         the performer's official pages (Spotify, Apple Music, RA, Bandsintown,
                       SoundCloud) -> their share image
  3. venue_site        the venue's own website -> its share image
  4. performer_commons a freely licensed photo of the performer on Wikimedia Commons
  5. venue_commons     a freely licensed photo of the venue on Wikimedia Commons
Claude looks at every candidate and rejects logos, text-only banners, other events' flyers and
the wrong person or place. The first approved candidate wins; otherwise the card shows the
illustration.

"Allowed": share images are what a page publishes for link previews (the same rule as
images.py). Commons files are free to reuse with credit, stored in `image_credit`.
Wikipedia's non-free files (team logos, film posters) aren't on Commons and are skipped.

Fields written: image_url, image_source, image_credit, image_expires.
Cost: about 1 Tavily credit per event, performer and venue searched, plus a few Claude calls.

Run:
    uv run data/more_images.py --dry-run --limit 10   # try 10 events; writes data/raw/image_review.json only
    uv run data/more_images.py --dry-run   # writes data/raw/image_review.json, changes nothing
    uv run data/more_images.py             # updates data/events.json and shared/events.json
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path

import anthropic
from dotenv import find_dotenv, load_dotenv
from tavily import TavilyClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "data"))
from images import EXPIRING, LIST_PAGE, preview_image, usable_image  # noqa: E402

FILES = [ROOT / "data" / "events.json", ROOT / "shared" / "events.json"]
REVIEW_FILE = ROOT / "data" / "raw" / "image_review.json"
MODEL = "claude-opus-5-5"
ORDER = ["event_page", "performer", "venue_site", "performer_commons", "venue_commons"]
HEADERS = {"User-Agent": "DaleEventBot/0.1 (event discovery prototype)"}
WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_SUMMARY = "https://en.wikipedia.org/api/rest_v1/page/summary/"
ARTIST_SITES = ["open.spotify.com", "music.apple.com", "ra.co", "bandsintown.com", "soundcloud.com"]
NOT_THE_VENUE_SITE = re.compile(r"eventbrite|ticketmaster|livenation|axs\.com|dice\.fm|ra\.co|feverup|yelp|"
                                r"tripadvisor|facebook|instagram|tiktok|x\.com|twitter|wikipedia|google|"
                                r"timeout|miaminewtimes|allevents|partiful|lu\.ma|meetup|opentable|resy", re.I)
PERFORMER_WORDS = re.compile(r"singer|rapper|band|musician|dj\b|disc jockey|record producer|group|duo|comedian|"
                             r"songwriter|orchestra|ensemble|dancer|ballet|team|club|franchise|artist", re.I)
VENUE_WORDS = re.compile(r"arena|stadium|theat|venue|park|museum|garden|center|centre|hall|club|nightclub|"
                         r"building|landmark|street|road|beach|island|mall|market|church|library|"
                         r"neighborhood|district|bandshell|amphitheat|resort|casino|estate|plaza", re.I)
VISION_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}

NAME_PROMPT = """For each Miami event, name who or what a photo could show.
- performer: the artist, band, DJ, comedian, dance company or sports team that is the main draw,
  spelled as on Wikipedia or Spotify (e.g. "Jodeci", "Miami Heat"). null for classes, meetups,
  markets, generic parties, or anyone not identifiable.
- performer_type: music, comedy, dance, sports, or other (null when there's no performer).
- venue: the place's name (e.g. "Kaseya Center", "ZeyZey"). null if none is given.
Reply with only JSON: {"<id>": {"performer": ..., "performer_type": ..., "venue": ...}, ...}"""

CHECK_PROMPT = """You check photos for event cards in a Miami events app. For each candidate image,
decide if it is a good card image for that event:
- OK: a photo or flyer of this event, of its performer, or of its venue (inside or outside).
- NOT OK: a logo or icon, mostly text (a banner, a list, a menu), a flyer for a different event,
  a different person or place, a map, a screenshot of a website, or anything inappropriate.
Reply with only JSON: {"<candidate id>": {"ok": true|false, "why": "<5 words>"}, ...}"""


# --- Small helpers ----------------------------------------------------------------


def wiki_json(url: str) -> dict:
    """Wikipedia asks bots to go slowly: one request at a time, and wait when told to."""
    for attempt in range(4):
        time.sleep(0.4)
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            return json.loads(urllib.request.urlopen(req, timeout=10).read())
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or attempt == 3:
                raise
            time.sleep(min(int(exc.headers.get("Retry-After") or 0) or 5 * 2 ** attempt, 60))
    raise RuntimeError("unreachable")


def share_image(url: str) -> str | None:
    """The page's share image, if it loads over https and won't expire."""
    img, _ = preview_image(url)
    return img if img and not any(h in img for h in EXPIRING) else None


def similar(a: str, b: str) -> float:
    a, b = a.lower(), b.lower()
    short, long_ = sorted((a, b), key=len)
    if short in long_ and len(short) / len(long_) >= 0.35:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


# --- Candidate finders --------------------------------------------------------------


def from_event_page(tavily: TavilyClient, e: dict) -> list[tuple[str, str]]:
    day = (e.get("start") or "")[:10]
    query = f'{e["title"]} {e["venue"].get("name") or ""} Miami {day}'.strip()
    out = []
    for r in tavily.search(query, max_results=5).get("results", []):
        url = r["url"]
        if LIST_PAGE.search(url) or url == e["source"]["url"] or similar(e["title"], r.get("title", "")) < 0.45:
            continue
        img = share_image(url)
        if img:
            out.append((img, url))
        if len(out) == 2:
            break
    return out


def from_artist_pages(tavily: TavilyClient, performer: str) -> list[tuple[str, str]]:
    out = []
    for r in tavily.search(performer, include_domains=ARTIST_SITES, max_results=5).get("results", []):
        title = re.split(r"\s[|–-]\s", r.get("title", ""))[0]
        if similar(performer, title) < 0.7:
            continue
        img = share_image(r["url"])
        if img:
            out.append((img, r["url"]))
        if len(out) == 2:
            break
    return out


def from_venue_site(tavily: TavilyClient, venue: str, address: str | None) -> list[tuple[str, str]]:
    for r in tavily.search(f"{venue} {address or 'Miami'} official website", max_results=5).get("results", []):
        if NOT_THE_VENUE_SITE.search(r["url"]):
            continue
        img = share_image(r["url"])
        if img:
            return [(img, r["url"])]
    return []


def from_commons(name: str, kind: str) -> list[tuple[str, str]]:
    query = name if kind == "performer" else f"{name} Miami"
    try:
        hits = wiki_json(f"{WIKI_API}?action=query&list=search&format=json&srlimit=3&srsearch="
                         + urllib.parse.quote(query))["query"]["search"]
    except Exception:
        return []
    words = PERFORMER_WORDS if kind == "performer" else VENUE_WORDS
    for hit in hits:
        if similar(name, hit["title"]) < 0.8:
            continue
        try:
            page = wiki_json(WIKI_SUMMARY + urllib.parse.quote(hit["title"].replace(" ", "_")))
        except Exception:
            continue
        about = page.get("description") or page.get("extract", "").split(". ")[0]
        if kind == "venue" and not re.search(r"miami|florida", f"{about} {page.get('extract', '')[:300]}", re.I):
            continue  # a place with the same name somewhere else
        if not words.search(about):  # e.g. "Kaseya" the company, not "Kaseya Center" the arena
            continue
        original = (page.get("originalimage") or {}).get("source", "")
        if "/wikipedia/commons/" not in original:  # non-free files (logos, posters) aren't on Commons
            return []
        thumb = (page.get("thumbnail") or {}).get("source") or original
        # Wikimedia only serves standard thumbnail sizes (330, 500, 960...): 500 is card-sized.
        img = usable_image(re.sub(r"/\d+px-", "/500px-", thumb)) or usable_image(thumb)
        if not img:
            return []
        filename = urllib.parse.unquote(original.rsplit("/", 1)[-1])
        return [(img, f"https://commons.wikimedia.org/wiki/File:{urllib.parse.quote(filename)}")]
    return []


# --- Claude ---------------------------------------------------------------------------


def ask_claude(client: anthropic.Anthropic, system: str, content: list | str, max_tokens: int = 8000) -> dict:
    for attempt in (1, 2):
        try:
            response = client.beta.messages.create(
                model=MODEL, max_tokens=max_tokens, system=system,
                messages=[{"role": "user", "content": content}],
                output_config={"effort": "low"},
                betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            )
        except anthropic.APIError as exc:
            print(f"  Claude error ({type(exc).__name__}), {'retrying' if attempt == 1 else 'skipping'}")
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


def name_subjects(client: anthropic.Anthropic, events: list[dict]) -> dict:
    lines = [f'{e["id"]}: {e["title"]} | venue: {e["venue"].get("name") or "-"} | formats: {", ".join(e["format"])}'
             for e in events]
    return ask_claude(client, NAME_PROMPT, "\n".join(lines))


def download(url: str) -> tuple[str, str] | None:
    """(base64 data, media type) for Claude to look at, or None."""
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=10) as resp:
            kind = resp.headers.get_content_type()
            data = resp.read(3_500_001)
    except Exception:
        return None
    if kind not in VISION_TYPES or len(data) > 3_500_000:
        return None
    return base64.b64encode(data).decode(), kind


def check_images(client: anthropic.Anthropic, todo: list[dict], cands: dict) -> dict:
    """Claude looks at every candidate. Returns {candidate id: {"ok": bool, "why": str}}."""
    items = [(e, c) for e in todo for c in cands[e["id"]]]
    with ThreadPoolExecutor(max_workers=12) as pool:
        files = list(pool.map(lambda ec: download(ec[1]["url"]), items))
    verdicts = {c["cid"]: {"ok": False, "why": "couldn't download for checking"}
                for (_, c), f in zip(items, files) if not f}
    batch, batches = [], []
    for (e, c), f in zip(items, files):
        if f:
            batch.append((e, c, f))
        if len(batch) == 12:
            batches.append(batch)
            batch = []
    if batch:
        batches.append(batch)

    def run(b):
        content = []
        for e, c, (data, kind) in b:
            content.append({"type": "text", "text": f'Candidate {c["cid"]} for event "{e["title"]}" at '
                                                    f'{e["venue"].get("name") or "?"} (found via {c["source"]}):'})
            content.append({"type": "image", "source": {"type": "base64", "media_type": kind, "data": data}})
        return ask_claude(client, CHECK_PROMPT, content, max_tokens=4000)

    with ThreadPoolExecutor(max_workers=4) as pool:
        for result in pool.map(run, batches):
            verdicts.update({k: v for k, v in result.items() if isinstance(v, dict)})
    return verdicts


# --- Main -------------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description="Find allowed images for events without one.")
    parser.add_argument("--dry-run", action="store_true", help="Write data/raw/image_review.json only.")
    parser.add_argument("--limit", type=int, default=0, help="Only the first N events without an image (try it out).")
    args = parser.parse_args()
    load_dotenv(find_dotenv())
    tavily, claude = TavilyClient(), anthropic.Anthropic()

    events = json.loads(FILES[0].read_text())["events"]

    # 1. The images we have: keep only those that load over https.
    have = [e for e in events if e.get("image_url")]
    with ThreadPoolExecutor(max_workers=12) as pool:
        checked = list(pool.map(lambda e: usable_image(e["image_url"]), have))
    upgraded = dropped = 0
    for e, url in zip(have, checked):
        if url:
            upgraded += url != e["image_url"]
            e["image_url"], e["image_source"] = url, e.get("image_source") or "event_page"
            e["image_expires"] = any(h in url for h in EXPIRING)
        else:
            dropped += 1
            e.update(image_url=None, image_source=None, image_credit=None, image_expires=False)
    print(f"Existing images: {len(have) - dropped} load over https ({upgraded} upgraded from http), "
          f"{dropped} don't load and will be replaced.")

    # 2. Who and where each remaining event is about.
    todo = [e for e in events if not e.get("image_url")]
    todo = todo[: args.limit] if args.limit else todo
    print(f"{len(todo)} events need an image. Claude names performers and venues...")
    subjects = name_subjects(claude, todo)
    performers = sorted({s["performer"] for s in subjects.values() if s.get("performer")})
    teams = {s["performer"] for s in subjects.values() if s.get("performer_type") == "sports"}
    venues = {s["venue"]: e["venue"].get("address") for e in todo
              if (s := subjects.get(e["id"], {})).get("venue")}

    # 3. Candidates. Searches run in parallel; Wikipedia one at a time.
    print(f"Searching: {len(todo)} event pages, {len(performers) - len(teams)} performers, {len(venues)} venue sites...")
    with ThreadPoolExecutor(max_workers=8) as pool:
        ev_found = dict(zip([e["id"] for e in todo], pool.map(lambda e: from_event_page(tavily, e), todo)))
        artists = [p for p in performers if p not in teams]  # music sites don't help for teams
        perf_found = dict(zip(artists, pool.map(lambda p: from_artist_pages(tavily, p), artists)))
        site_found = dict(zip(venues, pool.map(lambda v: from_venue_site(tavily, v, venues[v]), venues)))
    print("Looking up Wikimedia Commons, slowly...")
    perf_commons = {p: from_commons(p, "performer") for p in performers}
    venue_commons = {v: from_commons(v, "venue") for v in venues}
    credits = len(todo) + len(artists) + len(venues)

    cands: dict[str, list[dict]] = {}
    for e in todo:
        s = subjects.get(e["id"], {})
        p, v = s.get("performer"), s.get("venue")
        found = {"event_page": ev_found.get(e["id"], []), "performer": perf_found.get(p, []),
                 "venue_site": site_found.get(v, []), "performer_commons": perf_commons.get(p, []),
                 "venue_commons": venue_commons.get(v, [])}
        flat = [(src, url, page) for src in ORDER for url, page in found[src]]
        cands[e["id"]] = [{"cid": f'{e["id"]}#{i}', "source": src, "url": url, "from": page}
                          for i, (src, url, page) in enumerate(flat)]
    total = sum(len(c) for c in cands.values())
    print(f"{total} candidate images for {sum(1 for c in cands.values() if c)} events. Claude checks each one...")

    # 4. Claude checks; the first approved candidate in ORDER wins.
    verdicts = check_images(claude, todo, cands)
    picks, outcomes = {}, Counter()
    for e in todo:
        for c in cands[e["id"]]:
            c.update(verdicts.get(c["cid"], {"ok": False, "why": "not checked"}))
        pick = next((c for c in cands[e["id"]] if c["ok"]), None)
        picks[e["id"]] = pick
        outcomes[pick["source"] if pick else "none: illustration"] += 1

    REVIEW_FILE.parent.mkdir(parents=True, exist_ok=True)
    REVIEW_FILE.write_text(json.dumps([{"id": e["id"], "title": e["title"], "subjects": subjects.get(e["id"]),
                                        "pick": picks[e["id"]], "candidates": cands[e["id"]]} for e in todo],
                                      indent=2, ensure_ascii=False))
    print(f"About {credits} Tavily credits. Picks:")
    for k, n in outcomes.most_common():
        print(f"  {n:3}  {k}")
    print(f"Review: {REVIEW_FILE.relative_to(ROOT)}")
    if args.dry_run:
        print("Dry run: events not changed.")
        return

    for e in todo:
        if pick := picks[e["id"]]:
            commons = pick["source"].endswith("_commons")
            e.update(image_url=pick["url"], image_source=pick["source"], image_expires=False,
                     image_credit=pick["from"] if commons else None)
    for path in FILES:
        doc = json.loads(path.read_text())
        doc["events"] = events
        path.write_text(json.dumps(doc, indent=2, ensure_ascii=False))
    with_img = sum(1 for e in events if e.get("image_url"))
    print(f"Images for {with_img}/{len(events)} events. Updated data/events.json and shared/events.json.")
    print("Restart the Dale server so the new image hosts are allowed.")


if __name__ == "__main__":
    main()
