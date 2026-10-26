"""One test per SPEC.md statement. Run: python3 -m unittest discover -s tests

Each test is named for its statement and checks the thing the statement
promises (or forbids). No network, no real Google sign-in: identity is an
email and the @iitgn.ac.in rule is enforced in the store.
"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from app.store import Store, Error
from app.matching import find_matches

A, B, C = "asha@iitgn.ac.in", "bhav@iitgn.ac.in", "chit@iitgn.ac.in"
H = lambda hh: hh * 60  # whole-hour helper


def req(rid, student, place, start, end, direction="from_campus", status="waiting"):
    return {"id": rid, "student": student, "direction": direction, "place": place,
            "window_start": start, "window_end": end, "status": status}


class S1_PostAndSeeWaiting(unittest.TestCase):
    def test(self):
        s = Store()
        rid = s.post_request(A, "99999", "from_campus", "svpi_airport", H(18), H(19))
        mine = s.requests_of(A)
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["status"], "waiting")
        self.assertEqual(mine[0]["place"], "svpi_airport")


class S2_NonIITGNCannotPost(unittest.TestCase):
    def test(self):
        s = Store()
        with self.assertRaises(Error):
            s.post_request("x@gmail.com", "1", "from_campus", "svpi_airport", H(18), H(19))
        # and nothing was stored
        self.assertEqual(s.requests_of("x@gmail.com"), [])


class S3_MatchedWithoutChoosing(unittest.TestCase):
    def test(self):
        pairs = find_matches([
            req("1", A, "svpi_airport", H(18), H(19)),
            req("2", B, "svpi_airport", H(18) + 30, H(19) + 30),
        ])
        self.assertEqual(len(pairs), 1)
        self.assertEqual(set(pairs[0]), {"1", "2"})

    def test_through_store(self):
        s = Store()
        r1 = s.post_request(A, "1", "from_campus", "svpi_airport", H(18), H(19))
        r2 = s.post_request(B, "2", "from_campus", "svpi_airport", H(18), H(19))
        self.assertEqual(s.requests_of(A)[0]["status"], "matched")
        self.assertEqual(s.requests_of(B)[0]["status"], "matched")


class S4_NeverMatchedTwice(unittest.TestCase):
    def test(self):
        pairs = find_matches([
            req("1", A, "svpi_airport", H(18), H(19)),
            req("2", B, "svpi_airport", H(18), H(19)),
            req("3", C, "svpi_airport", H(18), H(19)),
        ])
        self.assertEqual(len(pairs), 1)
        ids = [i for p in pairs for i in p]
        self.assertEqual(len(ids), len(set(ids)))  # no id appears twice


class S5_IdentityHiddenUntilBothAccept(unittest.TestCase):
    def test(self):
        s = Store()
        r1 = s.post_request(A, "AAA", "from_campus", "svpi_airport", H(18), H(19))
        r2 = s.post_request(B, "BBB", "from_campus", "svpi_airport", H(18), H(19))
        view = s.match_for(A, r1)
        self.assertTrue(view["matched"])
        self.assertNotIn("partner", view)           # nothing revealed yet
        s.accept(A, r1)
        self.assertNotIn("partner", s.match_for(A, r1))  # one accept is not enough


class S6_NonOverlappingWindowsNotMatched(unittest.TestCase):
    def test(self):
        pairs = find_matches([
            req("1", A, "svpi_airport", H(8), H(9)),
            req("2", B, "svpi_airport", H(18), H(19)),
        ])
        self.assertEqual(pairs, [])


class S7_DifferentPlacesNotMatched(unittest.TestCase):
    def test(self):
        pairs = find_matches([
            req("1", A, "svpi_airport", H(18), H(19)),
            req("2", B, "kalupur_station", H(18), H(19)),
        ])
        self.assertEqual(pairs, [])


class S8_OppositeDirectionsNotMatched(unittest.TestCase):
    def test(self):
        pairs = find_matches([
            req("1", A, "svpi_airport", H(18), H(19), direction="from_campus"),
            req("2", B, "svpi_airport", H(18), H(19), direction="to_campus"),
        ])
        self.assertEqual(pairs, [])


class S9_ContactRevealedAfterBothAccept(unittest.TestCase):
    def test(self):
        s = Store()
        r1 = s.post_request(A, "AAA", "from_campus", "svpi_airport", H(18), H(19))
        r2 = s.post_request(B, "BBB", "from_campus", "svpi_airport", H(18), H(19))
        s.accept(A, r1)
        s.accept(B, r2)
        view = s.match_for(A, r1)
        self.assertTrue(view["both_accepted"])
        self.assertEqual(view["partner"]["student"], B)
        self.assertIn("contact", view["partner"])          # a contact is revealed...
        self.assertNotIn("BBB", str(view))                 # ...but never the raw number


class S10_CancelOwnWaitingRequest(unittest.TestCase):
    def test(self):
        s = Store()
        r1 = s.post_request(A, "1", "from_campus", "svpi_airport", H(18), H(19))
        s.cancel(A, r1)
        self.assertEqual(s.requests_of(A)[0]["status"], "cancelled")
        # a cancelled request is never matched
        r2 = s.post_request(B, "2", "from_campus", "svpi_airport", H(18), H(19))
        self.assertEqual(s.requests_of(B)[0]["status"], "waiting")


class S11_CannotActOnAnothersRequest(unittest.TestCase):
    def test_cancel(self):
        s = Store()
        r1 = s.post_request(A, "1", "from_campus", "svpi_airport", H(18), H(19))
        with self.assertRaises(Error):
            s.cancel(B, r1)                           # B cannot cancel A's request

    def test_view(self):
        s = Store()
        r1 = s.post_request(A, "1", "from_campus", "svpi_airport", H(18), H(19))
        with self.assertRaises(Error):
            s.match_for(B, r1)                        # B cannot read A's match


class S12_NeverRawPhone(unittest.TestCase):
    def test(self):
        s = Store()
        r1 = s.post_request(A, "9876543210", "from_campus", "svpi_airport", H(18), H(19))
        r2 = s.post_request(B, "9123456789", "from_campus", "svpi_airport", H(18), H(19))
        s.accept(A, r1)
        s.accept(B, r2)
        view = s.match_for(A, r1)
        self.assertIn("contact", view["partner"])
        self.assertNotIn("phone", view["partner"])         # no raw-phone field
        self.assertNotIn("9123456789", str(view))          # the full number never appears


if __name__ == "__main__":
    unittest.main()
