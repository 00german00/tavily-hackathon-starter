# Data contract

The shape both sides agree on. The data side produces it, and the frontend reads it.
Change it in a small PR of its own, and tell the other person.

- **Files:** `shared/events.json` (real data) and `shared/sample_events.json` (mock data, same shape).
- **Tag values:** every tag field uses only the values in [`taxonomy.json`](taxonomy.json). Single-value fields can be `"unknown"`.
- **Dates:** ISO 8601 with the Miami offset, e.g. `2026-12-13T09:00:00-05:00`.

## Event

One item in the swipe stream. Three kinds:
- `event`: a specific date and time (a beach cleanup on Saturday at 8am)
- `ongoing`: available over a date range, often at many times or places (a movie, an exhibition, a light show)
- `place`: always there (a coffee roaster)

### Basics

| Field | Type | Notes |
|---|---|---|
| `id` | string | Stable id |
| `kind` | `event` \| `ongoing` \| `place` | |
| `title` | string | |
| `description` | string | 1–2 sentences |
| `goals` | string[] | From taxonomy `goals` |
| `topics` | string[] | From taxonomy `topics` (art, tech, wine…) |

### When

| Field | Type | Notes |
|---|---|---|
| `start` / `end` | string \| null | For `event` |
| `available_from` / `available_until` | string \| null | For `ongoing` (dates) |
| `recurring` | string \| null | Free text: "Every Thursday 7pm", "Open daily 7am–5pm" |
| `time_of_day` | string[] | morning, afternoon, evening, late_night |

### Where

| Field | Type | Notes |
|---|---|---|
| `venue` | object | `{ name, address, neighborhood, lat, lng }` (main venue; lat/lng may be null) |
| `other_venues` | object[] | Same shape, for `ongoing` items at several places |

### Cost and booking

| Field | Type | Notes |
|---|---|---|
| `price` | object | `{ min, max }` in USD, either may be null |
| `price_level` | one | free · $ · $$ · $$$ · $$$$ |
| `payment` | one | free · pay_at_door · ticketed · rsvp_free · donation |
| `planning` | one | drop_in · book_ahead · sells_out |
| `signup` | object \| null | `{ type: "ticket" \| "rsvp" \| "walk_in", url }` |

### What it's like

| Field | Pick | Values |
|---|---|---|
| `interaction` | one | watch · participate · connect |
| `good_for` | many | solo · date · friends · group · family · meeting_new_people |
| `crowd_size` | one | intimate · small · medium · large · massive |
| `energy` | one | chill · moderate · active |
| `duration` | one | under_1h · 1_3h · half_day · full_day · multi_session |
| `dress` | one | casual · smart · dressy |
| `language` | one | en · es · both |
| `format` | many | class, workshop, talk, meetup, networking, hackathon, tasting, party, concert, … |
| `setting` | many | beach, park, rooftop, bar, cinema, museum, outdoor, indoor, weather_dependent, … |
| `audience` | many | all_ages, kid_friendly, kids_likely, 18_plus, 21_plus, pet_friendly, … |
| `vibe` | many | relaxed, lively, romantic, artsy, nerdy, upscale, … |
| `food_drink` | many | food_served, alcohol, alcohol_free |
| `special` | many | hidden_gem, iconic, new_opening, new_release, one_time_only, recurring, holiday, major_event |

Full value lists: [`taxonomy.json`](taxonomy.json).

### Who and trust

| Field | Type | Notes |
|---|---|---|
| `organizer` | one | local_independent · chain · nonprofit · city_government · major_promoter |
| `business` | object \| null | `{ name, website }` |
| `status` | enum | scheduled · changed · sold_out · cancelled. Kept current by `data/monitor.py` |
| `confidence` | one | high (official page) · medium (listing/article) · low (social post, unclear details) |
| `source` | object | `{ name, url, last_checked }`. `last_checked`: the last time the page was read (monitor) |
| `image_url` | string \| null | An https image that loads. Null: show a placeholder by `format` |
| `image_source` | enum \| null | event_page · performer · venue_site · performer_commons · venue_commons |
| `image_credit` | string \| null | For Wikimedia Commons photos: the file page with the license. Show "Photo: Wikimedia Commons" linked here |
| `showtimes` | string[] | Optional. The same show at several times on one day (ISO 8601). `start` is the first |
| `flags` | string[] | Data gaps found by `data/check.py`: `no_venue`, `no_neighborhood`, `no_signup_link`, `no_end_date`, `low_confidence` |
| `image_expires` | boolean | true for Instagram/Facebook images (links stop working after about a day) |
| `why` | string \| null | Filled per user by the recommender: "Good if you want to meet people without small talk" |

## UserProfile

| Field | Type | Example / values |
|---|---|---|
| `goals` | string[] | `["date_night", "give_back"]` |
| `topics` | string[] | `["coffee", "art", "wine"]` |
| `home_neighborhood` | string | `"Brickell"` |
| `max_travel_minutes` | number | `20` |
| `max_price_level` | one | free · $ · $$ · $$$ · $$$$ |
| `interaction` | one | watch · participate · connect |
| `good_for` | string[] | who they usually go with: `["solo", "date"]` |
| `language` | one | en · es · both |

## Swipe

`{ event_id, action: "like" | "pass" | "going" | "save", at }`

`save` = save for later (built by German). Mostly for `ongoing` items like movies and exhibitions.

## Feedback

`{ event_id, rating: 1-5, review, would_go_again: boolean, share_with_business: boolean, at }`

## Ranking principles

- Dale keeps people **in the know about everything** they can do, not only local spots. Chains and big events are fine.
- Local independent businesses get a small boost.
- Learning works per dimension: "always passes on massive events", "loves hands-on", "never beach".
