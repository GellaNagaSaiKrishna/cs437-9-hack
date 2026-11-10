"""GPS check-in at the pickup point (T18).

A rider proves they turned up by checking in from their phone near the
pickup point, from `OPENS_BEFORE` before departure until `CLOSES_AFTER`
after it. Leaving campus, the pickup point is the campus gate, set with
`CHECKIN_LAT`, `CHECKIN_LNG` and `CHECKIN_RADIUS_M`. Coming back, it is the
stop the cab leaves from.

Until the exact pickup spot and radius are set, the IITGN point from
`places.COORDS` (23.210934, 72.683313) and 150 m are used.
"""
import math
import os

from app import geo, places

OPENS_BEFORE = 10 * 60          # seconds before departure
CLOSES_AFTER = 10 * 60          # seconds after departure


def _env_float(name, default):
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return default


def campus_point():
    lat, lng = places.coords(places.CAMPUS)
    return (_env_float("CHECKIN_LAT", lat), _env_float("CHECKIN_LNG", lng))


def radius_m():
    return _env_float("CHECKIN_RADIUS_M", 150.0)


def pickup(destination, direction):
    """Where riders of this trip meet the cab."""
    if direction == "to_campus":
        return places.coords(destination)
    return campus_point()


def position(lat, lng):
    """A (lat, lng) the phone sent, or None if it is not a real position."""
    try:
        if isinstance(lat, bool) or isinstance(lng, bool):
            return None
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lng)):
        return None
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return None
    return lat, lng


def metres_from(point, lat, lng):
    return geo.straight_m(point, (lat, lng))
