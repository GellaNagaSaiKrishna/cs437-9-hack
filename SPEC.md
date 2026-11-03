# SPEC — Campus Cab Sharing

**Group 9** · IIT Gandhinagar · CS437 Open Hackathon

One sentence: an IITGN student picks a destination and a departure time, the
system quietly groups them with other students heading the same way, and
everyone sees what they save by sharing.

---

## Our user

**Who:** Six IITGN campus residents, surveyed through a short Google Form.
Not a single named interview — a small survey — so these are responses, not
one person's story. Still real user input rather than us guessing.

**When/how:** 5–6 October 2026, Google Form, responses in
`docs/user/survey.csv`. Six responses.

**They said** (verbatim from the form):

> "If it was made anonymous until travel, and with a contact mechanism that
> didn't reveal number (like a mask number used by Uber), it would be good."

> Current way of finding a co-passenger: *"Ask people personally"*,
> *"Friends/classmates"*, *"Travel alone"*.

**Changed because of them:**

1. **Nothing reveals a raw phone number** (S14). One respondent asked for an
   Uber-style masked number, and three of six said they would not share their
   contact details at all.
2. **Identity stays hidden until 15 minutes before departure** (S12). The
   top-cited worry was *"safety / not knowing the other passengers"*.
3. **Reliability is tracked** (S16–S19). *"Cancellation/no-show"* was named by
   five of six as a concern, so a credibility score is part of the product,
   not an afterthought.

**Evidence:** `docs/user/survey.csv` (raw export, six rows).

---

## Scope for this version

| In | Out, for now |
| --- | --- |
| Google OAuth sign-in, `@iitgn.ac.in` only | Any other identity provider, open sign-up |
| One end of every trip is IITGN — leaving campus or returning to it | Trips between two off-campus places |
| A fixed list of known destinations | Free-form addresses |
| **Zero detour** — riders share only if already on one another's route | Detour tolerance, out-of-the-way pickups |
| Slots that students create or join | Browsing and choosing a specific co-passenger |
| Auto / cab / any as a preference | Any other vehicle class |
| Luggage declared as suitcases and handbags | Oversized or special cargo |
| Single shared pickup point: Jaiswal mess | Door-to-door pickup on campus |
| Fare **estimates** and savings | Taking payment, splitting money in-app |
| Credibility score affecting grouping preference | Bans, suspensions, appeals |

---

## Reference data

### Route map

One end is always IITGN, so routes form a tree rooted at campus. Two riders
may share **only if one's stop lies on the other's campus-to-leaf path**
(this is what "zero detour" means).

```
IITGN
├── GIFT City
└── Dholakuva metro
    └── Rakshashakti circle
        ├── Kudasan → Sargasan → Gandhinagar Capital stn
        ├── Airport
        └── Sabarmati stn → Ahmedabad Jn (Kalupur) → Maninagar stn
```

**Every node is selectable**, junctions included — a student may pick
Dholakuva metro or Rakshashakti circle as their destination just as they would
pick the airport. A junction stop is simply a group's last drop instead of a
pass-through.

> ⚠️ **Unverified.** This tree and the leg distances below were inferred from
> map coordinates, not measured on the road. Before any fare or match is
> trusted, each leg must be driven or measured once and the table reviewed in
> a pull request. In particular it is **not confirmed** whether the airport
> route passes Dholakuva metro.

Distances live in one table (`places`, `legs`) and are reached through a
single `distance(from, to)` helper, so the static table can later be swapped
for a live maps lookup without touching matching or fare code.

### Pickup point

Every trip boards at one shared point: **Jaiswal mess, IITGN**. Attendance is
proved by a **GPS check-in** from the rider's device inside a **100 m
geofence** around it. The radius is a configuration value — 100 m is chosen
because GPS on campus is reliable and the mess forecourt is well under that
across — and the stored coordinates of the point must be measured on site.

### Timeline of a slot

All times are relative to the slot's departure time.

| Point | What happens |
| --- | --- |
| Slot created | Status `open`; others may join |
| While open | Grouping runs as riders join, and is **provisional** — it may change at any time |
| **T-15 min** | Final re-optimisation runs once, then grouping **freezes**; names and masked contacts are revealed; cancelling now costs credibility |
| **T-10 to T+10 min** | Check-in window at Jaiswal mess |
| After T+10 | Riders who checked in are `attended`; the rest are `no_show` |

### Vehicle capacity

Luggage is counted in units: **handbag = 1, suitcase = 3.**

| Vehicle | Seats | Luggage units |
| --- | --- | --- |
| Auto | 3 | 3 |
| Cab | 4 | 10 |

### Fare basis (estimates only)

| Vehicle | Base | Per km |
| --- | --- | --- |
| Auto | ₹18 | ₹13 |
| Cab | ₹20 | ₹16.50 |

> ⚠️ **Unverified.** Gujarat revised auto fares in mid-2026 but no published
> source gives the new per-km figure; the above is the last confirmed revision
> (Nov 2021). Cab rate is an aggregator figure. These are configuration
> values, not constants, and every number shown to a user is labelled an
> estimate.

### Credibility

New accounts start at **70**, range **0–100**, clamped.

| Event | Change |
| --- | --- |
| Ride completed (checked in at pickup) | +3 |
| Cancelled more than 6 h before departure | 0 |
| Cancelled between 15 min and 6 h before | −5 |
| Cancelled after the T-15 freeze | −15 |
| No check-in at pickup (silent bail) | −25 |

Weekly decay pulls every score back toward the baseline:
`score += (70 − score) × 0.05`.

---

## Statements

Twenty-five statements. Each is one thing a student can do, or one thing that
must never happen, so a test can check it. Fourteen say what must never
happen. Every statement has at least one test in `tests/test_spec.py` named
after it.

### S1 — Creating a slot
An IITGN student can create a slot by giving a direction (from or to campus),
a destination from the known list, a departure time, a vehicle preference and
a luggage count, and immediately sees it listed as `open`.
- *Test:* create a slot as an IITGN user, read that user's slots back, expect
  one `open` slot carrying the fields sent.

### S2 — Joining an open slot
A student can join any `open` slot whose destination, direction and vehicle
preference are compatible with their own request, and is then shown as part of
that slot.
- *Test:* one user creates a slot, a second joins it, both appear in the slot
  and the slot's rider count is two.

### S3 — Never: outsiders cannot use the app
A person whose email is not `@iitgn.ac.in` can never create or join a slot.
- *Test:* attempt both actions with a `gmail.com` identity; expect a refusal
  each time and no change to stored slots.

### S4 — Never: destinations come only from the known list
A slot naming any destination outside the known list is refused.
- *Test:* create a slot for `"Mumbai"`; expect a refusal and no slot stored.

### S5 — The system forms the group; nobody picks a co-passenger
Riders in a slot are grouped by the system. No endpoint lets a student see a
list of candidate people and select one.
- *Test:* three compatible riders join a slot and are grouped without any
  choice being offered; assert no endpoint returns selectable co-passengers.

### S6 — Never: a group is formed only along one route path
Two riders are grouped only if one's destination lies on the other's
campus-to-leaf path in the route tree. Riders whose stops sit on diverging
branches are never grouped.
- *Test:* Kudasan + Dholakuva metro group together (metro is on the way);
  Kudasan + Airport never group (they diverge at Rakshashakti); GIFT City
  never groups with anything else.

### S7 — Never: opposite directions are not grouped
A rider leaving campus is never grouped with one returning to campus.
- *Test:* two riders, same destination and time, opposite directions; expect
  no group.

### S8 — Never: seat capacity is not exceeded
A group never holds more riders than its vehicle has seats (auto 3, cab 4).
- *Test:* add a fifth compatible rider to a full cab group; expect a second
  vehicle, never a group of five.

### S9 — Never: luggage capacity is not exceeded
The luggage units in a group (handbag 1, suitcase 3) never exceed the
vehicle's capacity (auto 3, cab 10).
- *Test:* two riders with two suitcases each (12 units) are never put in one
  cab; an auto never takes a suitcase-carrying rider beyond 3 units.

### S10 — Vehicle preference is honoured
A rider who asked for an auto is never placed in a cab, and vice versa. A
rider who chose `any` may be placed in either.
- *Test:* an auto-only rider and a cab-only rider with identical trips are
  never grouped together; an `any` rider groups with either.

### S11 — Never: a rider is in only one group
A rider already in a group is never included in a second group.
- *Test:* after grouping, run the grouper again; the rider's group membership
  is unchanged and appears exactly once.

### S12 — Never: identities are hidden until 15 minutes before
Before the T-15 point, no rider can see any co-passenger's name or contact.
- *Test:* read the slot as a rider at T-20; expect no name and no contact
  field for anyone else.

### S13 — At 15 minutes before, the group freezes and identities are revealed
At T-15 the grouping stops changing, and each rider can see every
co-passenger's name and masked contact handle.
- *Test:* at T-15 the group membership is identical before and after a
  re-group attempt, and each rider now reads co-passenger names and contact
  handles.

### S14 — Never: a raw phone number is exposed
No response ever contains a co-passenger's real phone number; contact is
always a masked handle.
- *Test:* after reveal, assert the stored raw phone appears in no response
  body, while a masked handle does.

### S15 — Cancelling is free until the freeze
A rider can cancel without penalty up to 15 minutes before departure; a
cancelled rider is never grouped.
- *Test:* cancel at T-30; credibility is unchanged and the rider is excluded
  from the next grouping.

### S16 — Credibility starts neutral and moves on events
A new account starts at 70. A completed ride adds 3; a cancellation between
15 minutes and 6 hours subtracts 5; a cancellation after the freeze subtracts
15; a missed check-in subtracts 25. Scores stay within 0–100.
- *Test:* drive each event once from a fresh account and assert the exact
  resulting score, including clamping at both ends.

### S17 — Credibility decays toward neutral
Each completed week moves a score 5% of the way back to 70.
- *Test:* a score of 20 rises and a score of 100 falls after one simulated
  week, both by 5% of their distance from 70.

### S18 — Never: credibility excludes nobody
A low score never prevents a rider from being grouped. It only breaks ties
between groups that are already valid, preferring a smaller spread of scores.
- *Test:* a rider at score 0 is still grouped when a compatible group exists;
  given two equally valid groupings, the one with the smaller score spread is
  chosen.

### S19 — Attendance is confirmed by a GPS check-in at the pickup point
A rider checks in from their device, which sends its GPS coordinates. The
check-in counts only if the reported position is within the pickup geofence
(100 m of Jaiswal mess) **and** the time is between T-10 and T+10. A rider who
checks in that way is recorded as `attended`; a rider who has not by T+10 is
recorded as `no_show`. A check-in from outside the geofence, outside the
window, or with a reported GPS accuracy worse than the geofence radius is
rejected and does not count as attendance.
- *Test:* a check-in inside the geofence at T-5 → `attended`; no check-in by
  T+10 → `no_show` and credibility drops by 25; check-ins are rejected when
  the coordinates are outside 100 m, when the time is T-30, and when the
  device reports accuracy worse than 100 m.

### S20 — Each rider's share and saving are shown
A rider's share is the sum, over each leg of the route, of that leg's cost
divided by the number of riders on board for it. Their saving is their solo
fare minus that share.
- *Test:* for a known three-rider chain with known leg distances, assert each
  rider's share and saving to the rupee, and that the shares sum to the total
  fare.

### S21 — Never: the app handles money
No endpoint takes a payment, stores a payment instrument, or claims a fare is
final. Every amount is marked an estimate.
- *Test:* assert no payment endpoint exists and that every fare field is
  returned alongside an `estimate` marker.

### S22 — Never: a student cannot act on another's request
A student cannot cancel, join on behalf of, check in for, or read the group of
a request that is not theirs.
- *Test:* attempt each action as a different student; expect a refusal and no
  state change.

### S23 — Grouping is provisional until T-15, then re-optimised once and frozen
While a slot is open, grouping runs as riders join and may change at any time.
At T-15 the system re-optimises the whole slot in one pass — reconsidering
every rider together rather than keeping whoever joined first — choosing the
arrangement that seats the most riders within the capacity, preference and
route rules, and among equally good arrangements the one with the smallest
spread of credibility scores. After that pass the grouping never changes.
- *Test:* riders joining in an order that yields a poor provisional grouping
  are rearranged into the better arrangement at T-15; given two arrangements
  seating equal numbers, the one with the smaller credibility spread is
  chosen; a rider joining after T-15 never alters an existing group.

### S24 — Never: only a verified IITGN Google account can sign in
Sign-in is Google OAuth. A session is created only when the provider returns a
**verified** email ending in `@iitgn.ac.in`. Any other domain, an unverified
email, a missing or malformed token, or a lookalike domain
(`iitgn.ac.in.example.com`, `xiitgn.ac.in`) never produces a session, and
every action in this spec requires one.
- *Test:* a verified `@iitgn.ac.in` identity gets a session; a `gmail.com`
  identity, an unverified `@iitgn.ac.in` identity, each lookalike domain, and a
  missing token all get no session; calling any slot endpoint without a session
  is refused.

### S25 — Never: a rider is never silently left unmatched
A rider who has no co-passenger at T-15 is told so, and their slot is marked
`unmatched` rather than disappearing. They keep their booking and may travel
alone; being unmatched never changes their credibility.
- *Test:* a lone rider at T-15 reads an `unmatched` status with no
  co-passengers, and their credibility is unchanged.

---

## Future scope (not in this version)

Free-form destinations through a live maps lookup (the `distance()` helper
exists for exactly this), detour tolerance so near-miss routes can share,
groups larger than one vehicle, in-app chat, preference filters beyond vehicle
type, scooter rentals, and real payment or fare settlement.

---

## Open decisions

1. **Route topology and distances are unverified** (see the warning above).
   Until measured, every fare and match is provisional.
2. **Masked contact vs raw contact.** This spec keeps the masked handle (S14),
   because it came directly from a survey respondent and three of six refused
   to share contact details. A later discussion preferred revealing a real
   contact at T-15; that would drop S14 and contradict our own user evidence.
   **The group needs to settle this.**
3. **Fare rates need a current source** before the demo.
