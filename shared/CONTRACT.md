# Data contract

The shape both sides agree on. The data side produces it, and the frontend reads it.
Change it in a small PR of its own, and tell the other person.

Dates are ISO 8601 with the Miami offset, e.g. `2026-12-13T09:00:00-05:00`.

## Goals (shared list)

`grow_professionally` · `learn_skill` · `pure_fun` · `get_cultured` · `date_night` · `local_gems` · `give_back`

## Event

Also used for places with no fixed time (`kind: "place"`, no `start`).

| Field | Type | Example / values |
|---|---|---|
| `id` | string | `"evt_beach-cleanup-2026-12-13"` |
| `kind` | `"event"` \| `"place"` | |
| `title` | string | |
| `description` | string | 1–2 sentences |
| `goals` | Goal[] | `["give_back"]` |
| `start` / `end` | string \| null | ISO date-time |
| `recurring` | string \| null | `"Every Thursday 7pm"` |
| `venue` | object | `{ name, address, neighborhood, lat, lng }` |
| `business` | object \| null | `{ name, website, is_local }` |
| `price` | object | `{ min, max, is_free }` in USD |
| `social_level` | enum | `solo_friendly` · `bring_a_friend` · `meet_people` · `big_crowd` |
| `setting` | enum | `indoor` · `outdoor` · `both` |
| `signup` | object \| null | `{ type: "ticket" \| "rsvp" \| "walk_in", url }` |
| `status` | enum | `scheduled` · `changed` · `sold_out` · `cancelled` |
| `source` | object | `{ name, url, last_checked }` |
| `image_url` | string \| null | |
| `why` | string \| null | Filled per user by the recommender: "Good if you want to meet people without small talk" |

## UserProfile

| Field | Type | Example / values |
|---|---|---|
| `goals` | Goal[] | `["date_night", "give_back"]` |
| `interests` | string[] | `["coffee", "art", "running"]` |
| `home_neighborhood` | string | `"Brickell"` |
| `max_travel_minutes` | number | `20` |
| `budget` | enum | `free` · `under_25` · `under_75` · `any` |
| `social` | enum | same values as `social_level` |
| `language` | enum | `en` · `es` · `both` |

## Swipe

`{ event_id, action: "like" | "pass" | "going", at }`

## Feedback

`{ event_id, rating: 1-5, review, would_go_again: boolean, share_with_business: boolean, at }`
