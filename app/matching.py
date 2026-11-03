"""Grouping riders into vehicles.

Hard rules decide who *may* share: same direction, stops on one route path
(zero detour), a vehicle every rider accepts, and seats and luggage that fit.
Credibility is never a hard rule - it only breaks ties between arrangements
that are already valid (SPEC S18).

While a slot is open this runs as riders join and the result is provisional.
At T-15 `reoptimise` runs once over everyone together and the result is frozen
(SPEC S23).
"""
from itertools import combinations

from app import credibility, fares, places

VEHICLES = ("auto", "cab")       # cheapest first


class Rider:
    __slots__ = ("id", "destination", "direction", "vehicle_pref",
                 "handbags", "suitcases", "score")

    def __init__(self, id, destination, direction="from_campus",
                 vehicle_pref="any", handbags=0, suitcases=0, score=credibility.START):
        places.check(destination)
        self.id = id
        self.destination = destination
        self.direction = direction
        self.vehicle_pref = vehicle_pref
        self.handbags = handbags
        self.suitcases = suitcases
        self.score = score

    @property
    def units(self):
        return fares.luggage_units(self.handbags, self.suitcases)

    def __repr__(self):
        return f"Rider({self.id}, {self.destination}, {self.vehicle_pref})"


def accepts(rider, vehicle):
    return rider.vehicle_pref in ("any", vehicle)


def one_path(destinations):
    """True when every stop lies on a single campus-to-leaf path."""
    return all(places.can_share(a, b) for a, b in combinations(set(destinations), 2))


def vehicle_for(riders):
    """Cheapest vehicle every rider accepts and that fits them, else None."""
    for vehicle in VEHICLES:
        if not all(accepts(r, vehicle) for r in riders):
            continue
        if len(riders) > fares.SEATS[vehicle]:
            continue
        if sum(r.units for r in riders) > fares.LUGGAGE_UNITS[vehicle]:
            continue
        return vehicle
    return None


def feasible(riders):
    """Can these riders share one vehicle? Returns the vehicle, or None."""
    if not riders:
        return None
    if len({r.direction for r in riders}) > 1:
        return None
    if not one_path([r.destination for r in riders]):
        return None
    return vehicle_for(riders)


def _grow(seed, pool):
    """Greedy: start from a seed rider and add whoever still fits."""
    group = [seed]
    # nearer stops first - they cost the group least
    for cand in sorted(pool, key=lambda r: places.km_from_campus(r.destination)):
        if cand is seed:
            continue
        if feasible(group + [cand]):
            group.append(cand)
    return group


def group_riders(riders):
    """Provisional grouping, used while a slot is open.

    Seeds with the farthest unassigned rider: they define the route spine, and
    nearer riders are genuinely on the way.
    """
    remaining = list(riders)
    groups = []
    while remaining:
        seed = max(remaining, key=lambda r: places.km_from_campus(r.destination))
        group = _grow(seed, remaining)
        groups.append(group)
        remaining = [r for r in remaining if r not in group]
    return groups


def _seated(groups):
    return sum(len(g) for g in groups if len(g) > 1)


def _total_spread(groups):
    return sum(credibility.spread([r.score for r in g]) for g in groups)


def reoptimise(riders):
    """The single pass that runs at T-15 (SPEC S23).

    Reconsiders every rider together instead of keeping whoever joined first:
    seats as many riders as the rules allow, and among equally good
    arrangements prefers the one whose groups have the smallest spread of
    credibility scores.
    """
    riders = list(riders)
    best = None
    # try every rider as the first seed; small N, so this is cheap and beats
    # depending on join order
    for first in riders:
        remaining = list(riders)
        groups = []
        seed = first
        while remaining:
            group = _grow(seed, remaining)
            groups.append(group)
            remaining = [r for r in remaining if r not in group]
            if remaining:
                seed = max(remaining,
                           key=lambda r: places.km_from_campus(r.destination))
        key = (_seated(groups), -_total_spread(groups))
        if best is None or key > best[0]:
            best = (key, groups)
    return best[1] if best else []


def describe(group):
    """What a frozen group looks like: vehicle, drop order, fares."""
    vehicle = feasible(group)
    if vehicle is None:
        return None
    riders = [(r.id, r.destination) for r in group]
    return {
        "vehicle": vehicle,
        "drop_order": places.order_for_drop([r.destination for r in group]),
        "riders": [r.id for r in group],
        "fares": fares.savings(riders, vehicle),
        "estimate": True,
    }
