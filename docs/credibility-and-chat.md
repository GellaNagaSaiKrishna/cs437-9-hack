# Credibility score and group chat

A short guide for riders and for anyone working on the app. The exact rules
are in [`SPEC.md`](../SPEC.md) (T7, T8, T11, T16, T17); the numbers live in
[`app/credibility.py`](../app/credibility.py).

---

## Credibility score

### What it is

Every student has a **credibility score** between **0 and 100**. Everyone
starts at **70**, in the middle, so a good record can rise above a
newcomer's. It is a measure of how reliably you turn up for rides you
signed up for. The app shows an estimated fare but never takes money.

### What changes it

| What happened | Change |
| --- | --- |
| You cancel a trip that has **no group yet** | no change |
| You cancel **more than 2 hours** before departure | no change |
| You cancel **within 2 hours** of departure, right up until it leaves | **−10** |
| You try to cancel **after the ride has left** | not allowed in the app |
| You **took the ride** (pressed *I took this ride*, or checked in at the pickup by GPS) and were not penalised | **+5** |
| You **checked in at the pickup** by GPS | **+5**, and nobody can report you |
| You **did not check in**, and **co-riders reported** you as not turning up: the one other rider in a cab of two, or **two different riders** in a cab of three or four | **−20** |
| Anything else (for example you forgot to confirm, but nobody reported you) | no change |

A tap on *I took this ride* does **not** protect you from reports: it costs
nothing to tap, so someone who never came could tap it every time. Only a
GPS check-in does. Each student's reports count at most **3 times in 30
days**, so one person cannot drag down everyone they ride with.

The score never goes below 0 or above 100.

**Old mistakes fade.** If your score is below 70, half the gap comes back
on its own every 30 days. It shows in your history as *Old mistakes
fading*. A score at or above 70 does not fade.

**Where to see it:** tap your initial (top right). The account sheet shows the
same table with your own counts, and **Your history** lists every change with
its reason, including free cancels, so you can always see why your score is
what it is. The numbers there come from the server, so they always match the
rules in the code.

### How a ride is settled

1. After the cab's departure time, everyone in that cab sees two things on
   *My trips*: **I took this ride**, and next to each co-rider,
   **Didn't turn up**.
2. **Two hours after departure**, the ride is settled **once**, using the
   table above.
3. Both conditions are needed for the −20: you didn't check in **and** enough
   co-riders reported you. In a cab of three or four, one person cannot cost
   you points on their word alone. Simply forgetting to press the button
   does not cost you anything unless you are also reported, and until the
   ride settles My trips reminds you to confirm or check in.

These rules were set after simulating a whole term of rides with honest,
forgetful, flaky and dishonest students: see `docs/credibility-simulation.md`.

### Why the score matters

The score only decides **who rides with whom**. It is never shown to
other students.

- **Reliable riders are grouped together.** When more people want the same
  time than one cab holds, the highest scores fill the cab first. On a tie,
  whoever posted first goes first. (T7)
- **A more reliable rider can take a seat, until 15 minutes before
  departure.** If someone with a higher score asks for the same time, they
  can take the seat of the lowest-scored member. That person goes back to
  *waiting* and is matched again if possible. Nobody's name is shown before
  then, so nobody can tell this happened. (T8)
- **15 minutes before departure, everyone going there at that time is
  regrouped once.** First, as many people as possible get a seat, so nobody
  is left out because of their score. Then people with similar scores ride
  together. **After that the group is fixed:** nobody in it is moved. You can
  still book until the ride leaves: a late rider only takes a free seat or
  rides with others still waiting, and cancelling now costs 10. (T20, T34)

### Examples

Everyone starts at **100**, the top (T21, amended from 70 in Nov 2026).

- Asha is new, at 100, and cancels 3 hours before → still **100**.
- Bhav is at 100 and cancels 1 hour before → **90**. A month later, without
  doing anything, he is back at **95**.
- Chit is at 90, rides, and checks in at the pickup → **95**. Two good rides
  undo one late cancel.
- Dev is at 100, never confirms or checks in, and Asha reports him → **80**.
- Farid is at 100 and rides → still **100**: nothing goes above the top.
- Esha forgets to confirm, but nobody reports her → stays the same.

---

## Group chat

### Who can use it

As soon as you are **placed in a group**, your trip card on *My trips* shows
**Message your group**. Only the people in that same cab can read or write
there. If your trip is still *waiting*, there is no chat yet. (T16)

### What others see

- In chat you appear as a **relay handle** such as
  `relay-3f9a1c0b2d@share.iitgn`, **never your email or phone number**.
- The handle is random. It is not made from your email, so nobody can work
  out who you are from it.
- This means you can agree on a meeting point **before** names are revealed.
  Names appear to everyone in the cab 15 minutes before departure (T9).
  There is no Accept button: posting or joining a time already means you
  are going; if your plans change, cancel.
- The same handle is what appears next to a co-rider for **Didn't turn up**.

### Rules

- A message must be **1 to 500 characters**. Spaces at the start and end are
  trimmed. Empty messages are refused.
- New messages show up by themselves every few seconds while *My trips* is
  open.
- If you **cancel**, or are **moved to another cab** before the 15-minute
  mark, you leave that chat. The messages stay with the cab, not with you.

### Tips

- Use it to agree on **where and when** to meet, e.g. "Main gate at 5:20?"
- You don't have to share a phone number. Only share personal details if you
  want to.
