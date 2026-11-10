"""Distances on the map: straight-line, and by road from a maps service.

Road distance comes from OSRM (OpenStreetMap routing), which needs no API key.
Two public servers are tried in turn; `ROUTING_URL` (comma-separated) replaces
them, and `ROUTING=off` turns lookups off. `STATUS` records the last attempt,
so /config can show why distances are still estimates.
When the service cannot be reached the caller falls back to `estimate_km`,
a straight-line distance stretched by a typical road factor, so a fare can
always be shown and the app never waits on the network to answer a request.
"""
import json
import math
import os
import sys
import urllib.request

EARTH_KM = 6371.0
ROAD_FACTOR = 1.3          # roads are rarely straight; a common rule of thumb
OSRM = "https://router.project-osrm.org"
OSRM_DE = "https://routing.openstreetmap.de/routed-car"   # same API, FOSSGIS

STATUS = {"started": False, "server": None, "last_error": None}


def servers():
    custom = os.environ.get("ROUTING_URL")
    if custom:
        return [u.strip().rstrip("/") for u in custom.split(",") if u.strip()]
    return [OSRM, OSRM_DE]


def straight_km(a, b):
    """Great-circle distance in km between two (lat, lng) points."""
    (lat1, lng1), (lat2, lng2) = a, b
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    h = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 2 * EARTH_KM * math.asin(math.sqrt(h))


def straight_m(a, b):
    return straight_km(a, b) * 1000


def estimate_km(a, b):
    return round(straight_km(a, b) * ROAD_FACTOR, 1)


def road_km(a, b, timeout=6.0):
    """Driving distance in km from the first routing server that answers,
    or None if none does."""
    if os.environ.get("ROUTING", "on") == "off":
        return None
    for base in servers():
        url = (f"{base}/route/v1/driving/{a[1]},{a[0]};{b[1]},{b[0]}"
               "?overview=false")
        req = urllib.request.Request(
            url, headers={"User-Agent": "cabshare-iitgn (campus cab sharing)"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = json.loads(r.read())
            km = round(body["routes"][0]["distance"] / 1000, 1)
        except Exception as e:              # offline, refused, or a bad answer
            STATUS["last_error"] = f"{base}: {type(e).__name__}: {e}"[:300]
            print(f"routing: {STATUS['last_error']}", file=sys.stderr, flush=True)
            continue
        STATUS["server"] = base
        return km
    return None
