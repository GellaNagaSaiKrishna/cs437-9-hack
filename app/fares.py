"""Estimated fares and how a group splits one (T19).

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
import os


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


def total(km, vehicle="cab"):
    """Whole-rupee fare for one vehicle over `km` road kilometres: the
    minimum covers the first `included_km`, then `per_km` for the rest."""
    r = RATES[vehicle]
    return int(round(r["minimum"] + r["per_km"] * max(0.0, km - r["included_km"])))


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


def estimate(km, riders, source, seat=0, people=1, vehicle="cab"):
    """What the request whose people sit from position `seat` sees: the cab's
    fare, their share, and what they save against taking the cab alone.

    `riders` counts people, and a request travelling as `people` pays one
    share for each of them (T22), so every share still adds up to the fare."""
    fare = total(km, vehicle)
    share = sum(split(fare, riders)[seat:seat + people])
    r = RATES[vehicle]
    return {"km": km, "source": source, "total": fare, "riders": riders,
            "your_share": share, "you_save": fare - share,
            # so the page can show the sum
            "vehicle": vehicle, "base": r["minimum"],
            "included_km": r["included_km"], "per_km": r["per_km"]}
