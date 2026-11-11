"""Address search for "Not on the list?" through Photon (T33).

Photon (photon.komoot.io) is an OpenStreetMap search built for search as you
type and needs no API key. The public Nominatim server is not used: its
usage policy forbids autocomplete. Photon's public server asks for fair use,
so every search here is:

- limited to Gujarat (`BBOX`), where every trip has one end;
- cached in memory for a day (`CACHE_TTL`, at most `CACHE_MAX` queries), so
  students typing the same place cost one lookup;
- spaced out to at most one outbound call every `MIN_GAP` seconds, and
  answered from the cache or with nothing rather than queued for long;
- at least `MIN_CHARS` characters, which the page also waits for, and sent
  only after the student pauses typing.

A result never replaces the fixed list of stops: matching, fares and check-in
still use the listed stop the student picks, so each result carries the
nearest listed stop as a suggestion. `PHOTON_URL` replaces the server and
`GEOCODE=off` turns search off; the free-text box still works without it.
"""
import json
import os
import threading
import time
import urllib.parse
import urllib.request

from app import geo, places

PHOTON = "https://photon.komoot.io/api/"
# Gujarat, as min lon, min lat, max lon, max lat
BBOX = (68.1, 20.1, 74.5, 24.7)
MIN_CHARS, MAX_CHARS = 3, 60
LIMIT = 6
CACHE_TTL = 24 * 60 * 60
CACHE_MAX = 2000
MIN_GAP = 0.5
TIMEOUT = 4.0

_cache = {}                 # normalised query -> (stored at, results)
_lock = threading.Lock()
_last = [0.0]               # monotonic time of the last outbound call


class SearchError(Exception):
    pass


def normalise(q):
    if not isinstance(q, str):
        raise SearchError("search for a place by name")
    q = " ".join(q.split())
    if len(q) < MIN_CHARS:
        raise SearchError(f"type at least {MIN_CHARS} letters to search")
    if len(q) > MAX_CHARS:
        raise SearchError(f"a search is at most {MAX_CHARS} characters")
    return q


def nearest_stop(lat, lng):
    """The listed stop closest to a point, and how far, in straight km."""
    best = min((p for p in places.PLACES if p != places.CAMPUS),
               key=lambda p: geo.straight_km((lat, lng), places.coords(p)))
    return best, round(geo.straight_km((lat, lng), places.coords(best)), 1)


def _label(props):
    """'Infocity, Gandhinagar' from Photon's fields, at most 60 characters."""
    parts = []
    for key in ("name", "street", "district", "city", "county"):
        v = props.get(key)
        if isinstance(v, str) and v.strip() and v.strip() not in parts:
            parts.append(v.strip())
    return ", ".join(parts[:3])[:MAX_CHARS]


def _inside(lat, lng):
    lo_lng, lo_lat, hi_lng, hi_lat = BBOX
    return lo_lat <= lat <= hi_lat and lo_lng <= lng <= hi_lng


def parse(body):
    """Photon's GeoJSON answer as our results, Gujarat only, no repeats."""
    out, seen = [], set()
    for f in (body or {}).get("features", []):
        try:
            lng, lat = (float(x) for x in f["geometry"]["coordinates"][:2])
        except (KeyError, TypeError, ValueError):
            continue
        label = _label(f.get("properties") or {})
        if not label or label in seen or not _inside(lat, lng):
            continue
        seen.add(label)
        stop, km = nearest_stop(lat, lng)
        out.append({"label": label, "lat": round(lat, 5), "lng": round(lng, 5),
                    "nearest": stop, "km_to_nearest": km})
    return out[:LIMIT]


def fetch(q, timeout=TIMEOUT):  # pragma: no cover - network
    url = PHOTON if not os.environ.get("PHOTON_URL") else os.environ["PHOTON_URL"]
    lo_lng, lo_lat, hi_lng, hi_lat = BBOX
    query = urllib.parse.urlencode({
        "q": q, "limit": LIMIT + 4, "lang": "en",
        "bbox": f"{lo_lng},{lo_lat},{hi_lng},{hi_lat}",
        # biased towards campus, where every trip starts or ends
        "lat": places.COORDS[places.CAMPUS][0],
        "lon": places.COORDS[places.CAMPUS][1]})
    req = urllib.request.Request(
        url + "?" + query,
        headers={"User-Agent": "cabshare-iitgn (campus cab sharing)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def search(q, fetcher=None, now=time.monotonic):
    """Places in Gujarat matching `q`, each with its nearest listed stop.

    Returns (results, source) with source "cache", "photon", "busy" (asked
    too soon after the last lookup; try again) or "off"/"unavailable"."""
    q = normalise(q)
    key = q.lower()
    t = now()
    with _lock:
        hit = _cache.get(key)
        if hit and t - hit[0] < CACHE_TTL:
            return hit[1], "cache"
        if os.environ.get("GEOCODE", "on") == "off":
            return [], "off"
        if t - _last[0] < MIN_GAP:
            return [], "busy"
        _last[0] = t
    try:
        results = parse((fetcher or fetch)(q))
    except Exception:
        return [], "unavailable"
    with _lock:
        if len(_cache) >= CACHE_MAX:              # drop the oldest tenth
            for old in sorted(_cache, key=lambda k: _cache[k][0])[:CACHE_MAX // 10]:
                del _cache[old]
        _cache[key] = (t, results)
    return results, "photon"


def clear_cache():
    with _lock:
        _cache.clear()
        _last[0] = 0.0
