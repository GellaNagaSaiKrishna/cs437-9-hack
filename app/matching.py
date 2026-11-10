"""The rules for who may share one cab, kept free of storage and time.

Requests share only when they have the same destination, the same direction
and a common slot (SPEC T4), and a group must always fit in one cab (T6).
Credibility orders candidates so reliable riders end up together (T7); the
store uses these helpers when it places, displaces and refills (T8, T11).
"""

MAX_SEATS = 4
MAX_SUITCASES = 3
MAX_HANDBAGS = 4

# What each vehicle holds (T6, T18). A request names one, and shares only
# with requests for the same vehicle. "cab" keeps the limits above, so a
# request that says nothing behaves exactly as before.
VEHICLES = {
    "cab": {"seats": MAX_SEATS, "suitcases": MAX_SUITCASES,
            "handbags": MAX_HANDBAGS},
    "auto": {"seats": 3, "suitcases": 1, "handbags": 3},
}


class Req:
    """What the matcher needs to know about one request."""
    __slots__ = ("id", "destination", "direction", "slots",
                 "handbags", "suitcases", "score", "created",
                 "party", "vehicle")

    def __init__(self, id, destination, direction, slots, handbags=0,
                 suitcases=0, score=100, created=0, party=1, vehicle="cab"):
        self.party = party          # people on this request, poster included
        self.vehicle = vehicle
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


def people(reqs):
    """Seats these requests take: a rider with a friend takes two."""
    return sum(r.party for r in reqs)


def fits(reqs):
    """Can these requests ride in one vehicle together? All must want the
    same vehicle, and its seats count people, not requests (T18)."""
    kinds = {r.vehicle for r in reqs}
    if len(kinds) > 1:
        return False
    cap = VEHICLES[kinds.pop() if kinds else "cab"]
    return (people(reqs) <= cap["seats"]
            and sum(r.suitcases for r in reqs) <= cap["suitcases"]
            and sum(r.handbags for r in reqs) <= cap["handbags"])


def compatible(a, b, slot):
    """Same destination, direction and vehicle, and both can leave at `slot`."""
    return (a.destination == b.destination and a.direction == b.direction
            and a.vehicle == b.vehicle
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
