"""Estimated fares and how a group splits one (T19).

The app never takes money (T13). It only estimates what a cab costs for the
trip and what each rider's share would be, so students can see what sharing
saves them. Rates are placeholders until checked against local cab prices;
`FARE_BASE` and `FARE_PER_KM` override them.
"""
import os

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


def estimate(km, riders, source, seat=0):
    """What the rider in position `seat` sees: the cab's fare, their share,
    and what they save against taking the cab alone."""
    fare = total(km)
    share = split(fare, riders)[seat]
    return {"km": km, "source": source, "total": fare, "riders": riders,
            "your_share": share, "you_save": fare - share,
            "base": BASE, "per_km": PER_KM}         # so the page can show the sum
