# Code review (14 Nov): where each finding stands

This file answers the summary issue #96. Each finding from the 14 Nov review
has its own pull request with a failing test first, then the fix. Every test
added below fails on `main` as of 16 Nov (commit `2fdb523`) and passes on its
branch. The one exception is the reminder guard in #95 (h), which passes on
both and is there to catch a future change.

| Issue | Severity | Pull request | State |
| --- | --- | --- | --- |
| #88 Blocking shows where a student travels | Critical | #105 | Fixed. A student's own blocks no longer change their feed, open times or join answers, and seating still keeps the two apart. **Changes an existing T25 test** that required the leak (approved for that PR). One narrower leak remains: blocking someone already in your cab moves you out at once. |
| #89 A relay handle never changes | High | #97 | Fixed: a new handle in every cab, derived from a secret that is never shown. The report cap counts by account. |
| #90 The freeze regroup can unseat a rider | High | #98 | Fixed: up to 10 riders, every arrangement is searched (most seated, then fewest vehicles, then smallest spread), and the current cabs are a floor. |
| #91 The bell keeps the last student's notifications | High | #99 | Fixed: signing out clears the bell, chats, drafts and trips from the page. |
| #92 Two trips a minute apart | Medium | #100 | Fixed: a trip within an hour of one already held is refused (`BUSY_GAP`). |
| #93 A newcomer reads earlier chat | Medium | #101 | Fixed: a rider reads only messages written since they took their seat in that cab. |
| #94 One student's quotes move every fare | Medium | #102 | Fixed: only each student's latest quote counts, never one on a cancelled trip, and three different students are needed. |
| #95 Smaller things | Low | #103 | 7 of 8 items fixed. Item (a), `/join` without luggage, is held back: the existing test `T4_MultiSlotEdgeCases.test_join_over_http` requires it to succeed, so it needs a team decision first. |
| #28 Regroup misses the smallest spread | Medium (9 Nov) | #104, stacked on #98 | Fixed by the #98 search; the review's six riders come back as `[0,0,0]` and `[100,100,100]`. |
| #33 Smaller things (9 Nov) | Low | none possible | Every code item was done earlier (#40, #47, #50, #52, #60). The last item is a DNS **A record** (or registrar redirect) for the bare domain `cabshare-iitgn.live`. It is set at name.com, as described in the README, so it can't be done in this repository. |

## Merging order
The PRs touch some of the same functions in `app/store.py` and add test
classes to `tests/test_spec.py`, so each later merge may need a small
conflict fix.

1. Merge #98 before #104, which is stacked on it.
2. #97 and #103 both change `report_no_show` and `send_message`, so whichever
   merges second needs a small rebase.
