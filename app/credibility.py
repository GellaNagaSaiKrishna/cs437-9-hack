"""Credibility scores: the starting value and what a late cancel costs.

The score decides who rides together (SPEC T7) and who keeps a seat when a
more reliable student arrives (T8). This module only knows the numbers; the
grouping rules live in `matching.py` and `store.py`.
"""

START = 100
LOW, HIGH = 0, 100
LATE_CANCEL_PENALTY = -10


def clamp(score):
    return max(LOW, min(HIGH, score))


def after_late_cancel(score):
    return clamp(score + LATE_CANCEL_PENALTY)
