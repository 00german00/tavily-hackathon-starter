# Frontend (owner: German)

The resident's experience: get to know me → swipe → sign up → how was it?

**Build against [`../shared/sample_events.json`](../shared/sample_events.json)** until the data side serves real events. Same shape, so swapping is one line. See [`../shared/CONTRACT.md`](../shared/CONTRACT.md).

## Screens

- [ ] **Welcome:** "Dale. Date your city." and a start button
- [ ] Swipe right / "I'm going" button can say **Dale →**
- [ ] **Onboarding** (3–5 quick steps), saves a `UserProfile`:
  - [ ] Goals (pick one or more)
  - [ ] Interests
  - [ ] Home neighborhood + how far you'll travel (minutes)
  - [ ] Budget
  - [ ] How social you feel
- [ ] **Swipe stream:** one card at a time
  - [ ] Card: title, when, where, travel time, price, social level, "why it fits you"
  - [ ] Right = interested, left = pass, tap = details
  - [ ] Quick filters: tonight / this weekend, goal, budget
- [ ] **Event details:** full info, source link, "last checked", map link
- [ ] **I'm going:** sign-up button (opens `signup.url` for now), confirmation
- [ ] **My plans:** events I said yes to, with any status changes
- [ ] **How was it?** Rating (1–5), short review, "would go again?"

## Real data (from Sondra)

**Option 1, static file:** read [`../shared/events.json`](../shared/events.json) instead of `sample_events.json`. Same shape, about 114 real Miami events. `why` is empty there.

**Option 2, the recommender API (personalized order + `why` on every card):**

```bash
uv run data/recommend.py --serve        # http://localhost:8787
```

```js
const res = await fetch("http://localhost:8787/recommend", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({
    profile,                       // UserProfile from onboarding (shared/CONTRACT.md)
    history: { swipes, feedback }, // everything the user did so far
    when: "weekend",               // today | tonight | weekend | next_2_weeks | any
    limit: 20,
  }),
});
const { events, learned } = await res.json();
// events: ranked cards, each with `why`, `score`, `travel_minutes`
// learned: notes like "Fewer park events: you passed on 4 of them." (nice to show)
```

Send the full `history` on every call. The API keeps no state, so learning works as soon as swipes are sent.

Card tips:
- `start` ending in `T00:00:00` means the date is known but the time isn't: show "Saturday", not "12:00 AM".
- `price_level: "unknown"`: hide the price.
- `kind: "ongoing"`: show "Through Jan 15" from `available_until`. Good candidates for "save for later".
- `status: "sold_out"` items are already filtered out by the API.
- `image_url: null` (about 2 in 3 events): show a placeholder picked by the first `format` (concert, market, class…).
- `image_expires: true`: Instagram/Facebook image; if it fails to load, fall back to the placeholder.

## Decisions to make

- [ ] Stack (suggestion: a simple web app, mobile-sized)
- [ ] Where profile, swipes and feedback are stored for the demo (browser storage is fine)

## Notes
