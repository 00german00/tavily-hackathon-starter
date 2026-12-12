# Data (owner: Sondra)

Find out what we can get on Miami events and businesses, clean it, structure it in the shared shape, and rank it for each person.

Output must match [`../shared/CONTRACT.md`](../shared/CONTRACT.md). The frontend reads it.

## Pipeline

```
1. Collect      Tavily search / extract / crawl on trusted Miami sources
2. Structure    Claude turns each page into Event records (shared shape)
3. Clean        remove duplicates, fix dates, drop past events, tag goals and social level
4. Store        data/events.json to start
5. Recommend    rank events for a UserProfile, with a one-line "why it fits you"
6. Refresh      re-check upcoming events for changes (stretch)
```

## Run it

```bash
uv run data/collect.py      # 1. ~61 Tavily searches -> data/raw/<time>/ (about 1 min, ~61 credits)
uv run data/extract.py      # 2. Claude reads the top 200 pages -> shared/events.json (about 3 min)
uv run data/enrich.py       # 3. fills missing time/place/price from full pages (about 1 min)
uv run data/check.py        # 3b. fixes tags that contradict the facts, merges duplicates, flags gaps (seconds)
uv run data/images.py       # 3c. preview images from each event's own page (about 20 s, no credits)
uv run data/recommend.py --demo    # 4. watch the feed adapt for two made-up users
uv run data/recommend.py --serve   #    or run the API for the frontend on :8787
```

Every script has `--help`. Raw search results stay local (`data/raw/` is ignored by git); `data/events.json` has drop reasons for debugging.

## Tasks

- [ ] List and test sources (see [`sources.md`](sources.md))
- [ ] Collection script: searches by neighborhood and goal, this week and next
- [ ] Extraction: Claude → `Event` records
- [ ] Cleaning: dedupe by venue + date + similar title, Miami time zone, skip unclear dates
- [ ] Tagging: goals, social level, indoor/outdoor, local business yes/no
- [ ] Places too: local businesses worth discovering even without an event (coffee roasters, studios)
- [ ] Export `events.json` for the frontend
- [ ] Recommender: profile in → ranked events with reasons out
- [ ] Use feedback (ratings) to improve ranking (stretch)
- [ ] Live fallback search for "tonight" (stretch)

## Notes

- Sources can disagree. The smoke test found one guide moving a drone show to Dec 19 while another still listed Dec 12. Keep `source.url` and `last_checked` on every record.
- Use the Tavily SDK guide in [`../.agents/skills/tavily-sdk/`](../.agents/skills/tavily-sdk/) and start from [`../quickstart/claude.py`](../quickstart/claude.py).
