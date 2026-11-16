"""Credibility scores: the starting value and what a late cancel costs.

The score decides who rides together (SPEC T7) and who keeps a seat when a
more reliable student arrives (T8). This module only knows the numbers; the
grouping rules live in `matching.py` and `store.py`.
"""

# A new student starts at the top, 100 (T21, amended: it was 70). Everyone
# is trusted until they cancel late or don't turn up; a ride earns points
# back after a mistake, and old mistakes fade back towards 100. The cost,
# accepted by the team: a newcomer and a rider with a long clean record
# show the same 100, since nothing rises above it.
START = 100
PREVIOUS_START = 70        # the old scale; `Store.rescale_once` moves scores
LOW, HIGH = 0, 100
FADE_HALF_LIFE_DAYS = 30   # below START, half the gap comes back in this time
DAY = 24 * 60 * 60
LATE_CANCEL_PENALTY = -10
NO_SHOW_PENALTY = -20      # worse than cancelling late, which at least warns
# +5, not +10 (T17 amended after the credibility simulation): with +10
# nearly everyone above a chronic no-show sat at 100, so the score told
# reliable riders and cheaters apart only 71% of the time; +5 leaves room.
RODE_REWARD = +5
# a no-show penalty needs this many distinct reporters (fewer in a cab of 2),
# and each reporter's reports count at most REPORT_CAP times per window
REPORTS_NEEDED = 2
REPORT_CAP = 3
REPORT_WINDOW = 30 * 24 * 60 * 60


def clamp(score):
    return max(LOW, min(HIGH, score))


def after_late_cancel(score):
    return clamp(score + LATE_CANCEL_PENALTY)


def after_no_show(score):
    """Missing a ride without cancelling costs more than cancelling late.

    Cancelling late at least frees the seat and warns the others; simply not
    turning up strands them.
    """
    return clamp(score + NO_SHOW_PENALTY)


def after_rode(score):
    """A completed ride earns a little back.

    Without this the score is a ratchet that only falls: every rider starts at
    100 and nothing can ever raise it, so over a term everyone converges on 0
    and T7/T8 have nothing left to order by. A small reward means reliability
    is something you can rebuild, not just lose.
    """
    return clamp(score + RODE_REWARD)


def faded(score, seconds):
    """Where a score below START has drifted after `seconds` (T21).

    Old mistakes fade: the gap below START halves every
    FADE_HALF_LIFE_DAYS. A score at or above START never fades, so what a
    rider has earned is kept, and the score never fades past START.
    """
    if score >= START or seconds <= 0:
        return score
    gap = START - score
    return START - gap * 0.5 ** (seconds / DAY / FADE_HALF_LIFE_DAYS)
