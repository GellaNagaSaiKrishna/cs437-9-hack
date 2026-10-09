# SPEC — Campus Cab Sharing

**Group 9** · IIT Gandhinagar · CS437 Open Hackathon

One sentence: an IITGN student posts where and roughly when they are
travelling, and the system quietly pairs them with one other student going
the same way so they can share a cab.

---

## Our user

> **This section is not finished, and it is the one thing in this document
> nobody else can write for us.** Class 15 asks for a named person, a date, a
> direct quote, and evidence in `docs/user/`. What we have so far is our own
> design meeting — us talking to each other, which is not the same thing.
> Whoever speaks to our user first should replace this block.

**Who:** _name, role, and how we know them — one person we can actually talk
to this week, not "IITGN students"_

**When/how:** _date; in person, call or chat; who from the group was there_

**They said:** _two or three things in their own words_

**Changed:** _one thing in this spec that changed because of what they said_

**Evidence:** `docs/user/` — a photo, a screenshot of the chat, or notes they
agreed to

**Questions to ask, from our meeting.** We argued about these without an
answer, so they go to the user rather than being decided by us:

1. The last time you shared a cab off campus, how did you find the other
   person?
2. Would you take a cab that goes a few kilometres out of your way to save
   money, or pay more to go direct? How far is too far?
3. If the system paired you with someone you do not know, what would you want
   to know about them before agreeing?
4. Has a shared plan ever fallen through on you, and what happened?

---

## Scope for the first version

From our design meeting. We deliberately cut almost everything:

| In | Out, for now |
| --- | --- |
| One end of the trip is always IITGN — either leaving campus or returning to it | Trips between two off-campus places |
| Exactly two parties matched together | Three or more sharing one cab |
| Same destination, overlapping time window | Multi-stop routes, detour tolerance, Google Maps distance |
| System assigns the match; nobody browses a list | Choosing your own co-passenger |
| Sign-in restricted to `@iitgn.ac.in` | Open sign-up |
| Assume nobody cancels and the cab arrives | No-shows, cancellations, re-matching |
| We do not handle money at all | Fare estimates, splitting, who pays |

Deferred on purpose, with somewhere to grow (for 16 November): multi-stop
matching with shared distance and proportional cost, booking as a fixed pair
of friends, preference filters, an in-app chat, a natural-language assistant
for flexible timing, and renting out scooters.

---

## Statements

Each statement is one thing the user can do, or one thing that must never
happen. Under each: what a test would do and what it would look for, and
which decision it comes from. **Quotes are missing until we talk to our
user** — flagged, not invented.

### S1 — Posting a request

A student signed in with an `@iitgn.ac.in` account can post a trip request
giving a destination and a departure time window, and immediately sees it
listed as `waiting`.

- **A test would** create a request as a signed-in IITGN user, then read that
  user's requests back, and look for exactly one request with the destination
  and window it sent and status `waiting`.
- **From:** the meeting's core loop — "people can post requests".
- **Quote:** _needed._

### S2 — Never: outsiders cannot post

A person whose email is not `@iitgn.ac.in` can never create a trip request.

- **A test would** attempt to create a request with a `gmail.com` identity,
  and look for a refusal *and* that no request was stored. A refused request
  that still writes a row is a failure.
- **From:** "log in with IITGN so no one else can log in."
- **Quote:** _needed — ask whether sharing with a stranger from campus feels
  different from a stranger off campus._

### S3 — Matching happens without choosing

When two waiting requests have the same destination and their time windows
overlap, the system pairs those two requests with each other, and neither
student had to pick the other from a list.

- **A test would** store two requests with the same destination and
  overlapping windows, run the matcher, and look for both requests being
  `matched` and each pointing at the other. It would also check that no
  endpoint exists that lists other people's open requests.
- **From:** "all the requests will be anonymous. No one will get to choose
  from a list. The software will automatically assign if something matches."
- **Quote:** _needed._

### S4 — Never: nobody is matched twice

A request that is already matched is never included in another match.

- **A test would** store three requests that all overlap and share a
  destination, run the matcher, and look for exactly one pair plus one
  request still `waiting` — and that no request id appears in two matches.
- **From:** the three-people problem we spent most of the meeting on: "A and
  B got paired and C had to go alone." We are not solving the fairness of
  *which* two get paired yet, but double-booking one person is a correctness
  bug, not a preference.
- **Quote:** _needed._

### S5 — Never: identities stay hidden until both agree

Neither student can see the other's name or phone number until both have
accepted the match.

- **A test would** create a match, and before both acceptances read the match
  as each student, looking for no name and no phone number anywhere in the
  response. Then accept as both and look for the contact details appearing.
- **From:** "no one knows until they are matched with someone and they
  agree", and the meeting's own worry — "ultimately we need to shed off the
  privacy, right? When they meet and they go together."
- **Quote:** _needed — this is the one most likely to change once a real
  person answers question 3 above._

### S6 — A window that does not overlap is not a match

Two requests to the same destination whose time windows do not overlap are
never matched to each other.

- **A test would** store two same-destination requests with windows that do
  not touch, run the matcher, and look for both still `waiting`.
- **From:** the meeting's unresolved worry that "people do write 6 PM, but
  then the cab does not arrive at 6 PM". We cannot model cab delay yet, so
  for now the window is taken at face value.
- **Quote:** _needed._

---

## How to run and test

See `README.md`. One command each, no dependencies to install.

## Status

| Statement | Test exists | Passing |
| --- | --- | --- |
| S1 | no | — |
| S2 | no | — |
| S3 | **yes** | **no** — matcher not written yet |
| S4 | no | — |
| S5 | no | — |
| S6 | no | — |

Friday 9 October asks for one test, running and failing. That is S3.
