"""Matching: pair two trip requests going the same way at the same time.

Deliberately plain data in, plain data out — no web framework, no database,
no HTTP. Whatever stack we settle on, the rule for who gets paired with whom
lives here and can be tested on its own.

A request is a dict:

    {
        "id":           "r1",            # unique
        "student":      "a@iitgn.ac.in",
        "direction":    "from_campus",   # or "to_campus"
        "place":        "svpi_airport",   # the non-campus end of the trip
        "window_start": 1080,            # minutes past midnight, inclusive
        "window_end":   1140,            # inclusive
        "status":       "waiting",       # or "matched"
    }

Two requests may be paired only when all of these hold:
  - both are still "waiting"
  - same "direction"
  - same "place"
  - their [window_start, window_end] ranges overlap
  - neither is already in a pair produced by this same run

See SPEC.md S3, S4 and S6.
"""


def windows_overlap(a, b):
    """True when two inclusive minute ranges share at least one minute."""
    return a["window_start"] <= b["window_end"] and b["window_start"] <= a["window_end"]


def find_matches(requests):
    """Pair up waiting requests.

    Returns a list of (id, id) tuples, each request appearing at most once.
    Requests left over stay unpaired; this function does not mutate its
    input.

    Not written yet. SPEC.md S3 is the failing test that defines it.
    """
    raise NotImplementedError(
        "find_matches is not implemented yet - see SPEC.md S3"
    )
