# SPEC — Campus Cab Sharing

**Group 9** · IIT Gandhinagar · CS437 Open Hackathon

One sentence: an IITGN student posts where and roughly when they are
travelling, and the system quietly pairs them with one other student going
the same way so they can share a cab.

---

## Our user

**Who:** Six IITGN campus residents, surveyed through a short Google Form. Not
a single named interview - a small survey - so these are responses, not one
person's story. Still real user input rather than us guessing, which is what
was missing before.

**When/how:** 5-6 October 2026, Google Form, responses in
`docs/user/survey.csv`. Six responses.

**They said** (verbatim from the form):

> "If it was made anonymous until travel, and with a contact mechanism that
> didn't reveal number (like a mask number used by Uber), it would be good."

> Biggest concerns, across responses: *"Safety"*, *"Not knowing the other
> passengers"*, *"Timing mismatch"*, *"Cancellation/no-show"*.

> How they find a co-passenger today: *"Ask people personally"*,
> *"Friends/classmates"*, *"Travel alone"*.

**What changed because of it:**

1. **Masked contact, not a phone number.** One respondent asked explicitly
   for anonymity until travel and an Uber-style masked number. Three of six
   said they would *not* be comfortable sharing their contact details. So
   revealing the raw phone (Arjun as written) is wrong - the reveal should be a
   masked channel. This is now a known gap, recorded as Arun below.
2. **No-show handling is a real need, not a corner case.** "Cancellation/
   no-show" was among the top concerns in five of six responses. We had
   deferred it to "assume nobody cancels"; the data says it belongs in scope,
   tracked as a future statement.
3. **Cost-per-person matters to users.** "Estimated cost per person" was
   picked as important information by five of six. Fare splitting, which we
   deferred, is a user priority, not a nice-to-have.

The anonymous-matching design (Sanjay) and hiding identity until both agree (Hanook)
are directly supported by the responses, so those stay.

**Evidence:** `docs/user/survey.csv` - the six raw responses.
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
test can check it. Four say what must never happen (Bhava Ram, Rohit, Hanook, Lohit). Every
statement has a test in `tests/test_spec.py` named after it. Quotes are still
missing until we talk to our user — see **Our user** above.

### Venkat — Posting a request
An IITGN student can post a trip request (destination, direction, time
window) and immediately sees it listed as `waiting`.
- *Test:* post as an IITGN user, read that user's requests back, expect one
  `waiting` request with the fields sent.

### Bhava Ram — Never: outsiders cannot post
A person whose email is not `@iitgn.ac.in` can never create a request.
- *Test:* post with a `gmail.com` identity; expect a refusal and that no
  request was stored.

### Sanjay — Matching happens without choosing
Two waiting requests with the same destination, same direction, and
overlapping windows are paired with each other, and neither student picked
the other from a list.
- *Test:* store two compatible requests; expect both `matched` and paired to
  each other. There is no endpoint that lists other people's open requests.

### Rohit — Never: nobody is matched twice
A request already in a match is never included in another match.
- *Test:* three compatible requests; expect exactly one pair and no request
  id appearing twice.

### Hanook — Never: identities hidden until both accept
Neither student can see the other's name or phone until both have accepted.
- *Test:* create a match; before both accept, the match view carries no name
  and no phone. One acceptance is not enough.

### Suchith — Non-overlapping windows are not a match
Two same-destination, same-direction requests whose windows do not overlap
are never matched.
- *Test:* two requests with disjoint windows; expect no pair.

### Tarun — Different destinations are not a match
Two requests to different places are never matched, however their windows
line up.
- *Test:* airport vs station, same window; expect no pair.

### Koushik — Opposite directions are not a match
A request leaving campus is never matched with one returning to campus.
- *Test:* `from_campus` vs `to_campus`, same place and window; expect no pair.

### Arjun — Contact is revealed after both accept
Once both students accept, each can see the other's name and a contact handle.
- *Test:* both accept; the match view now carries the partner's name and a
  contact handle (masked, see Arun), and never the raw number.

### Rajeev — A student can cancel their own waiting request
A student can cancel a request that has not been matched, and a cancelled
request is never matched.
- *Test:* post then cancel; status is `cancelled`, and it is not paired with
  a later compatible request.

### Lohit — Never: a student cannot act on another's request
A student cannot cancel, accept, or read the match of a request that is not
theirs.
- *Test:* a second student's attempt to cancel, accept, or view the first
  student's request is refused, and the request is left unchanged.

### Arun — Never: a raw phone number is exposed to a co-passenger

Even after both accept, the other student is never shown a raw phone number;
contact goes through a masked channel. (From the survey: an explicit request
for an Uber-style mask, and half of respondents unwilling to share their
number.)
- *Test:* after both accept, the partner view exposes a masked contact handle
  but no raw phone-number field, and the full number never appears.

## How to run and test

See `README.md`. One command each, standard library only — nothing to install.

## Status

| Statement | Test class in `tests/test_spec.py` | Web-app test | Green |
|---|---|---|---|
| Venkat | `S1_PostAndSeeWaiting` | yes | yes |
| Bhava Ram | `S2_NonIITGNCannotPost` | yes | yes |
| Sanjay | `S3_MatchedWithoutChoosing` | yes | yes |
| Rohit | `S4_NeverMatchedTwice` | — | yes |
| Hanook | `S5_IdentityHiddenUntilBothAccept` | yes | yes |
| Suchith | `S6_NonOverlappingWindowsNotMatched` | — | yes |
| Tarun | `S7_DifferentPlacesNotMatched` | — | yes |
| Koushik | `S8_OppositeDirectionsNotMatched` | — | yes |
| Arjun | `S9_ContactRevealedAfterBothAccept` | — | yes |
| Rajeev | `S10_CancelOwnWaitingRequest` | yes | yes |
| Lohit | `S11_CannotActOnAnothersRequest` | yes | yes |
| Arun | `S12_NeverRawPhone` | — | yes |

Twelve statements, a test for each, all passing. Arun (masked contact) was
added from the user survey: the reveal now returns a relay handle, never the
raw phone number.
