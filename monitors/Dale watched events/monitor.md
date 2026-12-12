# Dale watched events

- Cadence: daily (run `uv run data/monitor.py`)
- Kind: extract
- URLs: each watched event's own page: its sign-up page, else the page we found it on. The list is
  built each run from the events people marked "going" (the Dale server's state file), or, when that
  file isn't on this machine, every event in the next 7 days. Each page is read with Tavily extract,
  using the event's title as the query, so only the part about that event is kept.
- Alert when: the sha256 of an event's extracted text changed since the last run, and Claude, reading
  the new text, finds a different time, price or status (sold out, cancelled, postponed). A page that
  couldn't be read this run is not an alert and keeps its old snapshot.
- Snapshot: snapshot.json

## Run again

Read this file. Run `uv run data/monitor.py` (or `--dry-run` to only report). It extracts the same
pages, compares them to snapshot.json using the alert rule above, writes changed events into
data/events.json and shared/events.json (status `changed`, `sold_out` or `cancelled`, plus new
times or prices, and `source.last_checked` for every page read), prints only the changes, then
replaces snapshot.json. The Dale server's `check_for_updates` then tells the people going.
