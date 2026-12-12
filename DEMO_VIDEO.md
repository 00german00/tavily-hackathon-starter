# Demo video plan (2 minutes or less)

For the Build Day submission. Record each part separately and trim: Claude's response time eats the 2 minutes otherwise.

## Script

**0:00–0:15 · The problem (hook)**
"Miami has endless things to do, but they're scattered across hundreds of sites. So we default to the same three spots."
Show a quick scroll of messy tabs (Eventbrite, RA, venue calendars), then cut to Claude.

**0:15–0:40 · Get to know me**
In Claude: *"Dale, help me find something to do this weekend."*
Show onboarding: pick goals (e.g. Pure fun, Date night), neighborhood and budget. Keep it fast.

**0:40–1:15 · Swipe (the heart of the demo)**
- The Miami Vice cards with real event photos.
- Swipe left on one, right on two.
- Open one card's detail view: time, price, "Good for", the map, the sign-up link.
- Mark one as **Going**.

**1:15–1:35 · Dale keeps you posted**
*"Check for updates."* Show a change on the event you're going to (new price, sold out, moved time) and the suggested alternative.
Voiceover: "A daily Tavily monitor re-reads the pages of events you're going to."

**1:35–1:55 · Under the hood (fast)**
One slide or voiceover: Tavily searches and reads more than 500 Miami pages, plus photos and live changes. Claude turns them into clean, tagged events, checks every detail and photo, and ranks picks to your goals.
Flash the numbers: 100 events, real photos, Claude-checked.

**1:55–2:00 · Close**
The Dale logo (`frontend/claude-app/brand/dale-logo.png`): **"Dale. Date your city."**

## Before recording

- **Pull `main` and restart the server** once Sondra merges the image and monitor PR (she'll say when). The restart is what allows the new photo hosts (Wikimedia, Spotify and others).
- **Re-add the Dale connector** in Claude if photos still don't show.
- **Start from a clean profile** so onboarding runs fresh.
- **For the update moment, use a real change** found by `data/monitor.py`, or label it on screen as a demo. Don't fake a "sold out" on a real event.

## Submission text ("What it does")

> Miami has endless things to do, but they're scattered across hundreds of ticket sites, venue calendars and community pages, so people default to the same few spots while local businesses and community groups go unnoticed. Dale gets to know your goals (have fun, get cultured, meet people, give back, plan a date night), then suggests events and places one swipe at a time right inside Claude. Tavily searches and reads more than 500 pages to find Miami's events, photos and live changes, and Claude turns them into clean, tagged events, checks every detail and photo, and matches the picks to you.
