"""Credibility scores: the starting value, what each event costs, and decay.

The score only ever breaks ties between groupings that are already valid; it
never excludes anyone (SPEC S18). Keeping that rule here, rather than in the
matcher, is deliberate - this module has no idea how matching works.
"""

START = 70
LOW, HIGH = 0, 100

# event name -> change
EVENTS = {
    "ride_completed": +3,
    "cancel_early": 0,      # more than 6 h before departure
    "cancel_late": -5,      # between 15 min and 6 h before
    "cancel_after_freeze": -15,
    "no_show": -25,
}

FREEZE_MINUTES = 15
EARLY_CANCEL_MINUTES = 6 * 60
DECAY_PER_WEEK = 0.05


class UnknownEvent(Exception):
    pass


def clamp(score):
    return max(LOW, min(HIGH, score))


def apply_event(score, event):
    if event not in EVENTS:
        raise UnknownEvent(event)
    return clamp(score + EVENTS[event])


def cancel_event(minutes_before_departure):
    """Which cancellation event a cancel at this time counts as."""
    if minutes_before_departure < FREEZE_MINUTES:
        return "cancel_after_freeze"
    if minutes_before_departure >= EARLY_CANCEL_MINUTES:
        return "cancel_early"
    return "cancel_late"


def decay(score, weeks=1):
    """Move a score 5% of the way back to START for each whole week."""
    for _ in range(int(weeks)):
        score = score + (START - score) * DECAY_PER_WEEK
    return clamp(round(score, 4))


def spread(scores):
    """How far apart a candidate group's scores are. Smaller is preferred."""
    scores = list(scores)
    if len(scores) < 2:
        return 0.0
    return float(max(scores) - min(scores))
