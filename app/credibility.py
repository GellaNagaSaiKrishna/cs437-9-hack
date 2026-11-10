"""Credibility scores: the starting value and what a late cancel costs.

The score decides who rides together (SPEC T7) and who keeps a seat when a
more reliable student arrives (T8). This module only knows the numbers; the
grouping rules live in `matching.py` and `store.py`.
"""

START = 100
LOW, HIGH = 0, 100
LATE_CANCEL_PENALTY = -10
NO_SHOW_PENALTY = -25      # worse than cancelling late, which at least warns
RODE_REWARD = +2           # so a score can recover; see below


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
