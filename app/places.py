"""The known places, the route tree rooted at campus, and distances.

Everything that needs a distance goes through `distance()`. The table below is
static on purpose: with a fixed destination list there is no reason to call a
maps API at runtime, and a static table keeps the tests deterministic. If
free-form destinations are ever added, replace the body of `distance()` with a
live lookup and nothing else has to move.

WARNING: the topology and the kilometres below were inferred from map
coordinates, not measured on the road. They must be driven or measured once
and reviewed before any fare shown to a user is trusted. See SPEC.md.
"""

CAMPUS = "iitgn"

# place id -> human name. Every node is selectable as a destination.
PLACES = {
    "iitgn": "IITGN (Palaj)",
    "gift_city": "GIFT City",
    "dholakuva_metro": "Dholakuva metro station",
    "rakshashakti": "Rakshashakti circle",
    "kudasan": "Kudasan",
    "sargasan": "Sargasan",
    "gandhinagar_capital": "Gandhinagar Capital railway station",
    "airport": "SVP International Airport",
    "sabarmati": "Sabarmati railway station",
    "ahmedabad_jn": "Ahmedabad Junction (Kalupur)",
    "maninagar": "Maninagar railway station",
}

# child -> parent. The tree is rooted at CAMPUS.
PARENT = {
    "gift_city": "iitgn",
    "dholakuva_metro": "iitgn",
    "rakshashakti": "dholakuva_metro",
    "kudasan": "rakshashakti",
    "sargasan": "kudasan",
    "gandhinagar_capital": "sargasan",
    "airport": "rakshashakti",
    "sabarmati": "rakshashakti",
    "ahmedabad_jn": "sabarmati",
    "maninagar": "ahmedabad_jn",
}

# UNVERIFIED road distance in km for each parent -> child leg.
LEG_KM = {
    ("iitgn", "gift_city"): 13.0,
    ("iitgn", "dholakuva_metro"): 6.0,
    ("dholakuva_metro", "rakshashakti"): 3.0,
    ("rakshashakti", "kudasan"): 3.0,
    ("kudasan", "sargasan"): 3.0,
    ("sargasan", "gandhinagar_capital"): 4.0,
    ("rakshashakti", "airport"): 16.0,
    ("rakshashakti", "sabarmati"): 14.0,
    ("sabarmati", "ahmedabad_jn"): 6.0,
    ("ahmedabad_jn", "maninagar"): 5.0,
}


# (lat, lng) of each stop, given by the team. Road distances and fares are
# worked out from these (T19); the campus point is also the default pickup
# point for GPS check-in until CHECKIN_LAT/CHECKIN_LNG are set (T18).
COORDS = {
    "iitgn": (23.210934, 72.683313),
    "gift_city": (23.1651, 72.6758),
    "dholakuva_metro": (23.1859, 72.6434),
    "rakshashakti": (23.1859, 72.6388),
    "kudasan": (23.1796, 72.6347),
    "sargasan": (23.1929, 72.6156),
    "gandhinagar_capital": (23.2348, 72.6303),
    "airport": (23.0764, 72.6310),
    "sabarmati": (23.0771, 72.5888),
    "ahmedabad_jn": (23.0264, 72.6010),
    "maninagar": (22.9985, 72.6115),
}


def coords(place):
    return COORDS[check(place)]


class UnknownPlace(Exception):
    """A place that is not in PLACES was asked for."""


def check(place):
    if place not in PLACES:
        raise UnknownPlace(place)
    return place


def path_from_campus(place):
    """Stops from campus to `place`, campus first, `place` last."""
    check(place)
    chain = [place]
    while chain[-1] != CAMPUS:
        chain.append(PARENT[chain[-1]])
    return list(reversed(chain))


def km_from_campus(place):
    path = path_from_campus(place)
    return round(sum(LEG_KM[(a, b)] for a, b in zip(path, path[1:])), 2)


def distance(a, b):
    """Road km between two places, going through their common ancestor."""
    pa, pb = path_from_campus(a), path_from_campus(b)
    shared = 0
    for x, y in zip(pa, pb):
        if x != y:
            break
        shared += 1
    # distance down to each from the last shared stop
    def tail_km(path):
        rest = path[shared - 1:]
        return sum(LEG_KM[(x, y)] for x, y in zip(rest, rest[1:]))
    return round(tail_km(pa) + tail_km(pb), 2)


def on_route(stop, destination):
    """True when `stop` is passed on the way to `destination` (zero detour).

    That is exactly: stop is on the campus-to-destination path.
    """
    return check(stop) in path_from_campus(destination)


def can_share(a, b):
    """Two destinations can share one vehicle only if one is on the other's
    path. Stops on diverging branches never share, because no detour is
    allowed."""
    return on_route(a, b) or on_route(b, a)


def one_route(stops):
    """True when every stop lies on one path from campus (T26): then one
    vehicle passes them all with no detour. That path is the one to the
    deepest stop, so it is enough to check every stop is on it."""
    stops = {check(s) for s in stops}
    if not stops:
        return True
    far = max(stops, key=lambda p: len(path_from_campus(p)))
    return all(on_route(s, far) for s in stops)


def order_for_drop(places):
    """Drop order for one group: nearest campus first, farthest last.

    The stops are on one path, so this is their order along it (depth in
    the tree, which also orders them by distance from campus)."""
    return sorted(set(places), key=lambda p: len(path_from_campus(p)))


def farthest(places):
    """A group's final stop: the one farthest from campus."""
    return order_for_drop(places)[-1]


def ancestor_pairs():
    """Every (a, b) where `a` is an off-campus stop on the way to `b`: the
    stop-to-stop legs a shared vehicle can drive (T26)."""
    out = []
    for b in PLACES:
        if b == CAMPUS:
            continue
        for a in path_from_campus(b)[1:-1]:
            out.append((a, b))
    return out


def legs_for(places):
    """The (from, to, km) legs a vehicle drives to serve `places`."""
    chain = [CAMPUS] + order_for_drop(places)
    return [(a, b, distance(a, b)) for a, b in zip(chain, chain[1:])]
