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
