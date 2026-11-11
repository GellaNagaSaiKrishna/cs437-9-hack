"""Estimated fares and how a group splits one (T19, T26).

The app never takes money (T13). It only estimates what a cab costs for the
trip and what each rider's share would be, so students can see what sharing
saves them. Rates are placeholders until checked against local cab prices;
`FARE_BASE` and `FARE_PER_KM` override them.
"""
import math
import os
from fractions import Fraction

BASE = float(os.environ.get("FARE_BASE", 50))          # ₹ flag-down
PER_KM = float(os.environ.get("FARE_PER_KM", 15))      # ₹ per road km


def total(km):
    """Whole-rupee fare for one cab over `km` road kilometres."""
    return int(round(BASE + PER_KM * km))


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


def estimate(km, riders, source, seat=0, people=1):
    """What the request whose people sit from position `seat` sees: the cab's
    fare, their share, and what they save against taking the cab alone.

    `riders` counts people, and a request travelling as `people` pays one
    share for each of them (T22), so every share still adds up to the fare."""
    fare = total(km)
    share = sum(split(fare, riders)[seat:seat + people])
    return {"km": km, "source": source, "total": fare, "riders": riders,
            "your_share": share, "you_save": fare - share,
            "base": BASE, "per_km": PER_KM}         # so the page can show the sum


def by_legs(kms, riders):
    """Split one vehicle's fare leg by leg (T26).

    `kms` are the legs the vehicle drives, campus end first: leg 0 joins
    campus and the nearest stop, leg 1 the nearest and the next, and so on.
    `riders` are (last leg, people) per request, in seat order: a request
    rides legs 0 to `last leg` - out from campus it gets off at the end of
    that leg, coming back it is picked up at its far end. The direction does
    not change who is aboard which leg, so it does not change the split.

    Each leg costs `PER_KM` x its km; the flag-down `BASE` belongs to the
    campus leg, the one everybody rides. Every person aboard a leg pays an
    equal part of it, so a rider dropped early pays nothing for the legs
    after their stop. The exact parts are then scaled to the whole-rupee
    fare and rounded by largest remainder, earlier seats first on a tie: the
    shares add up to the fare exactly, and with one stop this is `split`.

    Returns (fare, [share per request], [(leg cost, people aboard) per leg]).
    """
    if not kms or not riders:
        raise ValueError("a fare is split over at least one leg and one rider")
    fare = total(sum(kms))
    cost = [Fraction(str(PER_KM)) * Fraction(str(km)) for km in kms]
    cost[0] += Fraction(str(BASE))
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
