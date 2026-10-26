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

Each is one thing the user can do, or one thing that must never happen, so a
test can check it. Four say what must never happen (S2, S4, S5, S11). Every
statement has a test in `tests/test_spec.py` named after it. Quotes are still
missing until we talk to our user — see **Our user** above.

### S1 — Posting a request
An IITGN student can post a trip request (destination, direction, time
window) and immediately sees it listed as `waiting`.
- *Test:* post as an IITGN user, read that user's requests back, expect one
  `waiting` request with the fields sent.

### S2 — Never: outsiders cannot post
A person whose email is not `@iitgn.ac.in` can never create a request.
- *Test:* post with a `gmail.com` identity; expect a refusal and that no
  request was stored.

### S3 — Matching happens without choosing
Two waiting requests with the same destination, same direction, and
overlapping windows are paired with each other, and neither student picked
the other from a list.
- *Test:* store two compatible requests; expect both `matched` and paired to
  each other. There is no endpoint that lists other people's open requests.

### S4 — Never: nobody is matched twice
A request already in a match is never included in another match.
- *Test:* three compatible requests; expect exactly one pair and no request
  id appearing twice.

### S5 — Never: identities hidden until both accept
Neither student can see the other's name or phone until both have accepted.
- *Test:* create a match; before both accept, the match view carries no name
  and no phone. One acceptance is not enough.

### S6 — Non-overlapping windows are not a match
Two same-destination, same-direction requests whose windows do not overlap
are never matched.
- *Test:* two requests with disjoint windows; expect no pair.

### S7 — Different destinations are not a match
Two requests to different places are never matched, however their windows
line up.
- *Test:* airport vs station, same window; expect no pair.

### S8 — Opposite directions are not a match
A request leaving campus is never matched with one returning to campus.
- *Test:* `from_campus` vs `to_campus`, same place and window; expect no pair.

### S9 — Contact is revealed after both accept
Once both students accept, each can see the other's name and phone.
- *Test:* both accept; the match view now carries the partner's name and phone.

### S10 — A student can cancel their own waiting request
A student can cancel a request that has not been matched, and a cancelled
request is never matched.
- *Test:* post then cancel; status is `cancelled`, and it is not paired with
  a later compatible request.

### S11 — Never: a student cannot act on another's request
A student cannot cancel, accept, or read the match of a request that is not
theirs.
- *Test:* a second student's attempt to cancel, accept, or view the first
  student's request is refused, and the request is left unchanged.

## How to run and test

See `README.md`. One command each, standard library only — nothing to install.

## Status

**Frozen, 2 November.** The statements S1–S11 above do not change from here
on. New features (including the 16 November acceptance run) are added as new
statements, S12 onwards, each with its own test. The **Our user** section is
the one exception: it is still to be filled in, and if what the user says
contradicts a statement, we record that in its `Changed:` line.

| Statement | Test class in `tests/test_spec.py` | Web-app test | Green |
|---|---|---|---|
| S1 | `S1_PostAndSeeWaiting` | yes | yes |
| S2 | `S2_NonIITGNCannotPost` | yes | yes |
| S3 | `S3_MatchedWithoutChoosing` | yes | yes |
| S4 | `S4_NeverMatchedTwice` | — | yes |
| S5 | `S5_IdentityHiddenUntilBothAccept` | yes | yes |
| S6 | `S6_NonOverlappingWindowsNotMatched` | — | yes |
| S7 | `S7_DifferentPlacesNotMatched` | — | yes |
| S8 | `S8_OppositeDirectionsNotMatched` | — | yes |
| S9 | `S9_ContactRevealedAfterBothAccept` | — | yes |
| S10 | `S10_CancelOwnWaitingRequest` | yes | yes |
| S11 | `S11_CannotActOnAnothersRequest` | yes | yes |

Eleven statements, a test for each, all passing (25 test methods).

**Making the tests honest (2 November).** Each fix below was checked by
running the new test against the old code and watching it fail:

- The web page sends the email URL-encoded (`@` → `%40`) and the server never
  decoded it, so "Your requests" was always empty in the browser. The S1, S10,
  and S3 web-app tests now go through the real HTTP server.
- Matching sorted request ids as text, so request 10 counted as older than
  request 9. S4 now checks this past nine requests.
- S2 now checks that nothing was stored under *any* owner, and refuses
  lookalike domains such as `x@iitgn.ac.in.evil.com`.
- S3's "no endpoint lists other people's requests" is now tested, not just
  stated. S5 checks both sides and the whole payload, not only a `partner`
  key. S6 checks the one-minute boundary. S11 also covers `accept`.

Known limit, on purpose: the web app takes the student's email from the page
(a stand-in for `@iitgn.ac.in` Google sign-in), so over HTTP S11 holds only
for the email a request claims. Real sign-in is a later feature.
