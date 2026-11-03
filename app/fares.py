"""Fare estimates and what each rider saves by sharing.

Every number here is an estimate and is labelled as one (SPEC S21). The app
never takes payment. Rates are configuration, not constants, because the
published rates change - see SPEC.md for why these particular numbers are
provisional.
"""
from app import places

# vehicle -> (base fare, per-km rate). UNVERIFIED - see SPEC.md.
RATES = {
    "auto": {"base": 18.0, "per_km": 13.0},
    "cab": {"base": 20.0, "per_km": 16.5},
}

SEATS = {"auto": 3, "cab": 4}
LUGGAGE_UNITS = {"auto": 3, "cab": 10}
UNIT_PER_ITEM = {"handbag": 1, "suitcase": 3}


class UnknownVehicle(Exception):
    pass


def rate(vehicle):
    if vehicle not in RATES:
        raise UnknownVehicle(vehicle)
    return RATES[vehicle]


def luggage_units(handbags=0, suitcases=0):
    return handbags * UNIT_PER_ITEM["handbag"] + suitcases * UNIT_PER_ITEM["suitcase"]


def solo_fare(destination, vehicle):
    r = rate(vehicle)
    return round(r["base"] + r["per_km"] * places.km_from_campus(destination), 2)


def shares(riders, vehicle):
    """Each rider's share, splitting every leg among those still on board.

    `riders` is a list of (rider_id, destination). Two riders may share a
    destination, so the rider is the unit, never the stop. The vehicle leaves
    campus and drops nearest first, so a rider going further is on board for
    more legs and pays more.
    """
    r = rate(vehicle)
    if not riders:
        return {}
    stops = places.order_for_drop([d for _, d in riders])
    legs = places.legs_for(stops)

    # the hired vehicle's base fare is shared evenly
    owed = {rid: r["base"] / len(riders) for rid, _ in riders}

    for (_, to_stop, km) in legs:
        cost = km * r["per_km"]
        aboard = [rid for rid, d in riders
                  if places.km_from_campus(d) >= places.km_from_campus(to_stop)]
        for rid in aboard:
            owed[rid] += cost / len(aboard)

    return {rid: round(amount, 2) for rid, amount in owed.items()}


def savings(riders, vehicle):
    """Per rider: the solo fare, the shared share, and the difference."""
    share = shares(riders, vehicle)
    dest = dict(riders)
    out = {}
    for rid, amount in share.items():
        solo = solo_fare(dest[rid], vehicle)
        out[rid] = {"solo": solo, "share": amount,
                    "saving": round(solo - amount, 2), "estimate": True}
    return out
