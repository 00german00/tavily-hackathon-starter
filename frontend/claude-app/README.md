# City Picks: the app inside Claude

An [MCP App](https://modelcontextprotocol.io/extensions/apps): an MCP server whose tool results show up as interactive cards right in the Claude chat. You ask "what should I do this weekend?" and get a row of cards with **Pass**, **More like this** and **I'm going** buttons.

| File | What it does |
|---|---|
| `server.py` | The MCP server. Tools + the `ui://city-picks/cards.html` resource |
| `cards.html` | The card UI. Gets tool results from Claude, sends button taps back as chat messages |
| `onboarding.html` | The first-run card, in the same brand as the cards: five steps (name and language, goals, this-or-that, budget/times/company, neighborhood and travel time) and a profile summary where each answer can be edited. Returning people land on the summary. Saves each step with `save_profile` and keeps the model updated, so the person can switch to talking at any point |

## How it works

The host (Claude, ChatGPT, or any MCP assistant) holds the conversation. This server holds what has to survive
between conversations: the profile, swipes, the watch list and ratings. Every tool returns readable text, so
hosts without card support and voice mode still work.

| Step | Tool | Cards? | Does |
|---|---|---|---|
| Get to know you | `get_profile` | | Profile, whether onboarding is done, pending check-ins. Called first |
| | `start_onboarding` | yes | Onboarding form. In voice mode the model asks the same questions aloud |
| | `save_profile` | | Partial saves are fine; returns what's still missing |
| Picks | `recommend_things_to_do` | yes | Ranks the pool with the profile plus learned swipes and ratings |
| | `search_city` | | Tavily search for live events (needs `TAVILY_API_KEY`) |
| | `show_event_cards` | yes | Shows events the model found live |
| Swipes | `record_swipe` | | `like`, `pass`, `going`. "Going" adds the event to the watch list |
| | `unwatch_event` | | Plans changed |
| Monitoring | `check_for_updates` | yes | For scheduled runs: changes to watched events (with an alternative), "How was it?" check-ins, new picks. Says `notify: false` when there's nothing to say |
| Scheduling | `get_routines` | | Recurring jobs with a cron schedule and the exact prompt, for the host's own scheduler (Claude scheduled tasks, ChatGPT tasks, reminders) |
| How was it? | `record_feedback` | | Rating, review, would go again, share with the business |

**Prompts** (slash commands in hosts that support them, and good prompts for scheduled runs): `get_to_know_me`,
`weekend_picks`, `check_my_plans`, `how_was_it`.

**Card buttons** call tools directly, with no chat turn: Pass and ♡ use `record_swipe`, the onboarding form uses
`save_profile`, and the stars use `record_feedback`. Only "More" and "I'm going" post a chat message, because
those need the model to do something next.

**State** lives in `frontend/claude-app/state/users.json` (gitignored), one profile per `CITY_PICKS_USER`
(default `me`). There are no accounts yet: a remote connector serves one profile until we add OAuth.
`CITY_PICKS_POOL=path.json` points the server at another events file, which is handy for demoing a change.

## Run it in Claude

**Claude Desktop** (simplest). Go to Settings → Developer → Edit Config, add this, then restart:

```json
{
  "mcpServers": {
    "city-picks": {
      "command": "uv",
      "args": ["run", "--directory", "/ABSOLUTE/PATH/tavily-hackathon-starter", "frontend/claude-app/server.py"]
    }
  }
}
```

**claude.ai** (web or mobile). The hosted server runs on Railway, so your computer doesn't need to be on. Go to Settings → Connectors → Add custom connector and enter:

```
https://dale-mcp-production.up.railway.app/mcp
```

### Hosting on Railway

The `dale-mcp` project on Railway runs one service, `dale-mcp`, deployed from the CLI (no GitHub link). To ship changes, run this from the repo root:

```bash
railway up --service dale-mcp      # uploads the folder (respects .gitignore), builds, deploys
railway logs --service dale-mcp    # check it started
```

The service is configured with Railway variables, set with `railway variables --service dale-mcp --set KEY=value`:

| Variable | Value | Why |
|---|---|---|
| `RAILPACK_START_CMD` | `python frontend/claude-app/server.py --http` | Railway's builder can't detect a start command for this layout |
| `RAILPACK_PYTHON_VERSION` | `3.13` | `requires-python` alone doesn't pick a version |
| `HOST` | `0.0.0.0` | the server binds to `127.0.0.1` unless this is set |
| `CITY_PICKS_STATE` | `/data/users.json` | profiles live on the `/data` volume, so they survive redeploys |
| `TAVILY_API_KEY` | from `.env` | used by `search_city` |

Railway sets `PORT` and `RAILWAY_PUBLIC_DOMAIN` itself. The server reads both, so `MCP_ALLOWED_HOSTS` isn't needed there.

The connector icon comes from `brand/dale-icon-128.png`. The server sends it in `serverInfo.icons` and also serves it at `/favicon.ico` for clients that use the domain's favicon. claude.ai caches the icon when the connector is added, so remove and re-add the connector after you change it.

### Local server over a tunnel

To test local changes from claude.ai before deploying, expose your machine with a tunnel:

```bash
uv run frontend/claude-app/server.py --http          # serves http://127.0.0.1:8000/mcp
cloudflared tunnel --url http://127.0.0.1:8000       # prints https://<name>.trycloudflare.com
# Restart the server with that hostname allowed:
MCP_ALLOWED_HOSTS=<name>.trycloudflare.com uv run frontend/claude-app/server.py --http
```

Then add `https://<name>.trycloudflare.com/mcp` as a custom connector (use a different name from the hosted Dale connector).

Try: *"I'm in Brickell, want a date night or to give back this weekend, under $25. What should I do?"*

## Preview the cards without Claude

```bash
python3 -m http.server 8765   # run this from the repo root
open http://localhost:8765/frontend/claude-app/cards.html
```

When the page isn't inside Claude, it renders `shared/sample_events.json`. Add `?data=real` to render Sondra's `shared/events.json` instead, and `?view=onboarding` or `?view=update` to see the other screens. Open `onboarding.html` directly to step through the first-run flow; a side panel shows every message the card would send to Claude. Add `?returning` to see the summary a returning person gets, `?lang=es` to start in Spanish, or `?fail` to see what happens when a save fails.
