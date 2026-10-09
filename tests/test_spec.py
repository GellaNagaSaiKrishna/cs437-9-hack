"""Tests named after the statements in SPEC.md.

One test per statement. Right now only S3 exists, and it fails, because the
matcher is not written. That is the Friday 9 October checkpoint: a test for a
statement, running and failing.
"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from app.matching import find_matches


def request(rid, student, place, start, end, direction="from_campus"):
    return {"id": rid, "student": student, "direction": direction,
            "place": place, "window_start": start, "window_end": end,
            "status": "waiting"}


class S3MatchingHappensWithoutChoosing(unittest.TestCase):
    """SPEC.md S3 — two waiting requests to the same place with overlapping
    time windows are paired with each other, without either student picking
    the other from a list."""

    def test_two_overlapping_requests_to_the_same_place_are_paired(self):
        # 18:00-19:00 and 18:30-19:30 to the airport: these overlap.
        requests = [
            request("r1", "asha@iitgn.ac.in", "svpi_airport", 18*60, 19*60),
            request("r2", "bhavin@iitgn.ac.in", "svpi_airport", 18*60+30, 19*60+30),
        ]

        pairs = find_matches(requests)

        self.assertEqual(len(pairs), 1, "expected exactly one pair")
        self.assertEqual(set(pairs[0]), {"r1", "r2"},
                         "the two overlapping requests should be paired with "
                         "each other")


if __name__ == "__main__":
    unittest.main()
