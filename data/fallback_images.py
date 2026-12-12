"""Pre-generate fallback card images for events that come without an image_url.

One illustration per taxonomy value, picked at render time by priority:
    format  ->  setting  ->  goal  ->  default
(A concert in a park gets the concert image; a park with no format gets the park image.)
The generic settings indoor / outdoor / weather_dependent say nothing visual, so they are skipped.

Claude draws each one as a flat SVG in a shared style. Output:
    shared/fallback_images/<field>__<value>.svg
    shared/fallback_images/manifest.json      {"priority": [...], "images": {"format:concert": "format__concert.svg", ...}}

Run:
    uv run data/fallback_images.py                 # generate whatever is missing
    uv run data/fallback_images.py --only format   # one field
    uv run data/fallback_images.py --force         # redraw everything
    uv run data/fallback_images.py --coverage      # which image each event in shared/events.json would get
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import anthropic
from anthropic import AsyncAnthropic
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
TAXONOMY = json.loads((ROOT / "shared" / "taxonomy.json").read_text())
OUT = ROOT / "shared" / "fallback_images"
MODEL = "claude-opus-5-5"
PRIORITY = ["format", "setting", "goals"]
SKIP = {"setting": {"indoor", "outdoor", "weather_dependent"}}

STYLE = """You draw hero illustrations for event cards in a Miami things-to-do app.

Every image in the set must look like it belongs to the same family:
- Flat vector illustration, simple geometric shapes, no outlines heavier than 3px, no gradients except at most one soft background gradient.
- Warm Miami palette: coral #e4572e, sunset orange #f2a541, palm green #2f8f5b, ocean teal #1b9aaa, deep navy #1d2b53, cream #fff4e0. You may use tints/shades of these.
- One clear central subject that reads instantly at 264x118 px. Keep the important content inside the middle 70% (cards crop the edges with object-fit: cover).
- Faceless, stylized people only (no facial features). No text, letters, numbers, logos, brand marks or real landmarks.
- No <script>, <foreignObject>, <image>, external references, fonts or CSS @import. Use only basic SVG shapes, paths and groups.

Output ONLY the SVG markup: start with <svg and end with </svg>. viewBox="0 0 528 236", width="528" height="236", xmlns="http://www.w3.org/2000/svg". Keep it under ~6 KB."""

HINTS = {  # extra direction where the bare tag is ambiguous
    "format:show": "a theater/comedy stage with curtains and a spotlight",
    "format:sports_game": "a stadium field with a ball in play",
    "format:fitness": "an outdoor group workout (yoga or run club)",
    "format:exhibition": "framed artworks on a gallery wall",
    "format:screening": "a cinema screen glowing in a dark room with seats",
    "format:volunteer": "people planting trees or cleaning a beach together",
    "format:networking": "small groups chatting with drinks in hand",
    "format:hackathon": "laptops on a long table late at night",
    "setting:venue_hall": "a large event hall with a stage and string lights",
    "setting:private_home": "a cozy living-room gathering",
    "goals:grow_professionally": "career growth: a rising path, briefcase, speaker at a podium",
    "goals:learn_skill": "learning a hands-on skill: tools, a pottery wheel or easel",
    "goals:pure_fun": "pure fun: confetti, music, people celebrating",
    "goals:get_cultured": "culture: museum columns, sculpture, theater masks",
    "goals:date_night": "a couple at sunset by the water, two glasses",
    "goals:local_gems": "a charming small local cafe storefront with plants",
    "goals:give_back": "community giving: hands, seedlings, a heart",
    "default:default": "a sunny Miami street scene with palm trees and a calendar pin",
}


def targets(only: str | None) -> list[tuple[str, str]]:
    out = []
    for field in PRIORITY:
        if only and field != only:
            continue
        out += [(field, v) for v in TAXONOMY[field]["values"] if v not in SKIP.get(field, set())]
    if not only or only == "default":
        out.append(("default", "default"))
    return out


def filename(field: str, value: str) -> str:
    return f"{field}__{value}.svg"


def clean_svg(text: str) -> str:
    m = re.search(r"<svg\b.*</svg>", text, re.S)
    if not m:
        raise ValueError("no <svg> in response")
    svg = m.group(0)
    if re.search(r"<script|<foreignObject|<image\b|xlink:href=\"http|href=\"http|@import", svg, re.I):
        raise ValueError("unsafe element in SVG")
    ET.fromstring(svg)  # raises if not well-formed
    return svg


async def draw(client: AsyncAnthropic, sem: asyncio.Semaphore, field: str, value: str) -> tuple[str, str, str | None]:
    key = f"{field}:{value}"
    subject = HINTS.get(key) or f"an event whose {field.rstrip('s')} is '{value.replace('_', ' ')}'"
    async with sem:
        for attempt in range(2):
            try:
                resp = await client.messages.create(
                    model=MODEL,
                    max_tokens=16000,
                    system=[{"type": "text", "text": STYLE, "cache_control": {"type": "ephemeral"}}],
                    output_config={"effort": "medium"},
                    messages=[{"role": "user", "content": f"Draw: {subject}."}],
                )
                if resp.stop_reason == "refusal":
                    return key, "", "refused"
                text = "".join(b.text for b in resp.content if b.type == "text")
                svg = clean_svg(text)
                (OUT / filename(field, value)).write_text(svg)
                return key, filename(field, value), None
            except (ValueError, ET.ParseError) as e:
                err = str(e)
            except anthropic.APIError as e:
                err = f"API error: {e}"
        return key, "", err


def write_manifest() -> dict:
    images = {}
    for f in sorted(OUT.glob("*__*.svg")):
        field, value = f.stem.split("__", 1)
        images[f"{field}:{value}"] = f.name
    manifest = {"priority": PRIORITY, "skip": {k: sorted(v) for k, v in SKIP.items()}, "images": images}
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def pick(event: dict, manifest: dict) -> str | None:
    """Same rule the server uses: first event value with an image, field by field in priority order."""
    for field in manifest["priority"]:
        for v in event.get(field) or []:
            if f"{field}:{v}" in manifest["images"]:
                return manifest["images"][f"{field}:{v}"]
    return manifest["images"].get("default:default")


def coverage() -> None:
    manifest = write_manifest()
    events = json.loads((ROOT / "shared" / "events.json").read_text())["events"]
    counts: dict[str, int] = {}
    for e in events:
        if e.get("image_url"):
            continue
        name = pick(e, manifest) or "(none)"
        counts[name] = counts.get(name, 0) + 1
    for name, n in sorted(counts.items(), key=lambda x: -x[1]):
        print(f"{n:4}  {name}")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=PRIORITY + ["default"])
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--concurrency", type=int, default=6)
    ap.add_argument("--coverage", action="store_true")
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    if args.coverage:
        return coverage()

    load_dotenv(ROOT / ".env")
    todo = [(f, v) for f, v in targets(args.only) if args.force or not (OUT / filename(f, v)).exists()]
    print(f"Drawing {len(todo)} images with {MODEL}...")
    client, sem = AsyncAnthropic(), asyncio.Semaphore(args.concurrency)
    for coro in asyncio.as_completed([draw(client, sem, f, v) for f, v in todo]):
        key, name, err = await coro
        print(f"  {'FAIL ' + key + ': ' + err if err else 'ok   ' + name}")
    m = write_manifest()
    print(f"{len(m['images'])} images in {OUT.relative_to(ROOT)}/manifest.json")


if __name__ == "__main__":
    asyncio.run(main())
