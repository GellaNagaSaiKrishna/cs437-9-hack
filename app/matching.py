"""The rules for who may share one cab, kept free of storage and time.

Requests share only when they go the same direction at a common slot and
their stops lie on one route from campus, so one vehicle drops (or picks up)
everyone with no detour (SPEC T4, T26); a group must always fit in one cab
(T6).
Credibility orders candidates so reliable riders end up together (T7); the
store uses these helpers when it places, displaces and refills (T8, T11).
"""

from app import places

MAX_SEATS = 4
MAX_SUITCASES = 3
MAX_HANDBAGS = 4

# What each vehicle holds (T6, T22). A request names one, and shares only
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
                 "party", "vehicle", "email", "avoid")

    def __init__(self, id, destination, direction, slots, handbags=0,
                 suitcases=0, score=100, created=0, party=1, vehicle="cab",
                 email=None, avoid=frozenset()):
        self.party = party          # people on this request, poster included
        self.vehicle = vehicle
        self.email = email
        self.avoid = frozenset(avoid)   # emails never to share a cab with (T25)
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


def on_one_route(reqs):
    """Every request's stop is on one path from campus (T26). Stops on
    diverging branches never share: no detour is allowed."""
    return places.one_route(r.destination for r in reqs)


def apart(reqs):
    """True when two of these riders must never share a cab (T25): one has
    blocked the other. Each rider's `avoid` holds both directions, so
    checking every rider against the others' emails is enough."""
    for r in reqs:
        avoid = getattr(r, "avoid", None)
        if avoid and any(getattr(o, "email", None) in avoid
                         for o in reqs if o is not r):
            return True
    return False


def fits(reqs):
    """Can these requests ride in one vehicle together? All must want the
    same vehicle, its seats count people, not requests (T22), every stop
    must be on one route (T26), and nobody rides with someone they blocked,
    or who blocked them (T25)."""
    if apart(reqs):
        return False
    kinds = {r.vehicle for r in reqs}
    if len(kinds) > 1 or not on_one_route(reqs):
        return False
    cap = VEHICLES[kinds.pop() if kinds else "cab"]
    return (people(reqs) <= cap["seats"]
            and sum(r.suitcases for r in reqs) <= cap["suitcases"]
            and sum(r.handbags for r in reqs) <= cap["handbags"])


def compatible(a, b, slot):
    """On one route, same direction and vehicle, and both can leave at `slot`."""
    return (places.can_share(a.destination, b.destination)
            and a.direction == b.direction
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


EXACT_LIMIT = 10      # riders at one time searched exhaustively at the freeze


def regroup(reqs, current=()):
    """The final groups for everyone leaving at one time (T20).

    Run once, at the freeze. Aims, in order:

    1. Seat as many people as possible. Nobody is left out because of their
       score while there is room: credibility only decides who sits with
       whom, never whether someone rides (soft weighting).
    2. Use as few vehicles as that allows, so each fare is shared widely.
    3. Riders with similar scores ride together: the smallest total spread
       (highest minus lowest score in each cab).

    A cab of one is not a group (T4), so a rider nobody can sit with stays
    unmatched. Up to `EXACT_LIMIT` riders every arrangement is searched, so
    the result is the best there is (issues #90, #28): the greedy fill this
    replaced could seat fewer riders than were already seated, and missed
    arrangements with a smaller spread. With more riders the greedy fill is
    used; `current`, the groups as they stand, is a floor either way: the
    regroup never seats fewer people than are seated already.

    Returns (groups, unmatched): lists of lists of the given requests.
    """
    reqs = list(reqs)
    if len(reqs) <= EXACT_LIMIT:
        groups = _best(reqs)
    else:
        groups = _greedy(reqs)
    floor = [list(g) for g in current
             if len(g) >= 2 and all(r in reqs for r in g) and fits(g)]
    if people_seated(floor) > people_seated(groups):
        groups = floor
    seated = {id(r) for g in groups for r in g}
    return groups, [r for r in reqs if id(r) not in seated]


def people_seated(groups):
    return sum(people(g) for g in groups if len(g) >= 2)


def _spread(group):
    return max(r.score for r in group) - min(r.score for r in group)


def _best(reqs):
    """Every arrangement of `reqs` into vehicles, best first by (most people
    seated, fewest vehicles, smallest total spread); the first found wins a
    tie, and riders are taken in credibility order, so ties keep the most
    credible together."""
    order = by_credibility(reqs)
    left = [0] * (len(order) + 1)            # people from rider i onwards
    for i in range(len(order) - 1, -1, -1):
        left[i] = left[i + 1] + order[i].party
    best = {"key": None, "groups": []}
    groups = []

    def key():
        cabs = [g for g in groups if len(g) >= 2]
        return (-sum(people(g) for g in cabs), len(cabs),
                sum(_spread(g) for g in cabs))

    def walk(i):
        cabs = [g for g in groups if len(g) >= 2]
        if best["key"] is not None:
            # No arrangement below here beats this: it seats at most `most`,
            # and vehicles and spread only grow as riders are added. If it
            # seats fewer, its first part is already worse.
            most = sum(people(g) for g in groups) + left[i]
            bound = (-most, len(cabs), sum(_spread(g) for g in cabs))
            if bound >= best["key"]:
                return
        if i == len(order):
            k = key()
            if best["key"] is None or k < best["key"]:
                best["key"] = k
                best["groups"] = [list(g) for g in groups if len(g) >= 2]
            return
        r = order[i]
        for g in groups:
            if fits(g + [r]):
                g.append(r)
                walk(i + 1)
                g.pop()
        groups.append([r])
        walk(i + 1)
        groups.pop()

    walk(0)
    return best["groups"]


def _greedy(reqs):
    """The fill used for large sets: highest score first, one cab at a
    time; a rider who would be alone joins a cab with room, or takes the
    seat of the closest-scored member of a cab of three or more."""
    cabs = []
    for r in by_credibility(reqs):
        for cab in cabs:
            if fits(cab + [r]):
                cab.append(r)
                break
        else:
            cabs.append([r])
    for lone in [c[0] for c in cabs if len(c) == 1]:
        cabs = [c for c in cabs if c != [lone]]
        others = sorted(cabs, key=lambda c: abs(_mean(c) - lone.score))
        home = next((c for c in others if fits(c + [lone])), None)
        if home is not None:
            home.append(lone)
            continue
        swap = None
        for cab in others:
            if len(cab) < 3:
                continue
            for m in sorted(cab, key=lambda m: abs(m.score - lone.score)):
                if fits([lone, m]) and fits([x for x in cab if x is not m]):
                    swap = (cab, m)
                    break
            if swap:
                break
        if swap:
            cab, m = swap
            cab.remove(m)
            cabs.append([m, lone])
    return [c for c in cabs if len(c) >= 2]


def _mean(cab):
    return sum(r.score for r in cab) / len(cab)
