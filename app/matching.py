"""Matching: pair two trip requests going the same way at the same time.

Pure functions, no I/O. A request is a dict:

    {
        "id":           "r1",
        "student":      "a@iitgn.ac.in",
        "direction":    "from_campus",   # or "to_campus"
        "place":        "svpi_airport",  # the non-campus end
        "window_start": 1080,            # minutes past midnight, inclusive
        "window_end":   1140,            # inclusive
        "status":       "waiting",       # waiting | matched | cancelled
    }

Two requests may pair only when all hold (SPEC S3, S4, S6, S7, S8):
  - both are "waiting"
  - same direction
  - same place
  - their [start, end] windows overlap
  - neither is already paired in this run
"""


def windows_overlap(a, b):
    """True when two inclusive minute ranges share at least one minute."""
    return a["window_start"] <= b["window_end"] and b["window_start"] <= a["window_end"]


def compatible(a, b):
    return (
        a["id"] != b["id"]
        and a["status"] == "waiting" and b["status"] == "waiting"
        and a["direction"] == b["direction"]
        and a["place"] == b["place"]
        and windows_overlap(a, b)
    )


def find_matches(requests):
    """Pair waiting requests. Returns a list of (id, id) tuples.

    Each request appears at most once (S4). Oldest-first greedy: a request is
    paired with the first still-free compatible request that comes after it,
    which keeps the choice deterministic and gives nobody a chance to pick.
    Does not mutate the input.
    """
    waiting = [r for r in requests if r["status"] == "waiting"]
    waiting.sort(key=lambda r: r["id"])
    taken = set()
    pairs = []
    for i, a in enumerate(waiting):
        if a["id"] in taken:
            continue
        for b in waiting[i + 1:]:
            if b["id"] in taken:
                continue
            if compatible(a, b):
                pairs.append((a["id"], b["id"]))
                taken.add(a["id"])
                taken.add(b["id"])
                break
    return pairs
