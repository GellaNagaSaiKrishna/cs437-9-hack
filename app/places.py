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


# PLACEHOLDER (lat, lng) for each stop: rough positions read off a map, good
# enough to estimate a road distance and a fare. Replace with surveyed points.
COORDS = {
    "iitgn": (23.2156, 72.6842),
    "gift_city": (23.1586, 72.6838),
    "dholakuva_metro": (23.2045, 72.6421),
    "rakshashakti": (23.1905, 72.6290),
    "kudasan": (23.1868, 72.6366),
    "sargasan": (23.1925, 72.6505),
    "gandhinagar_capital": (23.2236, 72.6563),
    "airport": (23.0734, 72.6266),
    "sabarmati": (23.0865, 72.5885),
    "ahmedabad_jn": (23.0258, 72.6010),
    "maninagar": (22.9968, 72.6038),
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


def order_for_drop(places):
    """Drop order for one group: nearest campus first, farthest last."""
    return sorted(set(places), key=km_from_campus)


def legs_for(places):
    """The (from, to, km) legs a vehicle drives to serve `places`."""
    chain = [CAMPUS] + order_for_drop(places)
    return [(a, b, distance(a, b)) for a, b in zip(chain, chain[1:])]
