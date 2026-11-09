"""The rules for who may share one cab, kept free of storage and time.

Requests share only when they have the same destination, the same direction
and a common slot (SPEC T4), and a group must always fit in one cab (T6).
Credibility orders candidates so reliable riders end up together (T7); the
store uses these helpers when it places, displaces and refills (T8, T11).
"""

MAX_SEATS = 4
MAX_SUITCASES = 3
MAX_HANDBAGS = 4


class Req:
    """What the matcher needs to know about one request."""
    __slots__ = ("id", "destination", "direction", "slots",
                 "handbags", "suitcases", "score", "created")

    def __init__(self, id, destination, direction, slots, handbags=0,
                 suitcases=0, score=100, created=0):
        self.id = id
        self.destination = destination
        self.direction = direction
        self.slots = tuple(slots)
        self.handbags = handbags
        self.suitcases = suitcases
        self.score = score
        self.created = created

    def __repr__(self):
        return f"Req({self.id}, {self.destination}, score={self.score})"


def fits(reqs):
    """Can these requests ride in one cab together?"""
    return (len(reqs) <= MAX_SEATS
            and sum(r.suitcases for r in reqs) <= MAX_SUITCASES
            and sum(r.handbags for r in reqs) <= MAX_HANDBAGS)


def compatible(a, b, slot):
    """Same destination, same direction, and both can leave at `slot`."""
    return (a.destination == b.destination and a.direction == b.direction
            and slot in a.slots and slot in b.slots)


def by_credibility(reqs):
    """Highest credibility first; among equals, whoever posted first."""
    return sorted(reqs, key=lambda r: (-r.score, r.created, str(r.id)))


def weakest(reqs):
    """The member a more reliable newcomer would replace (T8)."""
    return min(reqs, key=lambda r: (r.score, -r.created, str(r.id)))


def fill(seed, candidates):
    """Grow a group from `seed`, taking the most credible candidates that
    still fit (T6, T7)."""
    group = [seed]
    for cand in by_credibility(candidates):
        if cand is not seed and fits(group + [cand]):
            group.append(cand)
    return group
