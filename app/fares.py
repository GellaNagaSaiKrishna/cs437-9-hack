"""Estimated fares and how a group splits one (T19, T26).

The app never takes money (T13). It only estimates what the vehicle costs for
the trip and what each rider's share would be, so students can see what
sharing saves them.

Each vehicle has its own rate card: a minimum fare that covers the first
`included_km`, then a rate per road km (T22 lets a request choose cab or auto).

- **Auto:** the Gujarat meter fare as reported after the Transport
  Commissioner's meeting in Gandhinagar, June 2026: ₹25 minimum for the first
  1.2 km, then ₹20 per km (DeshGujarat, 22 June 2026). An earlier report gave a
  ₹30 minimum; both agree on ₹20 per km. Check the RTO notification.
- **Cab:** there is no published city rate card for app cabs in Ahmedabad and
  Gandhinagar; ₹60 start plus ₹16.5 per km is a city taxi benchmark
  (gobytaxi.com). Real app fares vary with time of day and surge.

Every number can be overridden: `FARE_BASE` and `FARE_PER_KM` for the cab,
`AUTO_FARE_MIN`, `AUTO_FARE_PER_KM` and `AUTO_FARE_INCLUDED_KM` for the auto.
"""
import math
import os
from fractions import Fraction


def _rate(name, default):
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return default


RATES = {
    "cab": {"minimum": _rate("FARE_BASE", 60.0), "included_km": 0.0,
            "per_km": _rate("FARE_PER_KM", 16.5)},
    "auto": {"minimum": _rate("AUTO_FARE_MIN", 25.0),
             "included_km": _rate("AUTO_FARE_INCLUDED_KM", 1.2),
             "per_km": _rate("AUTO_FARE_PER_KM", 20.0)},
}
BASE = RATES["cab"]["minimum"]        # the cab's start fare (kept for callers)
PER_KM = RATES["cab"]["per_km"]


def raw(km, vehicle="cab"):
    """The rate-card fare before rounding, so a quote can be compared with
    it exactly (T30)."""
    r = RATES[vehicle]
    return r["minimum"] + r["per_km"] * max(0.0, km - r["included_km"])


def total(km, vehicle="cab", factor=1.0):
    """Whole-rupee fare for one vehicle over `km` road kilometres: the
    minimum covers the first `included_km`, then `per_km` for the rest.
    `factor` scales it to what riders saw on Ola or Uber (T30)."""
    r = RATES[vehicle]
    return int(round((r["minimum"] + r["per_km"] * max(0.0, km - r["included_km"]))
                     * factor))


def split(amount, riders):
    """Shares of `amount` for `riders` people, in whole rupees.

    The shares always add up to the fare exactly: the rupees that do not
    divide evenly go one each to the first riders, so no share differs from
    another by more than one rupee.
    """
    if riders < 1:
        raise ValueError("a fare is split among at least one rider")
    each, extra = divmod(int(amount), riders)
    return [each + (1 if i < extra else 0) for i in range(riders)]


def estimate(km, riders, source, seat=0, people=1, vehicle="cab", factor=1.0):
    """What the request whose people sit from position `seat` sees: the cab's
    fare, their share, and what they save against taking the cab alone.

    `riders` counts people, and a request travelling as `people` pays one
    share for each of them (T22), so every share still adds up to the fare."""
    fare = total(km, vehicle, factor)
    share = sum(split(fare, riders)[seat:seat + people])
    r = RATES[vehicle]
    return {"km": km, "source": source, "total": fare, "riders": riders,
            "your_share": share, "you_save": fare - share,
            # so the page can show the sum
            "vehicle": vehicle, "base": r["minimum"],
            "included_km": r["included_km"], "per_km": r["per_km"]}


def by_legs(kms, riders, vehicle="cab", factor=1.0):
    """Split one vehicle's fare leg by leg (T26).

    `kms` are the legs the vehicle drives, campus end first: leg 0 joins
    campus and the nearest stop, leg 1 the nearest and the next, and so on.
    `riders` are (last leg, people) per request, in seat order: a request
    rides legs 0 to `last leg` - out from campus it gets off at the end of
    that leg, coming back it is picked up at its far end. The direction does
    not change who is aboard which leg, so it does not change the split.

    Each leg costs the vehicle's `per_km` x its km; the vehicle's minimum
    fare, which covers its first `included_km`, belongs to the campus leg,
    the one everybody rides (T19 rate cards). Every person aboard a leg pays an
    equal part of it, so a rider dropped early pays nothing for the legs
    after their stop. The exact parts are then scaled to the whole-rupee
    fare and rounded by largest remainder, earlier seats first on a tie: the
    shares add up to the fare exactly, and with one stop this is `split`.

    Returns (fare, [share per request], [(leg cost, people aboard) per leg]).
    """
    if not kms or not riders:
        raise ValueError("a fare is split over at least one leg and one rider")
    fare = total(sum(kms), vehicle, factor)
    r = RATES[vehicle]
    free = Fraction(str(r["included_km"]))      # covered by the minimum
    cost = []
    for km in kms:
        km = Fraction(str(km))
        paid = max(Fraction(0), km - free)
        free = max(Fraction(0), free - km)
        cost.append(Fraction(str(r["per_km"])) * paid)
    cost[0] += Fraction(str(r["minimum"]))
    aboard = [sum(p for last, p in riders if last >= leg)
              for leg in range(len(kms))]
    if not all(aboard):
        raise ValueError("every leg needs someone aboard")
    seats = [(i, last) for i, (last, people) in enumerate(riders)
             for _ in range(people)]
    exact = [sum(cost[leg] / aboard[leg] for leg in range(last + 1))
             for _, last in seats]
    scale = Fraction(fare) / sum(exact)
    want = [e * scale for e in exact]
    whole = [math.floor(w) for w in want]
    left = fare - sum(whole)
    for seat in sorted(range(len(seats)),
                       key=lambda k: (-(want[k] - whole[k]), k))[:left]:
        whole[seat] += 1
    shares = [0] * len(riders)
    for (i, _), w in zip(seats, whole):
        shares[i] += w
    return fare, shares, [(float(c * scale), n) for c, n in zip(cost, aboard)]
