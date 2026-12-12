# Dale

> **Dale. Date your city.** The app gets to know you, then suggests local things to do, one swipe at a time.

**Why "Dale":** in Miami, *¡dale!* means "let's go, go for it", which is exactly what we want people to say to their city. It's also a person's name, which fits the idea of dating your city.

Built for the Tavily Build Day, **Open lane**: Claude + Tavily, applied to a local problem in Miami.

## The problem

People have free time but don't know what to do with it. Looking takes effort, and most people don't know what to look for. Meanwhile, the local businesses and community groups that offer great experiences struggle to be found.

## The idea

Treat your city like someone you're dating. Get to know it, try new things together, and find out what you love.

1. **Get to know me:** a short, personal onboarding about my interests and goals.
2. **Swipe:** a stream of suggested events and places. Swipe right to go, left to pass.
3. **Sign me up:** one tap to enroll, RSVP or get tickets. The app keeps me updated if anything changes.
4. **How was it?** A quick rating and review afterward improves my future picks and gives the business real feedback.

### Goals a person can pick

| Goal | Examples |
|---|---|
| Grow professionally | Talks, networking nights, workshops |
| Get better at something | Classes, run clubs, language exchanges |
| Pure fun | Concerts, trivia, festivals |
| Get cultured | Museums, gallery nights, cultural festivals |
| Plan a date night | Dinner + activity, sunset spots, live music |
| Discover local gems | Coffee shops that roast their own beans, independent shops |
| Give back | Beach cleanups, food banks, community gardens |

### Who benefits

- **Residents:** less searching, more doing, and a city that feels like home.
- **Local businesses and community groups:** being in the database means being recommended to the right people, plus curated reviews from customers who actually came.

## Team and ownership

We work in parallel and merge through pull requests.

| Person | Owns | Folder |
|---|---|---|
| **German** | Frontend: onboarding, swipe experience, event details, sign-up, feedback screens | [`frontend/`](frontend/) |
| **Sondra** | Data: what we can get on events and businesses, cleaning it, structuring it, and serving personalized picks | [`data/`](data/) |
| **Both** | The data contract between the two sides | [`shared/`](shared/) |

**The contract is how we stay unblocked.** The frontend builds against [`shared/sample_events.json`](shared/sample_events.json) from minute one. The data side produces real events in the same shape. Changing the shape? Update [`shared/CONTRACT.md`](shared/CONTRACT.md) in its own small PR and tell the other person.

## User stories

### Resident

**Onboarding**
- [ ] As a new user, I answer a few quick questions so the app learns my interests, goals, neighborhood, budget and how social I feel.
- [ ] As a new user, I can pick one or more goals (grow, learn, fun, culture, date night, local gems, give back).
- [ ] As a user, I can set how far I'll travel (minutes, not miles).

**Discover (swipe)**
- [ ] As a user, I see one suggestion at a time with the key facts: what, when, where, travel time, price, how social it is, and why it fits me.
- [ ] As a user, I swipe right to save or go, and left to pass.
- [ ] As a user, I can save something for later (German is building this), especially movies and exhibitions that run for weeks.
- [ ] As a user, I can filter by time (tonight, this weekend), goal and budget.
- [ ] As a user, I can see when an event was last checked and where the info came from.

**Sign up and updates**
- [ ] As a user, I can sign up, RSVP or buy tickets with one tap, or be sent to the right page.
- [ ] As a user, I get notified if an event I'm going to changes time, moves, sells out or is cancelled, with a similar alternative.

**After the event**
- [ ] As a user, I'm asked "How was it?" and can rate it and leave a short review.
- [ ] As a user, my ratings make my future suggestions better.

### Local business or community group
- [ ] As a business, I'm included in recommendations when I'm a good fit for someone.
- [ ] As a business, I receive ratings and reviews from people who actually attended.
- [ ] Later: as a business, I can add or update my own events.

### Next (after the hackathon demo)
- [ ] Reminders before a saved `ongoing` item ends.
- [ ] Timeliness boosts in ranking: opening weekend, one time only, last chance.
- [ ] Search for new movie releases and special screenings.

### Later / TBD
- [ ] A personal agent that plans for you ("plan my Saturday", "find a date night under $80").
- [ ] Going with friends or meeting others who are going.
- [ ] Other cities.

## Hackathon scope

**Must have (demo):**
- Onboarding → swipe stream → event detail → "I'm going" → feedback screen
- Real Miami events and places collected with Tavily, structured by Claude
- Personalized order of suggestions based on the profile

**Nice to have:**
- Live "tonight" search when the pool runs low
- Weather flag on outdoor events
- Re-checking saved events for changes

**Not in the hackathon:** accounts and logins, real ticket purchases, business portal, push notifications, posting reviews to external sites.

## Demo story (2–3 min)

1. "It's Saturday, I have free time, and I don't know what to do."
2. Onboarding: I pick *give back* and *date night*, I'm in Brickell, 20 minutes max.
3. I swipe: a beach cleanup, a gallery night, a coffee roaster. Each shows why it fits me.
4. I tap "I'm going" on one.
5. "After the event": I rate it and that feedback goes to the business.
6. Close: residents date their city, and local businesses get found.

## Open questions

- [x] Name: **Dale**
- [ ] Check that the name is free: app stores, domain, Instagram handle
- [ ] Frontend stack (web app is the fastest to demo)
- [ ] How the frontend gets data: a static JSON file first, then a small API
- [ ] Personal agent: in scope or not?
