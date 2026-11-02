"""One test class per SPEC.md statement. Run: python3 -m unittest discover -s tests

Each class is named for its statement and checks the thing the statement
promises (or forbids). Where a statement is something the user does through
the web page, a test also drives the real HTTP app on a free localhost port.
No real Google sign-in: identity is an email and the @iitgn.ac.in rule is
enforced in the store.
"""
import json
import pathlib
import sys
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from app.store import Store, Error
from app.matching import find_matches
from app.server import serve

A, B, C = "asha@iitgn.ac.in", "bhav@iitgn.ac.in", "chit@iitgn.ac.in"
H = lambda hh: hh * 60  # whole-hour helper


def req(rid, student, place, start, end, direction="from_campus", status="waiting"):
    return {"id": rid, "student": student, "direction": direction, "place": place,
            "window_start": start, "window_end": end, "status": status}


def all_rows(store):
    """Every stored request, whoever owns it -- for checking what was NOT stored."""
    return store._all()


def trip(student, phone="1", direction="from_campus", place="svpi_airport", start=H(18), end=H(19)):
    """Body for POST /api/post."""
    return {"student": student, "phone": phone, "direction": direction, "place": place,
            "window_start": start, "window_end": end}


class Server:
    """The real HTTP app on a free localhost port, over an in-memory Store."""

    def __enter__(self):
        self.store = Store()
        self.httpd = serve(self.store, port=0, host="127.0.0.1")
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()

    def _open(self, rq):
        try:
            with urllib.request.urlopen(rq) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def get(self, path):
        return self._open(self.base + path)

    def post(self, path, body):
        return self._open(urllib.request.Request(
            self.base + path, data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"}))


class S1_PostAndSeeWaiting(unittest.TestCase):
    def test(self):
        s = Store()
        rid = s.post_request(A, "99999", "from_campus", "svpi_airport", H(18), H(19))
        mine = s.requests_of(A)
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["status"], "waiting")
        self.assertEqual(mine[0]["id"], rid)
        self.assertEqual(mine[0]["direction"], "from_campus")
        self.assertEqual(mine[0]["place"], "svpi_airport")
        self.assertEqual((mine[0]["window_start"], mine[0]["window_end"]), (H(18), H(19)))

    def test_through_web_app(self):
        # The page sends the email URL-encoded (@ becomes %40); it must still list.
        with Server() as srv:
            self.assertEqual(srv.post("/api/post", trip(A))[0], 200)
            code, mine = srv.get("/api/requests?student=asha%40iitgn.ac.in")
            self.assertEqual(code, 200)
            self.assertEqual([q["status"] for q in mine], ["waiting"])


class S2_NonIITGNCannotPost(unittest.TestCase):
    def test(self):
        s = Store()
        with self.assertRaises(Error):
            s.post_request("x@gmail.com", "1", "from_campus", "svpi_airport", H(18), H(19))
        # and nothing was stored, under any owner
        self.assertEqual(all_rows(s), [])

    def test_lookalike_domains(self):
        s = Store()
        for who in ["x@iitgn.ac.in.evil.com", "x@fakeiitgn.ac.in", "x@sub.iitgn.ac.in.com",
                    "@iitgn.ac.in", "iitgn.ac.in", "", "a b@iitgn.ac.in"]:
            with self.assertRaises(Error, msg=who):
                s.post_request(who, "1", "from_campus", "svpi_airport", H(18), H(19))
        self.assertEqual(all_rows(s), [])

    def test_through_web_app(self):
        with Server() as srv:
            self.assertEqual(srv.post("/api/post", trip("x@gmail.com"))[0], 400)
            self.assertEqual(all_rows(srv.store), [])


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
        # paired to each other: once both accept, each sees the other
        s.accept(A, r1)
        s.accept(B, r2)
        self.assertEqual(s.match_for(A, r1)["partner"]["student"], B)
        self.assertEqual(s.match_for(B, r2)["partner"]["student"], A)

    def test_no_endpoint_lists_others_requests(self):
        with Server() as srv:
            srv.post("/api/post", trip(A, place="svpi_airport", start=H(8), end=H(9)))
            srv.post("/api/post", trip(B, direction="to_campus", place="kudasan",
                                       start=H(20), end=H(21)))
            # asking for A's list never includes B's request
            _, mine = srv.get("/api/requests?student=" + A)
            self.assertEqual([q["place"] for q in mine], ["svpi_airport"])
            # no student, or a wildcard, lists nothing
            for path in ["/api/requests", "/api/requests?student=",
                         "/api/requests?student=%25", "/api/requests?student=*"]:
                self.assertEqual(srv.get(path), (200, []), path)
            # and there is no other listing route
            for path in ["/api/all", "/api/open", "/api/requests/all", "/api/matches"]:
                self.assertEqual(srv.get(path)[0], 404, path)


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

    def test_through_store(self):
        # matching re-runs on every post; a matched request must stay out of it
        s = Store()
        r1 = s.post_request(A, "1", "from_campus", "svpi_airport", H(18), H(19))
        r2 = s.post_request(B, "2", "from_campus", "svpi_airport", H(18), H(19))
        r3 = s.post_request(C, "3", "from_campus", "svpi_airport", H(18), H(19))
        s.run_matching()
        self.assertEqual(s.requests_of(C)[0]["status"], "waiting")
        rows = [tuple(m) for m in s.db.execute("SELECT a, b FROM matches")]
        self.assertEqual(rows, [(r1, r2)])

    def test_oldest_first_past_nine(self):
        # ids 9 and 10 must sort as numbers, not as strings ("10" < "9")
        s = Store()
        for i in range(8):  # ids 1..8: cancelled, so they never match
            rid = s.post_request(C, "3", "from_campus", "svpi_airport", H(18), H(19))
            s.cancel(C, rid)
        r9 = s.post_request(A, "1", "from_campus", "svpi_airport", H(18), H(19))
        r10 = s.post_request(B, "2", "from_campus", "svpi_airport", H(18), H(19))
        r11 = s.post_request(C, "3", "from_campus", "svpi_airport", H(18), H(19))
        rows = [tuple(m) for m in s.db.execute("SELECT a, b FROM matches")]
        self.assertEqual(rows, [(r9, r10)])
        self.assertEqual(s.requests_of(C)[-1]["id"], r11)
        self.assertEqual(s.requests_of(C)[-1]["status"], "waiting")


class S5_IdentityHiddenUntilBothAccept(unittest.TestCase):
    def leaks(self, view, who, phone):
        text = json.dumps(view)
        return "partner" in view or who in text or phone in text

    def test(self):
        s = Store()
        r1 = s.post_request(A, "AAA111", "from_campus", "svpi_airport", H(18), H(19))
        r2 = s.post_request(B, "BBB222", "from_campus", "svpi_airport", H(18), H(19))
        view = s.match_for(A, r1)
        self.assertTrue(view["matched"])
        self.assertFalse(self.leaks(view, B, "BBB222"))             # nothing revealed yet
        self.assertFalse(self.leaks(s.match_for(B, r2), A, "AAA111"))
        s.accept(A, r1)
        self.assertFalse(self.leaks(s.match_for(A, r1), B, "BBB222"))  # one accept is not enough
        self.assertFalse(self.leaks(s.match_for(B, r2), A, "AAA111"))
        s.accept(A, r1)                                             # nor accepting twice
        self.assertFalse(self.leaks(s.match_for(A, r1), B, "BBB222"))
        # and B's own list never names A
        self.assertNotIn(A, json.dumps(s.requests_of(B)))

    def test_through_web_app(self):
        with Server() as srv:
            _, a = srv.post("/api/post", trip(A, phone="AAA111"))
            srv.post("/api/post", trip(B, phone="BBB222"))
            srv.post("/api/accept", {"student": A, "id": a["id"]})
            _, view = srv.post("/api/match", {"student": A, "id": a["id"]})
            self.assertTrue(view["matched"])
            self.assertFalse(self.leaks(view, B, "BBB222"))


class S6_NonOverlappingWindowsNotMatched(unittest.TestCase):
    def test(self):
        pairs = find_matches([
            req("1", A, "svpi_airport", H(8), H(9)),
            req("2", B, "svpi_airport", H(18), H(19)),
        ])
        self.assertEqual(pairs, [])

    def test_one_minute_apart(self):
        # 18:00-18:59 and 19:00-20:00 do not share a minute
        pairs = find_matches([
            req("1", A, "svpi_airport", H(18), H(19) - 1),
            req("2", B, "svpi_airport", H(19), H(20)),
        ])
        self.assertEqual(pairs, [])

    def test_touching_windows_do_overlap(self):
        # the counterpart: windows are inclusive, so sharing 19:00 is enough
        pairs = find_matches([
            req("1", A, "svpi_airport", H(18), H(19)),
            req("2", B, "svpi_airport", H(19), H(20)),
        ])
        self.assertEqual(len(pairs), 1)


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
        # and the other way round
        other = s.match_for(B, r2)["partner"]
        self.assertEqual(other["student"], A)
        self.assertIn("contact", other)
        self.assertNotIn("AAA", str(other))


class S10_CancelOwnWaitingRequest(unittest.TestCase):
    def test(self):
        s = Store()
        r1 = s.post_request(A, "1", "from_campus", "svpi_airport", H(18), H(19))
        s.cancel(A, r1)
        self.assertEqual(s.requests_of(A)[0]["status"], "cancelled")
        # a cancelled request is never matched
        r2 = s.post_request(B, "2", "from_campus", "svpi_airport", H(18), H(19))
        self.assertEqual(s.requests_of(B)[0]["status"], "waiting")
        self.assertEqual(s.requests_of(A)[0]["status"], "cancelled")

    def test_through_web_app(self):
        with Server() as srv:
            _, a = srv.post("/api/post", trip(A))
            self.assertEqual(srv.post("/api/cancel", {"student": A, "id": a["id"]})[0], 200)
            _, mine = srv.get("/api/requests?student=asha%40iitgn.ac.in")
            self.assertEqual([q["status"] for q in mine], ["cancelled"])


class S11_CannotActOnAnothersRequest(unittest.TestCase):
    def test_cancel(self):
        s = Store()
        r1 = s.post_request(A, "1", "from_campus", "svpi_airport", H(18), H(19))
        with self.assertRaises(Error):
            s.cancel(B, r1)                           # B cannot cancel A's request
        self.assertEqual(s.requests_of(A)[0]["status"], "waiting")

    def test_view(self):
        s = Store()
        r1 = s.post_request(A, "1", "from_campus", "svpi_airport", H(18), H(19))
        with self.assertRaises(Error):
            s.match_for(B, r1)                        # B cannot read A's match

    def test_accept(self):
        s = Store()
        r1 = s.post_request(A, "AAA", "from_campus", "svpi_airport", H(18), H(19))
        r2 = s.post_request(B, "BBB", "from_campus", "svpi_airport", H(18), H(19))
        s.accept(B, r2)
        with self.assertRaises(Error):
            s.accept(B, r1)                           # B cannot accept on A's behalf
        self.assertFalse(s.match_for(A, r1)["you_accepted"])
        self.assertNotIn("partner", s.match_for(B, r2))

    def test_through_web_app(self):
        with Server() as srv:
            _, a = srv.post("/api/post", trip(A))
            self.assertEqual(srv.post("/api/cancel", {"student": B, "id": a["id"]})[0], 400)
            self.assertEqual(srv.post("/api/match", {"student": B, "id": a["id"]})[0], 400)
            self.assertEqual(srv.store.requests_of(A)[0]["status"], "waiting")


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
