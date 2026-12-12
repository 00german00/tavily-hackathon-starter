# Frontend (owner: German)

The resident's experience: get to know me → swipe → sign up → how was it?

**Build against [`../shared/sample_events.json`](../shared/sample_events.json)** until the data side serves real events. Same shape, so swapping is one line. See [`../shared/CONTRACT.md`](../shared/CONTRACT.md).

## Screens

- [ ] **Welcome:** one line on "date your city", a start button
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

## Decisions to make

- [ ] Stack (suggestion: a simple web app, mobile-sized)
- [ ] Where profile, swipes and feedback are stored for the demo (browser storage is fine)

## Notes
