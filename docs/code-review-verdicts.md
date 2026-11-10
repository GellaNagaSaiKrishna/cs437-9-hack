# Code review (9 Nov) — issues answered rather than fixed

The code review was written against the S1–S25 code. PR #34 then replaced that
code with the T1–T15 design, which removed several of the features the issues
were about, and fixed others along the way. Class 21 counts a reasoned reply
the same as a fix; this file is that reply, so the reasoning lives in the repo
rather than only in issue comments.

Every claim below was checked against `main`, by grepping the code and by
running the behaviour through the store, not by reading the old issue text.

| Issue | Verdict | Evidence on `main` |
| --- | --- | --- |
| #18 Check-in removes rider from frozen group | **No longer applies** | No check-in exists: no `check_in`/`checkin` in `app/` or `index.html`. GPS check-in is listed under future scope in SPEC.md. |
| #19 No-shows never recorded, decay never runs | **No longer applies** | No `no_show`, `decay` or `close_attendance` in `app/`. T1–T15 has no attendance rule. A replacement is *proposed* as T17 in PR #44 — and that PR settles on an ordinary read, with a test for it, precisely so this issue's shape of bug cannot recur. |
| #20 Reloading loses the trip | **Fixed** | The session is kept in `localStorage` and restored on load; `GET /requests` returns the signed-in rider's own requests, so a reload finds the trip again. |
| #21 Sign-in fails on PostgreSQL (`INSERT OR IGNORE`) | **Fixed** | `INSERT OR IGNORE` appears nowhere. `sign_in` selects first, then `UPDATE`s or plainly `INSERT`s, which both engines accept. Residual risk, unchanged: CI never runs against Postgres. |
| #24 Re-joining after cancelling drops the connection | **No longer applies** | There is no members table with a `(slot, email)` key any more. Posting again after cancelling succeeds — checked. |
| #25 Cancelling has no time rules | **Fixed** | `cancel` refuses at exactly T-15 and after departure — both checked: *"too close to departure to cancel in the app"*. T11 covers the window. |
| #27 Fare data shows co-riders' emails | **No longer applies** | `app/fares.py` was removed; T13 forbids any fare data. |
| #28 Re-optimisation misses smallest credibility spread | **No longer applies** | There is no `reoptimise` and no spread rule; T7/T8 order by credibility instead. The ordering that *does* exist had a real test gap, closed in PR #41. |
| #29 S15 and S16 contradict each other | **No longer applies** | SPEC.md has no S statements; T11 is the single cancelling rule. |
| #30 Rejected post leaves a ghost trip | **Fixed** | `post_request` validates everything before its first insert. Three refused posts (unknown place, no slots, negative luggage) leave 0 requests and 0 cabs — checked. |

Handled elsewhere:

- **#22**, and the crash half of **#23** (`NaN` departure): PR #38. The GPS half of #23 no longer applies — there is no check-in.
- **#26**: PR #42 (the handle was reversible) and PR #43 (nothing relayed).
- **#31**: PR #39.
- **#32** and **#33**: partly in PRs #40 and #41, the rest in their own PRs.
