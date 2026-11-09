# spec_10 — Campus Cab Sharing (consolidated spec)

> **Design record.** These T1-T14 statements are now the live spec: `SPEC.md` adopts them (plus T15, signing out) and replaces S1-S25. Read `SPEC.md` for the current wording; this file keeps the original design-meeting notes and the old-to-new mapping.

**Group 9** · IIT Gandhinagar · CS437 Open Hackathon

One sentence: an IITGN student signs in with their institute account, posts
where they are going and one or more time slots they could leave in, and the
system quietly puts them in a cab group with other students going the same
way. Who they are riding with stays hidden until shortly before the ride.

This file merges the twelve statements in `SPEC.md` (Venkat–Arun) with the
features from our second design meeting (privacy timing, multiple slots,
luggage, cancellation windows, credibility, institute integration, payment).
It has **14 statements**, T1–T14. Where an old statement was folded in, it is
named next to the new one. The old-to-new mapping is at the end.

---

## What changed from `SPEC.md`

| Before (`SPEC.md`) | Now (`spec_10.md`) | Why |
| --- | --- | --- |
| Exactly two people per match | A group of 2 up to cab capacity, seats and luggage counted | Design meeting: luggage and group size |
| One time window per request | A request can offer several slots (e.g. 17:30, 19:30) | Design meeting: multiple slots |
| Identity shown once both accept | Identity shown only when everyone has accepted **and** the slot starts within 15 minutes | Design meeting + survey: "anonymous until travel" |
| A match is final once made | The group can be rearranged in the backend until the reveal | Credibility-based grouping |
| Only `waiting` requests can be cancelled, at no cost | Cancelling is allowed only up to the reveal; late cancelling lowers credibility | Survey: no-show was a top concern for 5 of 6 |
| Sign-in by `@iitgn.ac.in` email | Sign-in through IITGN's own login, verified against institute records | Design meeting: IITGN authentication |
| No money handled | Still no money handled, now stated as a rule | Design meeting: payment left to the group |

Defaults below (15 minutes, 2 hours, seat and bag limits, credibility points)
are our team's starting numbers. They are named constants so we can change
them without changing the statement.

| Constant | Default |
| --- | --- |
| `REVEAL_BEFORE` | 15 minutes before slot start |
| `FREE_CANCEL_BEFORE` | 2 hours before slot start |
| `MAX_SEATS` | 4 riders per cab |
| `MAX_SUITCASES` | 3 per cab |
| `MAX_HANDBAGS` | 4 per cab |
| Starting credibility | 100 |
| Late-cancel penalty | −10 |

---

## Statements

Each statement is one thing a student can do, or one thing that must never
happen, so a test can check it. Six are "never" statements (T1, T5, T9, T10,
T12, T13).

### T1 — Never: only verified IITGN members can use the app  *(was Bhava Ram)*
Signing in goes through IITGN's institute login. A person without a valid
IITGN account, or with any non-`@iitgn.ac.in` email, can never sign in or
create a request.
- *Test:* attempt sign-in and posting with a `gmail.com` identity and with an
  IITGN-looking email the institute login does not confirm; both are refused
  and nothing is stored.

### T2 — Post a request with one or more slots  *(was Venkat)*
A signed-in student posts a trip: destination, direction (leaving campus or
returning to it), and one or more departure slots (e.g. 17:30 and 19:30). It
immediately shows as `waiting`, with every slot listed.
- *Test:* post with two slots; read the student's requests back; expect one
  `waiting` request carrying both slots exactly as sent.

### T3 — Declare luggage when posting
Every request states how many suitcases and how many handbags the student is
carrying (zero is allowed). A request without these counts is refused.
- *Test:* post without luggage counts → refused; post with `1 suitcase,
  2 handbags` → stored with those counts.

### T4 — The system forms the group; nobody chooses  *(was Sanjay, Suchith, Tarun, Koushik)*
Requests are grouped only when they share the same destination, the same
direction, and at least one common slot. Students never see a list of other
people's requests and never pick their co-passengers.
- *Test:* two compatible requests → grouped together. Different destination,
  opposite direction, or no common slot → never grouped. There is no endpoint
  that lists other students' open requests.

### T5 — Never: a student is in two groups at once  *(was Rohit)*
A request belongs to at most one group at a time. If a student offered
several slots and is grouped in one of them, their other slots are released
and can no longer be matched.
- *Test:* a request with slots 17:30 and 19:30 is grouped at 17:30; a later
  compatible request at 19:30 is not grouped with it, and no request id
  appears in two groups.

### T6 — A group always fits in one cab
A group never has more riders than `MAX_SEATS`, more suitcases than
`MAX_SUITCASES`, or more handbags than `MAX_HANDBAGS`. A request that would
push a group over any limit goes to another group or keeps waiting.
- *Test:* a group holding 2 suitcases; a new compatible request with
  2 suitcases is not added to it. Five compatible requests with no luggage
  form groups of at most four.

### T7 — Higher-credibility students are grouped together
Each student has a credibility score (starts at 100). When there are more
compatible requests than fit in one cab, the system fills groups starting
from the highest credibility, so reliable riders end up together.
- *Test:* five compatible requests with credibility 100, 100, 100, 100, 60;
  the four at 100 form one group and the one at 60 is left out of it.

### T8 — Groups can change in the backend until the reveal
Before the reveal (see T9), the system may rearrange a group: if a
higher-credibility student posts a compatible request later, they can take a
lower-credibility student's place. The displaced request goes back to
`waiting` and is matched again if possible. Because nobody has seen anyone's
identity yet, nobody can tell a swap happened. After the reveal a group is
fixed.
- *Test:* a full group with one member at 60; a new compatible request at 100
  arrives 1 hour before the slot → the 60 is moved out and back to `waiting`.
  The same arrival 10 minutes before the slot → the group is unchanged.

### T9 — Never: identities hidden until the last 15 minutes  *(was Hanook)*
No group member can see another member's name or contact until **both** are
true: every member has accepted the group, and the slot starts within
`REVEAL_BEFORE` (15 minutes). Before that, the group view shows only the
destination, slot, number of riders and total luggage.
- *Test:* everyone accepts 1 hour before → no names or contacts in the view.
  15 minutes before, with one member not yet accepted → still hidden.
  15 minutes before, all accepted → revealed.

### T10 — Never: a raw phone number is shown  *(was Arjun, Arun)*
At the reveal each member sees the others' names and a masked contact
handle that relays calls or messages. The raw phone number is never shown to
another student, before or after the reveal. (Survey: one explicit request
for an Uber-style masked number; three of six unwilling to share theirs.)
- *Test:* after the reveal the view has a name and a masked handle for each
  partner, no phone field, and the full number appears nowhere in the
  response.

### T11 — Cancelling only inside the window, and it counts  *(was Rajeev)*
A student can cancel their own request:
- more than `FREE_CANCEL_BEFORE` (2 hours) before the slot — free;
- between 2 hours and the reveal — allowed, but credibility drops by 10;
- after the reveal — not allowed in the app.

A cancelled request is never matched again, and the rest of the group goes
back to matching for the freed place.
- *Test:* cancel 3 hours before → `cancelled`, credibility unchanged.
  Cancel 1 hour before → `cancelled`, credibility −10, other members still
  grouped and the seat reopened. Cancel 10 minutes before → refused.

### T12 — Never: a student cannot act on another's request  *(was Lohit)*
A student cannot read, accept, cancel, or change the group of a request that
is not theirs.
- *Test:* a second student's attempt to view, accept, or cancel the first
  student's request is refused and the request is unchanged.

### T13 — Never: the app handles or shows money
The app shows no fare, no per-person cost, and takes no payment. How the
group pays and splits the fare is left to them once they meet.
- *Test:* no request, group, or reveal response contains any fare, price, or
  payment field; there is no payment endpoint.

### T14 — Trust comes from the institute, not from the app alone
A student's name, and the fact that they are a current IITGN member, come
from the institute's own records (through the institute login / INS
integration), not from what the student typed. A student cannot change the
name other riders see at the reveal.
- *Test:* the name shown at the reveal matches the institute record for that
  account; an attempt to set a different display name is ignored or refused.

---

## Future scope (not in this version)

- **Rapido integration** — book the cab for a formed group directly from the
  app once the reveal happens.
- **Blinkit integration** — the same "group nearby people, split the
  delivery" idea applied to orders.
- Carried over from `SPEC.md`: multi-stop routes with shared distance,
  booking as a fixed group of friends, preference filters, in-app chat, a
  natural-language assistant for flexible timing, scooter rental.

---

## Old statements → new

| `SPEC.md` | `spec_10.md` |
| --- | --- |
| Venkat Posting a request | T2 |
| Bhava Ram Outsiders cannot post | T1 |
| Sanjay Matching without choosing | T4 |
| Rohit Nobody matched twice | T5 |
| Hanook Identities hidden until both accept | T9 |
| Suchith Non-overlapping windows | T4 |
| Tarun Different destinations | T4 |
| Koushik Opposite directions | T4 |
| Arjun Contact revealed after accept | T10 |
| Rajeev Cancel own waiting request | T11 |
| Lohit Cannot act on another's request | T12 |
| Arun Never a raw phone number | T10 |

## Status

This is a spec change only. The current code and `tests/test_spec.py` still
implement Venkat–Arun. Statements that need new code: T1 (institute login), T2
(multiple slots), T3, T5 (slot release), T6, T7, T8, T9 (15-minute timing),
T11 (cancel window and credibility), T13 (explicit test), T14.
