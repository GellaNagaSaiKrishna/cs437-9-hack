# SPEC — Campus Cab Sharing

**Group 9** · IIT Gandhinagar · CS437 Open Hackathon

One sentence: an IITGN student signs in with their institute Google account,
posts where they are going and one or more time slots they could leave in, and
the system quietly puts them in a cab group with other students going the same
way. Who they are riding with stays hidden until shortly before the ride.

This spec adopts the T1–T14 statements from our second design meeting
(`spec_10.md`), replacing the earlier S1–S25 version, and adds T15 (signing
out). Each statement has a test class in `tests/test_spec.py` whose name starts
with its ID (`T10_NeverRawPhone`).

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

1. **Nothing reveals a raw phone number** (T10). One respondent asked for an
   Uber-style masked number, and three of six said they would not share their
   contact details at all.
2. **Identity stays hidden until 15 minutes before departure, and only once
   everyone has accepted** (T9). The top-cited worry was *"safety / not
   knowing the other passengers"*.
3. **Reliability is tracked** (T7, T8, T11). *"Cancellation/no-show"* was
   named by five of six as a concern, so a credibility score decides who rides
   together and late cancelling costs points.

**Evidence:** `docs/user/survey.csv` (raw export, six rows).

---

## Scope for this version

| In | Out, for now |
| --- | --- |
| "Continue with Google", verified `@iitgn.ac.in` accounts only | Any other identity provider, open sign-up |
| One end of every trip is IITGN — leaving campus or returning to it | Trips between two off-campus places |
| A fixed list of known destinations | Free-form addresses |
| Grouping riders whose stops lie on **one route** from campus, same direction and slot, dropped in order (T26) | Detours: stops on diverging branches never share |
| One or more departure slots per request | Free-form time windows |
| Luggage declared as suitcases and handbags | Oversized or special cargo |
| Credibility score that decides who rides together | Bans, suspensions, appeals |
| Fare estimates and each rider's share, split leg by leg (T19, T26) | Payment of any kind (T13) |

---

## Constants

Our team's starting numbers. They are named constants in the code
(`app/store.py`, `app/matching.py`, `app/credibility.py`) so they can change
without changing a statement.

| Constant | Default |
| --- | --- |
| `REVEAL_BEFORE` | 15 minutes before slot start |
| `FREE_CANCEL_BEFORE` | 2 hours before slot start |
| `BOOKING_LIMITS` | at most 5 rides booked in any 10 minutes, and 10 in any hour (T5) |
| `EDIT_BEFORE` | 5 minutes: a waiting trip can be edited until then (T36) |
| `MAX_SEATS` | 4 riders per cab |
| `MAX_SUITCASES` | 3 per cab |
| `MAX_HANDBAGS` | 4 per cab |
| Starting credibility | 100 (range 0–100, see T21) |
| Late-cancel penalty | −10 |

---

## Statements

Thirty-six statements (T1–T36). Each is one thing a student can do, or one thing that
must never happen, so a test can check it. Eight are "never" statements (T1,
T5, T9, T10, T12, T13, T15, T25).

### T1 — Never: only verified IITGN members can use the app
Signing in is "Continue with Google" against IITGN's Google Workspace, and
there is no other way in. A session is created only when Google confirms a
token that was issued **for this app** (its `aud` is our client ID), for a
**verified** email whose domain is exactly `iitgn.ac.in`, from an account of
the IITGN Workspace (hosted domain `hd` = `iitgn.ac.in`). Any other domain, an
unverified email, a personal Google account using an IITGN address (no `hd`),
a token for another app, a lookalike domain (`iitgn.ac.in.example.com`,
`xiitgn.ac.in`), a typed email, or a missing token never signs in, nothing is
stored for them, and every request endpoint refuses a caller without a
session.
- *Test:* sign-in with a `gmail.com` identity, an unverified `@iitgn.ac.in`
  identity, a missing or wrong `hd`, each lookalike and a missing token is
  refused and no user is stored; through the real server, a token whose `aud`
  is another app's, a token without `hd`, and a `dev:` token (even with
  `DEV_AUTH=1` set) get no session while a good Google token does; posting
  without a session is refused and nothing is stored; every request endpoint
  answers 401 without a session.

### T2 — Post a request with one or more slots
A signed-in student posts a trip: a destination from the known list, a
direction (leaving campus or returning to it), and one or more departure slots
(e.g. 17:30 and 19:30), each in the future. It immediately shows as `waiting`,
with every slot listed. The list can be searched; for a place that is not on
it the student writes where exactly (one line, at most 60 characters) and picks
the nearest listed stop. Matching, fares and check-in use that stop; the exact
place is a note the group can read, never tied to a name before the reveal.
- *Test:* post with two slots; read the student's requests back; expect one
  `waiting` request carrying both slots exactly as sent. A request with no
  slots, a past slot, or an unknown destination is refused. A note is trimmed
  and stored, a blank one counts as none, and one that is too long, not text,
  or more than one line is refused; riders with and without a note at the same
  stop are grouped; co-riders see the note but no address.

### T3 — Declare luggage when posting
Every request states how many suitcases and how many handbags the student is
carrying (zero is allowed). A request without these counts, or with a negative
count, is refused.
- *Test:* post without luggage counts → refused; post with `1 suitcase,
  2 handbags` → stored with those counts.

### T4 — A student may pick a time; never a person
*Amended: it used to say requests are grouped only with the **same**
destination. Riders going somewhere on the way to someone else's stop can
now share that cab and get off (or on) in between, with no detour (T26), so
"same destination" became "on one route".* Requests are grouped only when
their stops lie on one route from campus (one is on the way to the other),
in the same direction, with at least one common slot. A student may see
which departure times to their stop already have someone going that way and
still have room
for their luggage, and choose one of those times; they never see who is going,
never see another student's request, and never pick their co-passengers. The
system still decides who sits in which cab.
- *Test:* two compatible requests → grouped together. A destination on a
  diverging branch, opposite direction, or no common slot → never grouped. There is no endpoint
  that lists other students' requests to a student (the admin routes of T35
  answer only admins). The open-times list carries counts only
  — no name, handle or address — omits the student's own requests, omits full
  cabs, times that have already left (*amended by T34: it used to stop 15
  minutes before*) and times their luggage would not fit; posting
  for a listed time places the student in that group.

### T5 — Never: a student is in two groups at once
A request belongs to at most one group at a time. If a student offered several
slots and is grouped in one of them, their other slots are released and can no
longer be matched. A trip at a time the student already holds is refused
when posting or joining and is left out of their feed. A student may book
(post or join) at most 5 rides in any 10 minutes and 10 in any hour
(`BOOKING_LIMITS`); cancelled bookings count. (*Amended: one student's trips
used to have to be `BUSY_GAP` apart, first 1 hour and then 40 minutes
(#92, #108). That gap is gone, so trips a minute apart are allowed again,
and the booking limits replace it.*)
- *Test:* a request with slots 17:30 and 19:30 is grouped at 17:30; a later
  compatible request at 19:30 is not grouped with it, and no request id
  appears in two groups. A second trip at the same time is refused (posting
  and joining) and not in the feed; one a minute away is fine. A sixth
  booking within 10 minutes and an eleventh within an hour are refused, and
  allowed again once the window has passed; cancelled bookings and joins
  count; another student is not limited by them.

### T6 — A group always fits in one cab
A group never has more riders than `MAX_SEATS`, more suitcases than
`MAX_SUITCASES`, or more handbags than `MAX_HANDBAGS`. A request that would
push a group over any limit goes to another group or keeps waiting.
- *Test:* a group holding 2 suitcases; a new compatible request with
  2 suitcases is not added to it. Five compatible requests with no luggage
  form groups of at most four.

### T7 — Higher-credibility students are grouped together
Each student has a credibility score (starts at 100, see T21). When there are more
compatible requests than fit in one cab, the system fills groups starting from
the highest credibility, so reliable riders end up together.
- *Test:* five compatible requests with credibility 100, 100, 100, 100, 60;
  the four at 100 form one group and the one at 60 is left out of it.

### T8 — Groups can change in the backend until the reveal
Until `REVEAL_BEFORE` (15 minutes) before the slot, the system may rearrange a
group: if a higher-credibility student posts a compatible request later, they
can take a lower-credibility student's place. The displaced request goes back
to `waiting` and is matched again if possible. Because nobody has seen anyone's
identity yet, nobody can tell a swap happened. From 15 minutes before the slot,
a group is fixed: nobody in it is moved or swapped out (*amended by T34: a
late rider may still take a free seat in it*).
- *Test:* a full group with one member at 60; a new compatible request at 100
  arrives 1 hour before the slot → the 60 is moved out and back to `waiting`.
  The same arrival 10 minutes before the slot → the group is unchanged.

### T9 — Never: identities hidden until the last 15 minutes
No group member can see another member's name or contact until the slot
starts within `REVEAL_BEFORE` (15 minutes). Before that, the group view shows
only the destination, slot, number of riders and total luggage. *Amended:
there used to be a second condition, that every member had tapped Accept.
Posting or joining a time already says "I am going then", the co-riders can
change without asking anyone, and one rider who forgot to tap left the whole
cab without names at the moment they needed them, so the Accept step is gone:
a seat counts as accepted from the moment it is taken. Changing your mind is
cancelling (T11).* A student may add their gender in Settings (woman, man,
non-binary, or prefer not to say); it is optional, and a co-rider sees it only
together with the name, under the same rule. No phone number is collected:
the group reaches each other through the relay chat (T10, T16).
- *Test:* everyone in the cab 1 hour before → no names or contacts in the
  view. 15 minutes before, with nobody having tapped anything → revealed to
  everyone in the cab. A rider seated by the final regroup is revealed too. A
  gender given in Settings is absent before the reveal, shown with the name
  after it, and left out when not given; only the offered choices are
  accepted.

### T10 — Never: a raw phone number is shown
At the reveal each member sees the others' names and a masked contact handle
that relays calls or messages. The raw phone number is never shown to another
student, before or after the reveal. A rider gets a new handle in every cab,
so a handle seen beside a name in one ride never identifies them in a later
ride before its own reveal (T9).
- *Test:* after the reveal the view has a name and a masked handle for each
  partner, no phone field, and the stored raw number appears in no response
  body, including every HTTP response.

### T11 — Cancelling only inside the window, and it counts
A student can cancel their own grouped request:
- more than `FREE_CANCEL_BEFORE` (2 hours) before the slot — free;
- from 2 hours before until the ride leaves — allowed, but credibility drops
  by 10 (*amended by T34: inside `REVEAL_BEFORE` it used to be refused*);
- once the ride has left — not allowed.

A request that is still `waiting` (nobody depends on it yet) can always be
cancelled for free. A cancelled request is never matched again, and the rest
of the group goes back to matching for the freed place.
- *Test:* cancel 3 hours before → `cancelled`, credibility unchanged.
  Cancel 1 hour before → `cancelled`, credibility −10, other members still
  grouped and the seat reopened (a waiting compatible request fills it).
  Cancel 10 minutes before → `cancelled`, credibility −10. Cancel at
  departure → refused.

### T12 — Never: a student cannot act on another's request
A student cannot read, accept, cancel, or change the group of a request that
is not theirs.
- *Test:* a second student's attempt to view, accept, or cancel the first
  student's request is refused and the request is unchanged.

### T13 — Never: the app takes payment
*Amended: it used to say the app shows no money at all. Riders asked what
sharing saves them, so the app now shows an estimate (T19), but it still
never handles money.* There is no payment, wallet or checkout anywhere: how
the group pays the driver is left to them once they meet.
- *Test:* no response carries a payment, UPI, wallet or checkout field; there
  is no payment endpoint.

### T14 — Trust comes from the institute, not from the app alone
A student's name, and the fact that they are a current IITGN member, come from
the institute's Google Workspace account, not from what the student typed. A
student cannot change the name other riders see at the reveal.
- *Test:* the name shown at the reveal is the name Google returned for that
  account; sending a different `name` when posting is ignored, and there is no
  endpoint that sets a display name.

### T15 — Never: a signed-out session keeps working
A signed-in student can sign out. From then on, that session is refused by
every endpoint, and the student must sign in with Google again.
- *Test:* sign in, sign out, then call the requests endpoints with the old
  session → 401 each time.

---

### T16 — Members of one cab can message each other
Once a group forms, its members can send short messages to each other and read
the group's messages, so they can agree where and when to meet. A sender is
shown only as their relay handle, never as an address, so this works before the
reveal without telling anyone who the others are. Nobody outside the cab can
read or post, and a rider still waiting has no thread. A rider reads only the
messages written while they were in that cab: one who joins later, or whom
the final regroup (T20) moves into another cab, never reads what was written
to the riders before them.
- *Test:* two grouped riders exchange messages and each sees both, marked as
  theirs or not; the payload contains no email address; a rider in another cab
  is refused on both reading and posting; a waiting rider has no thread; empty,
  whitespace-only, non-string and over-long bodies are refused. A rider who
  joins later sees none of the earlier messages; after the final regroup no
  rider sees a message written in a cab they were not in at the time.

### T17 — Not turning up costs credibility, and riding earns it back
After the cab has left, each member may confirm they took the ride, and may
report a co-rider, by relay handle, as not having turned up. Two hours after
departure the ride is settled once. *Amended after the credibility simulation
(`docs/credibility-simulation.md`):* a member loses 20 points when they did
not check in by GPS (T18) and enough co-riders reported them - two different
reporters, or the one other rider in a cab of two. Tapping "I took this ride"
no longer cancels reports: it cost nothing, so a no-show who always tapped it
never lost points. Each reporter's reports count at most 3 times in 30 days. A
member who confirmed or checked in, and was not penalised, gains 5 (was 10:
with 10 nearly everyone sat at 100). Until a departed ride settles, My trips
reminds a member who has not confirmed or checked in. A ride is never settled
twice, and nothing can be confirmed or reported before the cab leaves.
- *Test:* confirming or reporting before departure, or once the ride has
  settled or its two hours have passed, is refused and changes nothing; reporting
  yourself or a handle outside your cab is refused; settling before the two
  hours is refused; after it, a member who neither confirmed nor was reported
  is unchanged; in a cab of two, one report against a member who did not check
  in costs 20 even if they tapped confirm; in a cab of three, one report is not
  enough and two are; a checked-in member is never penalised; a member who
  confirmed and was not penalised gains 5; a reporter's fourth report in 30
  days does not count; settling again changes nothing; the page reminds an
  unconfirmed rider.

### T18 — A rider checks in by GPS at the pickup point
From 10 minutes before departure until 10 minutes after, a grouped rider can
check in from their phone. It is accepted only within `CHECKIN_RADIUS_M` of the
pickup point: the campus pickup (`CHECKIN_LAT`, `CHECKIN_LNG`) when leaving
campus, the stop when coming back. A check-in counts as confirming the ride
(T17), and a rider who checked in can never be reported as a no-show nor lose
points for one, even if a report came first.
- *Test:* checking in 11 minutes before, or 11 minutes after, is refused; from
  outside the radius it is refused and says how far away you are; a position
  that is not a real one is refused; inside the window and radius it is
  accepted and counts as riding; reporting a checked-in rider is refused; a
  rider reported before checking in still gains 5 at settlement (T17); a waiting
  rider and another student cannot check in.

### T19 — Each trip shows an estimated fare and each rider's share
Every stop has map coordinates. The road distance from campus comes from a
maps service (OSRM); until it answers, or if it cannot be reached, a
straight-line distance × 1.3 stands in, and the estimate says which it is. A
cab's fare is `FARE_BASE` + `FARE_PER_KM` × km, in whole rupees. *Amended:
it used to split every fare equally. Now that riders can be dropped on the
way (T26), the fare is split leg by leg: see T26.* The shares add up to the
fare exactly, and riders with the same stop differ by at most one rupee;
when everyone goes to one stop this is the old equal split. A grouped rider
sees the fare, their share and what they save against riding alone to their
own stop; a waiting rider sees the solo fare and the share in a full cab.
*Amended: each vehicle has its own rate card. A cab is ₹60 + ₹16.5 per km (a city taxi benchmark); an auto is the Gujarat meter fare, ₹25 for the first 1.2 km then ₹20 per km (as reported in June 2026). The rates live in `fares.RATES` and can be overridden by environment variables.*
- *Test:* the split of 403 among 4 is 101, 101, 101, 100; shares always add up
  to the fare; a trip of two shows half the fare each and the saving; with no
  maps answer the source is `estimate`, and after a maps answer it is `maps`
  with that distance; a failing maps service leaves the estimate in place.

### T20 — One final regroup at the freeze, then fixed
Until `REVEAL_BEFORE` (15 minutes) before a departure, groups are provisional
(T7, T8). At that moment the system regroups everyone leaving in the same
direction at that time, once (*amended: it used to regroup each place on its
own; riders to stops on one route can now share (T26), so every stop at that
time regroups together and no cab ever gets stops on diverging branches*): every rider in a cab at that
time and every waiting rider who offered it. First it seats as many riders as
it can, so nobody is left out because of their score while there is room,
and never fewer than were already seated; then it uses as few vehicles as
that allows; then, among those arrangements, similar scores ride together
(the smallest total of highest minus lowest score per cab). *Amended (issues
#90, #28): a greedy fill used to do this and could unseat a rider who had a
seat, or miss the arrangement with the smallest spread. With up to 10 riders
at one time every arrangement is now tried; above that the greedy fill is
used, still never seating fewer than before.* A rider nobody can sit with
stays unmatched. A rider still
at that time keeps their acceptance (they accepted the time, not the people,
T4); one whose co-riders changed sees "Your group changed". A cab keeps its
message thread with the group that shares most of its riders. After this the
group never changes (T8).
- *Test:* four at 100 and one at 60, where the 60 was pushed back to waiting
  earlier, are all seated at the freeze in cabs of three and two. Eight
  riders posted in mixed order end up as the four highest together and the
  four lowest together. The regroup runs once: a later score change moves
  nobody. A rider whose co-riders changed gets a notice and keeps their
  acceptance; a lone rider stays waiting. Five riders seated in two cabs
  stay seated at the freeze; for random small sets the regroup seats as many
  people as an exhaustive search finds and never fewer than were seated.

### T21 — Everyone starts at 100, and old mistakes fade
*Amended (Nov 2026): the start was 70.* A new student starts at 100
(`credibility.START`), the maximum: everyone is trusted until they cancel
late or don't turn up. Nothing rises above 100, so a ride's +5 (T17) only
earns back points lost to a mistake, and a newcomer and a rider with a clean
record both show 100. A score below the start recovers on its own: the gap
halves every 30 days (`FADE_HALF_LIFE_DAYS`), in whole points, and each
recovery is recorded in the score history as "Old mistakes fading", so the
start plus every recorded change is still the score; nothing fades past the
start. Scores kept on the old scale are moved once, by +30 and at most to
100 (`Store.rescale_once`), with any cut by the cap recorded as "rescaled".
- *Test:* a new student is at 100; 20 below the start, after 30 days the
  score is 10 back, recorded as `fading`; after a further long wait it
  reaches 100 and stops; a ride at 100 stays 100; the history still adds up
  to the score; old-scale scores 70, 50 and 85 become 100, 80 and 100, once.

### T22 — A rider says the vehicle and how many people are travelling
A request names a vehicle, **cab** (up to 4 people, 3 suitcases, 4 handbags) or
**auto** (up to 3 people, 1 suitcase, 3 handbags), and how many people travel
on it, the poster included (default 1, so a rider with a friend says 2).
Requests are grouped only with requests for the same vehicle, and a group's
**people**, not its requests, never exceed the vehicle's seats. A party must
leave at least one seat to share. The limits are `VEHICLES` in
`app/matching.py`. The fare (T19) is split among people, so a rider with a
friend pays two shares, and the final regroup (T20) obeys the same limits.
- *Test:* a cab and an auto at the same place and time are not grouped; two
  parties of 2 fill one cab and a fifth person waits; a party of 3 and a party
  of 2 are not grouped in a cab; an auto takes 3 people and 1 suitcase; a party
  of 0 or of the whole vehicle, a fraction, an unknown vehicle, and luggage
  over the vehicle's limit are refused; open times and joining count people
  and match the vehicle; a party of 2 pays two of three shares and the shares
  add up to the fare; the regroup at the freeze never mixes vehicles.

### T23 — Past trips can be cleared, and every cancel asks first
A student can clear their finished trips from My trips: requests whose every
time passed with nobody to share, and rides whose cab has left and been
settled. A ride that has left but is not yet settled stays, so the rider can
still confirm it or report a no-show (T17). Clearing never touches upcoming or
waiting trips, another student's trips, the score, or its history. Every
cancel asks for confirmation first, saying whether it is free or costs
credibility (T11), so a stray tap never cancels a trip.
- *Test:* after a settled ride and an expired request, clearing hides both and
  they stay hidden; an unsettled ride is kept and can still be confirmed;
  upcoming and waiting trips are kept; the score and its history are
  unchanged and another student's past is untouched; `POST /history/clear`
  needs a session; the page has a Clear button and confirms every cancel.

### T24 — The front page shows every ride a student can join
The first thing a signed-in student sees is a feed of every ride they could
join right now: every destination, both directions, cab and auto, soonest
first. Each shows the place, time, vehicle, how many are going, the seats
left and the fare share one more person would pay. It uses the same rules as
joining a time (T4), so a ride is listed only if it has not left yet (T34)
and has room, and the student's own trips and times they already hold
are left out (T5). Like T4 it shows counts, never who is going (T9). Joining
from the feed asks for luggage and party size and then joins that time.
*Amended: a student waiting alone who offered several times is one ride in the feed, listing those times, not one ride per time; whoever joins picks the time. A cab already grouped has one time.*
- *Test:* rides to two places in both directions are listed soonest first;
  a full cab, a ride that has left and the student's own trip are
  not listed; a time the student already holds is not listed; an auto ride
  is listed as an auto; the feed carries no name, email or handle; joining a
  listed ride groups the student into it; the endpoint needs a session.

### T26 — Riders going the same way share, dropped in order, paying per leg
Every trip has campus at one end, and the known places form a route tree
rooted at campus (`app/places.py`: each stop's parent is the stop before it).
Two requests can share a vehicle only if one's stop is on the other's path
from campus: zero detour, so stops on diverging branches (Kudasan and the
airport part at Rakshashakti) never share. A group's stops all lie on one
path, and the cab's final stop is the farthest of them; it moves out when a
farther rider joins and back when that rider leaves. Leaving campus the cab
drives campus → nearest stop → … → final stop, dropping riders in that order;
coming back it picks up the farthest rider first and ends at campus, and
each rider checks in at their own stop (T18). Placing, joining, refilling
and the final regroup at the freeze (T20, which now regroups every stop at
one time and direction together) all use the one seating rule
(`Trip.refusal` with `matching.fits`), so no group ever breaks this.

The fare is split **per leg**: each leg costs `FARE_PER_KM` × its road km,
and the flag-down `FARE_BASE` belongs to the campus leg, which everyone
rides. Each person aboard a leg pays an equal part of it, so a rider dropped
early pays nothing for the legs after their stop. The exact parts are scaled
to the whole-rupee fare and rounded by largest remainder, earlier seats first
on a tie, so the shares add up to the fare exactly. The leg from campus uses
the campus road distance (the one a rider alone pays for); a stop-to-stop leg
uses the maps service's road distance between those two stops, cached like
campus distances, or a straight-line × 1.3 estimate until it answers. It is
not worked out as the difference of two campus distances, because the
shortest road to the farther stop need not pass the nearer one and the
difference can come out short or negative. Each rider sees the stops in
order with their own marked, each leg with its people aboard and their part,
their share, and their saving against riding alone to their stop. The front
page and the open times list rides the student could join on the way, with
the ride's stops and the student's share, and still never who (T9).
A feed ride also lists the stops its road passes that nobody has picked (leaving campus for the airport it passes Dholakuva metro and Rakshashakti), so a student going part of the way sees it, and the join sheet lets them choose where to get off and shows that stop's price.
- *Test:* on-path stops share in either order and diverging branches never
  do, in the matcher and in `Trip.refusal`; three riders to Rakshashakti,
  Kudasan and Sargasan ride in one cab whose final stop is Sargasan, and an
  airport rider does not join; the stops come in drop order leaving campus
  and in pick-up order coming back; the final stop moves out when a farther
  rider joins and back when they cancel; per-leg shares add up to the fare,
  an earlier stop pays less, a longer last leg costs the earlier riders
  nothing, and one stop is the equal split; each rider's saving is against
  their own solo fare; legs use cached road distances; the regroup at the
  freeze never puts diverging stops in one cab; the feed lists a ride that
  passes or can be extended to the student's stop but not one on another
  branch, and joining it seats them; no name, address or handle appears;
  coming back each rider checks in at their own stop.

### T25 — Never: a student shares a cab with someone they blocked
In Settings a student can block an IITGN email address (one that has not
signed up yet too) and unblock it later. From then on the two never share a
cab, whoever blocked whom: not when posting, joining a time, filling a freed
seat, being displaced (T8) or in the final regroup (T20). *Amended (issue
#88): rides with the blocked student used to vanish from the blocker's feed
and open times, so blocking and unblocking a classmate showed which ride was
theirs. Now a student's own blocks never change what they see; joining such a
ride posts for that time and the seating rule places them elsewhere or keeps
them waiting. Rides that include the blocker still do not appear in the
blocked student's feed or open times, since that student never chose the
block.* If the two already share a
cab that is not yet fixed, the student who blocked is moved out and placed
again, free; once fixed (T8) the group no longer changes. A student sees
only the list they made, never who blocked them, and the blocked student is
told nothing.
- *Test:* after A blocks B, A and B posting the same time end up in
  different cabs, in either order, and B blocking A works the same; a freed
  seat is not refilled with a blocked student; the final regroup never
  seats them together; A's feed, open times and join answers are identical
  before, during and after A blocks B; A joining B's ride is never seated
  with B; a ride with A is not in B's feed; blocking someone already in your cab moves you
  out for free; unblocking lets them ride together again; your own address,
  a non-IITGN address and nonsense are refused; the list shows only your
  own blocks; the endpoints need a session.

### T27 — Long lists come a page at a time
With thousands of riders, the lists
that keep growing are sent in pages: the front-page feed (T24, 50 rides
unless `limit` asks for fewer or more, at most 200), past trips in My trips
(20, at most 100), a cab's chat (the latest 50, at most 200) and the list of
one's own requests (20, at most 100). Each page carries a cursor for the
next one (`next`, `past_next`, `older`), passed back as `after`,
`past_before` or `before`; the last page's cursor is empty. A cursor names
the last item shown, not a position, so a ride filling up or going between
two pages never makes the feed skip or repeat one, and following the cursors
gives exactly the whole list in its usual order. The page shows "Show more
rides" (and loads more as you scroll to it), "Show older trips" and "Load
older messages". A page size that is not a whole number of at least one,
or a cursor the server did not make, is refused.
- *Test:* the feed's pages add up to the whole feed for any page size,
  including rides weeks apart; the default page and the cap; a ride on the
  first page going away does not shift the second page; past trips come
  newest first a page at a time; a chat shows its latest messages and loads
  older ones; the same over HTTP, with bad sizes and cursors refused; the page
  has the three buttons.

### T28 — Nothing a client sends is unbounded
A request body larger than `MAX_BODY` (64 KB) is refused with 413 without
being read, and a `Content-Length` that is not a number with 400; nothing
the app takes comes near that size (a Google token is about 2 KB). A
connection that sends nothing, or never finishes its request, is dropped
after `REQUEST_TIMEOUT` (30 seconds), since each one holds a server thread.
A trip offers at most `MAX_SLOTS` (12) times.
- *Test:* a body claiming a gigabyte gets 413 and stores nothing; a
  nonsense length gets 400; a body just under the limit is read and
  answered; a half-sent request is hung up on after the timeout; 13 times
  are refused and 12 are accepted.

### T29 — A student is told what happens to their rides
A notification centre (the bell) lists, newest first and in pages: being
grouped; someone joining or leaving your ride; your group changing (moved,
back to waiting, final regroup); new group messages; a co-rider checking in;
reminders (leaving in about an hour, names are in at 15 minutes, check-in
open at 10, and after the ride two reminders to confirm or check in before it
settles; "leaving in about an hour" only from 60 minutes before); a request whose times all passed with nobody; and the ride settling,
with the score change. Each time-based reminder is sent once, only inside its
own window, so a quiet spell never floods anyone with stale ones. Like the
rest of the app, a notification never names a co-rider or shows an address
(T9, T10): it says "a rider", and a message shows the sender's relay handle.
A student can switch each kind (group changes, messages, check-ins,
reminders, score) on or off and mark notifications read. While the app is
open, new ones can also pop up as phone notifications if the student allows
it.
- *Test:* joining notifies the joiner and the riders already there; a
  message notifies the others but not the sender, by handle; a check-in
  notifies co-riders; a cancel tells those left; each reminder is sent once
  in its window and not after it; settling reports the score change; a
  switched-off kind is not sent; marking read lowers the unread count;
  nothing names anyone or shows an email; the endpoints need a session.

### T30 — Riders can enter what Ola or Uber shows, and fares follow real prices
When posting, joining, or later on the trip's Fare tab, a rider may enter the
price Ola or Uber shows for their trip; it is optional. A quote must be whole
rupees and not wildly off the rate card (between 0.3x and 4x), which would be
a typo. Prices then follow, in this order:
1. **A quote in this ride:** a quote from a rider going to the ride's last
   stop is the whole vehicle's price (it drives there anyway), measured
   against the route the cab actually drives, so the fare is that quote;
   everyone pays their stretch of it (T26). Without one, the rate card is
   scaled by the median of the ride's quotes, each compared with the rate
   card for that rider's own trip (short trips cost more per km on Ola/Uber,
   which is why they only guide). A waiting request uses its own quote.
   Shares and per-leg parts (T26) scale with it and still add up exactly.
2. **Recent quotes from everyone:** with quotes from at least three
   students for that vehicle in the last 30 days (each student's latest
   quote only, and never one on a cancelled trip), every other estimate (the feed, waiting
   requests, the place list) is scaled by their median, so the app learns
   real prices.
3. **Otherwise** the rate card (T19).
The scale is kept between 0.5x and 2.5x. Each fare says where its price came
from. The app still never takes payment (T13).
- *Test:* a rider's quote sets their ride's fare and the shares add up; with
  no quote the rate card is used; three recent quotes adjust other riders'
  estimates and two do not; three quotes from one student, or on cancelled
  trips, leave everyone else on the rate card; one odd quote among several moves the median
  little; a blank quote is fine, while a non-number, a fraction, or a price
  far off the rate card is refused; a quote can be added later.

### T31 — Changes reach the page as they happen
*Switched off on the deployed app (hotfix #85): holding a connection open per
open app froze the whole site on Azure. `/events` answers 404 unless the
server runs with `LIVE_EVENTS=1`, and the page polls instead. What follows
describes the feature when it is switched on; its tests set `LIVE_EVENTS=1`.*
While the app is open it keeps one live connection (`GET /events`, opened
with a one-time ticket from `POST /events/ticket`, so the session never
appears in a URL). The moment something changes for a student - a message,
someone joining or leaving, a fare or price change, a check-in, a regroup, a
settlement, a notification - or the feed changes, the server tells the page,
which reloads just that; nobody has to refresh. A change is announced only
after it is committed, so the page never re-reads old data. The connection
sends a heartbeat every 15 seconds and is renewed every 30 minutes; if it
drops, the page reconnects and still polls slowly meanwhile. A ticket works
once, for a minute, and only for its own student.
- *Test:* by default `/events` and `/events/ticket` answer 404 and the page
  still refreshes by polling. With `LIVE_EVENTS=1`: a co-rider's message wakes
  the waiting connection with "mine"; a
  new ride elsewhere wakes it with "feed"; nothing wakes it before the write
  commits; over HTTP a ticket needs a session, works once, and the stream
  sends a change event when a co-rider writes.

### T32 — The app keeps answering when the database is slow
One stuck database call must never freeze the whole app. A request waits at
most `DB_LOCK_WAIT` (20 s) for the database and is then answered 503 "try
again", with nothing half-written. Postgres connections give up connecting
after 10 s, use TCP keepalives so a link dropped by the network is noticed in
under a minute, cap each statement at `DB_STATEMENT_TIMEOUT_MS` (15 s), and a
broken connection is replaced instead of failing every later write. The server
serves at most `MAX_THREADS` connections at once and at most `MAX_LIVE` live
streams (T31); one more is answered 503 straight away, and the page backs off
its live reconnects from 3 s to a minute. Start-up jobs (the go-live wipe, road
distances) run beside the server, never before its first answer. `GET /health`
answers without a session and without waiting for the database, saying how long
the database has been busy and whether the database survives a deploy (a SQLite
file inside the app folder does not; on Azure without `DATABASE_URL` the file is
kept in `/home/data`). The page is sent gzip-compressed with an ETag, so a
reload costs a 304.
- *Test:* while another thread holds the database, a post is answered 503 within
  seconds and stores nothing, and succeeds once it is free; `/health` answers
  meanwhile with no email in it; a SQLite file under `wwwroot` is flagged and the
  Azure default is in `/home/data`; a stuck start-up job does not delay
  `/config`; with one thread taken, the next request gets 503 at once and the
  server recovers; with no live slots `/events` is 503 and the page backs off;
  the page comes gzip-compressed and a matching ETag gets 304; Postgres
  connections carry a connect timeout and keepalives.

### T33 — Find a place by name, and see where rides are going on a map
The list of stops stays fixed, since matching, fares and check-in depend on it.
Step 1 shows a map of the stops drawn from their coordinates (no map service and
no key), with a pin on each stop. A pin's number is how many rides the student
could join there: the same rides as the front page (T24), so their own ride and
rides with someone who blocked them (T25, as amended for #88) are not counted, and only counts are
shown, never who (T9). Choosing a pin picks that stop. Under "Not on the list?",
typing at least 3 letters searches OpenStreetMap through Photon, via our server
only, limited to Gujarat, cached for a day and at most one lookup every half
second (the public Nominatim server is not used: its rules forbid search as you
type). Each result suggests its nearest listed stop, which the student can
change. What students write there is logged with the stop they picked and no
email, and `tools/other_places.py` lists the most asked-for places of the week,
so common ones can be added as stops.
- *Test:* results outside Gujarat and repeats are dropped and each carries its
  nearest stop; the same search, in any case or spacing, is answered from the
  cache; a second lookup within half a second is "busy" and a failure is not
  cached; too short, too long, non-text and `GEOCODE=off` never reach Photon;
  `/geocode` and `/ride-map` need a session; notes are logged and grouped
  without any email, last week only; the map pins a joinable ride's stop,
  leaves out the student's own ride and the ride of someone who blocked them,
  and shows no email;
  the page searches only through our server and credits OpenStreetMap.

*T21, amended:* `/me` shows the score after old mistakes have faded, the same
number as the credibility details beside it (it used to lag one load behind).
The fade is timed from the last change that cost or earned points, from the
score it left: free actions (cancelling a waiting trip, cancelling early) and
the fading itself no longer restart it. Before, a student below the start who
kept using the app never recovered, while one who stayed away did. *Test:*
posting and cancelling a waiting trip every 3 days for 90 days fades exactly as
staying away does (60 → 68); reading the score daily for 60 days gives 67 and
the history still adds up; a new late cancel starts the fade again from its
own score.

### T34 — A ride can be booked until it leaves
A student can post a trip, or join a listed time, at any moment before it
leaves; there is no longer a 20-minute minimum. Late booking never breaks
T8 or T20: inside the last `REVEAL_BEFORE` (15 minutes) nobody already
seated is moved or swapped out, so a late rider only takes a free seat in a
cab or rides with others still waiting at that time, and sees their
co-riders' names at once (T9). What keeps late booking honest is T11:
cancelling within `FREE_CANCEL_BEFORE` (2 hours) of leaving, including the
last 15 minutes, costs 10 credibility. Once a ride has left, nobody can
post for it, join it or cancel it.
- *Test:* posting 10 minutes before is accepted. A rider joining 10 minutes
  before takes the free seat in a cab of two and is revealed. Two riders
  posting 5 minutes before ride together. A rider at 100 arriving 10 minutes
  before a full cab with a member at 60 stays waiting and the cab is
  unchanged. Cancelling 2 minutes before is `cancelled` and costs 10.
  Posting or joining at the moment of departure is refused.

### T35 — Admins see every user and every ride
An admin is an IITGN account on the admin list. A new database starts with
one admin, `FIRST_ADMIN` (gella.saikrishna@iitgn.ac.in); after that only an
admin changes the list, in Settings. An admin can see every account (email,
name, credibility, rides booked and ridden, whether an admin) and every ride
anyone has booked (who, where, when, its state and cab), a page at a time
(T27), and can make any `@iitgn.ac.in` address an admin or remove an admin,
themselves included, but never the last one. Nobody else can reach any of
this: the admin routes answer 403 to a student and 401 without a session.
Admin lists never carry a phone number or relay handle (T10), and signing
out clears them from the page (T15). Choosing a student shows their history:
every ride they booked, newest first, with where and when, what happened
(waiting, grouped, checked in, rode, cancelled), who else was in that cab,
and the credibility changes that ride caused; then any changes tied to no
ride (old mistakes fading, or entries from before rides were recorded).
It also shows whom the student blocked and who blocked them, how often
they checked in and cancelled late, and in each ride whom they reported
as a no-show and who reported them, by name and email (reports are kept
by relay handle, which is never shown).
- *Test:* a new database has exactly the first admin. A student gets 403 on
  every admin route and their `/me` says `admin: false`. An admin sees both
  students and both rides with name, place and time, and neither list holds
  a phone number or handle. An admin adds a second admin (a non-IITGN
  address is refused); the second removes the first, who then gets 403; the
  last admin cannot be removed. A removed first admin is not added back
  when the server restarts. Both lists page correctly. A student's history
  shows a ride they took with its partner and +5, and a ride they cancelled
  late with its partner and −10; another student gets 403 on it. With A
  blocking D and C blocking A, and A and B reporting each other, A's
  history lists D as blocked, C as blocking them, and B both ways, with
  no handle in it.

### T36 — A waiting trip can be edited until 5 minutes before it leaves
While nobody is riding with a student yet (the trip is `waiting`), they can
change it: where, the direction, the times, luggage, vehicle and people.
Editing is allowed until `EDIT_BEFORE` (5 minutes) before the trip's
earliest time. Every field is checked as when posting (T2, T3, T22, T28); a
time the student already holds on another trip is refused (T5). Editing is
not a new booking, so the booking limits don't count it. The edited trip is
placed again, so it may be grouped at once. Once grouped, it can't be
edited: cancel it (T11) and post again.
- *Test:* a waiting trip's place, times and luggage change in place (still
  one request). Editing it to match another rider groups it at once. A
  grouped trip, a cancelled trip and another student's trip are refused
  (the last with 403 over HTTP). 6 minutes before it's allowed; 4 minutes
  before it's refused. Bad values change nothing. The sixth action in 10
  minutes is allowed when it's an edit.

## Future scope (not in this version)

- **Rapido integration** — book the cab for a formed group directly from the
  app once the reveal happens.
- **Blinkit integration** — the same "group nearby people, split the
  delivery" idea applied to orders.
- Detours off one route, booking as a fixed group of friends, preference filters, a
  natural-language assistant for flexible timing, scooter rental.

---

## Open decisions

1. **Masked contact relay.** Settled by T16: messages are relayed in the app,
   addressed by handle. Phone calls are still not relayed.
2. **Statement history.** S1–S25 (the previous version) are in git history;
   `spec_10.md` is the design record T1–T14 came from.
