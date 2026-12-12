"""Step 3b of the data pipeline: add an image to each event.

Uses the preview image a page sets for link sharing (<meta property="og:image">),
fetched directly from the event's own page. No Tavily credits.

Rules:
- Only from the event's OWN page: its signup page, a page enrichment found for it, or its
  source page. If 2+ events share a page (a list page like an
  Eventbrite category or "this weekend in Miami"), its preview image is the page's, not the
  event's, so those events get no image: the frontend shows a placeholder by `format`.
- Instagram / Facebook image links are signed and stop working after about a day:
  those get `image_expires: true`.

Reads and updates  data/events.json  and  shared/events.json  (image_url, image_expires).

Run:
    uv run data/images.py
"""

from __future__ import annotations

import html
import json
import re
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parent.parent
FILES = [ROOT / "data" / "events.json", ROOT / "shared" / "events.json"]
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; DaleEventBot/0.1)"}

# Pages that list many events even when only one of them made it into our data.
LIST_PAGE = re.compile(
    r"eventbrite\.com/d/|ticketmaster\.com/discover|/events/month/|/explore/|ra\.co/events/[a-z]{2}/"
    r"|/events/?$|/calendar|things-to-do|this-week|/category/|/tag/", re.I)
GENERIC_IMAGE = re.compile(r"logo|favicon|placeholder|default[-_]?(og|share|image)|sprite|\.svg($|\?)", re.I)
EXPIRING = ("cdninstagram.com", "fbcdn.net")

META = [
    re.compile(r'<meta[^>]+(?:property|name)=["\'](?:og:image(?::secure_url)?|twitter:image)["\'][^>]*'
               r'content=["\']([^"\']+)', re.I),
    re.compile(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\']'
               r'(?:og:image(?::secure_url)?|twitter:image)', re.I),
]


def usable_image(url: str | None) -> str | None:
    """The https address of an image that actually loads, or None.
    Claude's cards only load https images (http is blocked), so http addresses are upgraded
    and kept only if the https version works. Expired or refused links fail here too."""
    if not url:
        return None
    if url.startswith("//"):
        url = "https:" + url
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    if not url.startswith("https://"):
        return None
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=8) as resp:
            ok = resp.status == 200 and resp.headers.get_content_type().startswith("image/")
            resp.read(2048)
    except Exception:
        return None
    return url if ok else None


def preview_image(url: str) -> tuple[str | None, str]:
    """Return (image URL or None, outcome)."""
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        page = urllib.request.urlopen(req, timeout=8).read(500_000).decode("utf-8", "ignore")
    except Exception as exc:
        return None, f"fetch failed ({type(exc).__name__})"
    for pattern in META:
        m = pattern.search(page)
        if m:
            img = urljoin(url, html.unescape(m.group(1).strip()))
            if GENERIC_IMAGE.search(img):
                return None, "only a logo / default image"
            img = usable_image(img)
            return (img, "found") if img else (None, "image doesn't load over https")
    return None, "no preview image on page"


def main() -> None:
    data = json.loads(FILES[0].read_text())
    events = data["events"]

    # Candidate pages per event, best first: its signup page (often the event's own ticket
    # page), pages enrichment found for it, then its source page. A page used by 2+ events
    # is a list page and is skipped.
    def candidates(e: dict) -> list[str]:
        urls = [(e.get("signup") or {}).get("url")] + e.get("enriched_from", []) + [e["source"]["url"]]
        return [u for u in dict.fromkeys(urls) if u and u.startswith("http")]

    used_by = Counter(u for e in events for u in candidates(e))
    own_page = {}
    for e in events:
        for u in candidates(e):
            if used_by[u] == 1 and not LIST_PAGE.search(u):
                own_page[e["id"]] = u
                break

    urls = sorted(set(own_page.values()))
    print(f"{len(events)} events: {len(own_page)} come from their own page, "
          f"{len(events) - len(own_page)} only on list pages (placeholder). Fetching {len(urls)} pages...")
    with ThreadPoolExecutor(max_workers=16) as pool:
        found = dict(zip(urls, pool.map(preview_image, urls)))

    outcomes = Counter()
    for e in events:
        url = own_page.get(e["id"])
        if not url:
            e["image_url"], e["image_expires"] = None, False
            outcomes["list page: placeholder"] += 1
            continue
        img, outcome = found[url]
        e["image_url"] = img
        e["image_expires"] = bool(img) and any(h in img for h in EXPIRING)
        outcomes[outcome + (" (expires)" if e["image_expires"] else "")] += 1

    for path in FILES:
        doc = json.loads(path.read_text())
        doc["events"] = events
        path.write_text(json.dumps(doc, indent=2, ensure_ascii=False))

    with_image = sum(1 for e in events if e["image_url"])
    print(f"Images for {with_image}/{len(events)} events.")
    for outcome, n in outcomes.most_common():
        print(f"  {n:3}  {outcome}")
    print("Updated data/events.json and shared/events.json.")


if __name__ == "__main__":
    main()
