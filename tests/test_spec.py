"""One test class per SPEC.md statement. Run: python -m unittest discover -s tests

Class names carry the statement ID (T1 ... T15) so /spec-status can map them
back. The server owns time: tests move a fake clock, never the real one.
"""
import json
import pathlib
import sys
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from unittest import mock                                    # noqa: E402

from app import auth, credibility, matching                 # noqa: E402
from app.auth import AuthError, identity_allowed, verify_token   # noqa: E402
from app.store import (BOOKING_LIMITS, FREE_CANCEL_BEFORE, REVEAL_BEFORE, Error,  # noqa: E402
                       NotYours, Store, new_handle)

A, B, C, D, E, F = (f"{n}@iitgn.ac.in"
                    for n in ("asha", "bhav", "chit", "dev", "esha", "farid"))

NOW = 1_000_000.0          # a fixed "now" so nothing depends on the real clock
MIN, HOUR = 60.0, 3600.0
DAY = 24 * HOUR
SLOT = NOW + 5 * HOUR      # a departure comfortably in the future
LATER = SLOT + 2 * HOUR    # a second, later slot
CLIENT_ID = "1234-test.apps.googleusercontent.com"


def claims(email, verified=True, name=None, hd="iitgn.ac.in"):
    """What Google says about an account. IITGN Workspace accounts carry
    `hd` = iitgn.ac.in; pass hd=None for a personal Google account."""
    out = {"email": email, "email_verified": verified,
           "name": name or email.split("@")[0]}
    if hd is not None:
        out["hd"] = hd
    return out


def google(email="asha@iitgn.ac.in", **over):
    """Raw tokeninfo claims as Google returns them (strings, iss, aud)."""
    out = {"iss": "https://accounts.google.com", "aud": CLIENT_ID,
           "email": email, "email_verified": "true", "hd": "iitgn.ac.in",
           "name": "Asha Raman"}
    out.update(over)
    return {k: v for k, v in out.items() if v is not None}


def fresh(*emails):
    """A store whose clock the test controls, with these users signed in."""
    box = {"t": NOW}
    s = Store(clock=lambda: box["t"])
    s.box = box
    if s.db.engine == "postgres":
        # In-memory SQLite gives every store a blank database; one shared
        # Postgres database does not, so earlier tests' riders would join
        # later tests' groups. Start each store empty, as SQLite does.
        tables = [r["table_name"] for r in s.db.query(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public'")]
        if tables:
            s.db.execute("TRUNCATE " + ", ".join(tables)
                         + " RESTART IDENTITY CASCADE")
    for e in emails:
        s.sign_in("token", lambda t, e=e: claims(e))
    return s


def at(s, departure, minutes_before):
    """Move the clock to `minutes_before` minutes ahead of `departure`."""
    s.box["t"] = departure - minutes_before * MIN


def post(s, email, slots=(SLOT,), destination="kudasan",
         direction="from_campus", handbags=0, suitcases=0):
    return s.post_request(email, destination, direction, list(slots),
                          handbags, suitcases)


def set_score(s, email, score):
    s.db.execute("UPDATE users SET score=? WHERE email=?", (score, email))
    s.db.commit()


def count(s, table):
    return s.db.one(f"SELECT COUNT(*) AS n FROM {table}")["n"]


class Live:
    """The real web app on a free local port, driven over HTTP.

    Sign-in uses a stand-in for Google: the token is the email itself, and
    `names` can give an account the name Google would return for it."""

    def __init__(self, store, names=None, verifier="stand-in"):
        from http.server import HTTPServer
        from app.server import make_handler
        names = names or {}
        self.store = store
        if verifier == "stand-in":
            verifier = lambda t: claims(t, name=names.get(t))   # noqa: E731
        self.httpd = HTTPServer(("127.0.0.1", 0),
                                make_handler(store, verifier=verifier))
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def call(self, method, path, body=None, session=None):
        """Return (status, raw body text) - raw, so nothing can hide in it."""
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if session:
            req.add_header("Authorization", "Bearer " + session)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def sign_in(self, email):
        code, text = self.call("POST", "/signin", {"token": email})
        assert code == 200, text
        return json.loads(text)["session"]


def live(test, store, names=None, **kw):
    server = Live(store, names, **kw)
    test.addCleanup(server.close)
    return server


class Deploy_BareDomainRedirectsToWww(unittest.TestCase):
    """Issue #33: cabshare-iitgn.live (no www.) did not load. Once its DNS
    points at the app, it must send people to the www address rather than
    serve a second copy: Google sign-in only works from the origins listed
    for our client ID, so a page on the bare domain would show a sign-in
    button that fails. CANONICAL_HOST names the one address to use."""

    def raw(self, server, method, path, host):
        import http.client
        port = int(server.base.rsplit(":", 1)[1])
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        self.addCleanup(conn.close)
        conn.request(method, path, body=b"{}" if method == "POST" else None,
                     headers={"Host": host,
                              "Content-Type": "application/json"})
        r = conn.getresponse()
        r.read()
        return r.status, r.getheader("Location")

    def setUp(self):
        env = mock.patch.dict("os.environ",
                              {"CANONICAL_HOST": "www.cabshare-iitgn.live"})
        env.start()
        self.addCleanup(env.stop)
        self.server = live(self, fresh())

    def test_the_bare_domain_redirects_keeping_the_path(self):
        code, where = self.raw(self.server, "GET", "/places?x=1",
                               "cabshare-iitgn.live")
        self.assertEqual(code, 301)
        self.assertEqual(where, "https://www.cabshare-iitgn.live/places?x=1")
        code, where = self.raw(self.server, "HEAD", "/", "CabShare-IITGN.live:443")
        self.assertEqual((code, where), (301, "https://www.cabshare-iitgn.live/"))

    def test_a_post_keeps_its_method_and_body(self):
        code, where = self.raw(self.server, "POST", "/signout",
                               "cabshare-iitgn.live")
        self.assertEqual(code, 308)
        self.assertEqual(where, "https://www.cabshare-iitgn.live/signout")

    def test_other_hosts_are_served_as_before(self):
        for host in ("www.cabshare-iitgn.live",
                     "cabsharing.azurewebsites.net", "localhost:8000",
                     "evil.example"):
            with self.subTest(host=host):
                code, where = self.raw(self.server, "GET", "/places", host)
                self.assertEqual((code, where), (200, None))

    def test_without_the_setting_nothing_redirects(self):
        with mock.patch.dict("os.environ", {"CANONICAL_HOST": ""}):
            code, _ = self.raw(self.server, "GET", "/places",
                               "cabshare-iitgn.live")
        self.assertEqual(code, 200)


class T15_SessionsAreStoredAndExpire(unittest.TestCase):
    """Issue #33: sessions lived in a Python dict - lost on every restart or
    redeploy, never expiring, and not shared between server instances."""

    def test_a_session_survives_a_restart(self):
        import os
        import tempfile
        path = tempfile.mktemp(suffix=".db")
        self.addCleanup(lambda: pathlib.Path(path).unlink(missing_ok=True))
        first = Store("sqlite://" + path, clock=lambda: NOW)
        self.addCleanup(first.db.close)
        first.sign_in("t", lambda t: claims(A))
        token = first.start_session(A)
        again = Store("sqlite://" + path, clock=lambda: NOW)   # a restart
        self.addCleanup(again.db.close)
        self.assertEqual(again.session_email(token), A)

    def test_a_session_expires(self):
        s = fresh(A)
        token = s.start_session(A)
        s.box["t"] = NOW + 14 * 24 * HOUR - 1
        self.assertEqual(s.session_email(token), A)
        s.box["t"] = NOW + 14 * 24 * HOUR
        self.assertIsNone(s.session_email(token))

    def test_unknown_and_ended_sessions_are_refused(self):
        s = fresh(A)
        self.assertIsNone(s.session_email("nope"))
        self.assertIsNone(s.session_email(""))
        token = s.start_session(A)
        s.end_session(token)
        self.assertIsNone(s.session_email(token))


class T1_SlowSignInBlocksNobody(unittest.TestCase):
    """Issue #33: the server handled one request at a time, so one slow call
    to Google (up to 5 s) froze the app for every other student."""

    def test_other_requests_are_answered_during_a_slow_sign_in(self):
        import time
        from app.server import serve
        def slow_google(token):
            time.sleep(1.5)
            return claims(token)
        httpd = serve(fresh(), verifier=slow_google)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        signin = urllib.request.Request(
            base + "/signin", method="POST",
            data=json.dumps({"token": A}).encode(),
            headers={"Content-Type": "application/json"})
        threading.Thread(target=lambda: urllib.request.urlopen(signin, timeout=5),
                         daemon=True).start()
        time.sleep(0.2)                        # the slow sign-in is now running
        started = time.monotonic()
        with urllib.request.urlopen(base + "/config", timeout=5) as r:
            self.assertEqual(r.status, 200)
        self.assertLess(time.monotonic() - started, 0.5)


class T1_NeverNonIitgnMembers(unittest.TestCase):
    def test_verified_iitgn_allowed(self):
        self.assertTrue(identity_allowed(claims(A)))
        s = fresh(A)
        self.assertEqual(s.profile(A)["email"], A)

    def test_outsiders_refused_and_nothing_stored(self):
        s = fresh()
        for bad in [claims("x@gmail.com"), claims(A, verified=False),
                    claims("x@iitgn.ac.in.example.com"),
                    claims("x@xiitgn.ac.in"), claims("@iitgn.ac.in"), {}]:
            self.assertFalse(identity_allowed(bad), bad)
            with self.assertRaises(AuthError):
                s.sign_in("token", lambda t, bad=bad: bad)
        self.assertEqual(count(s, "users"), 0)

    def test_missing_token(self):
        with self.assertRaises(AuthError):
            verify_token("", lambda t: claims(A))

    def test_personal_google_account_refused(self):
        """An IITGN address registered as a personal Google account has no
        Workspace `hd`, or a different one (issue #14)."""
        s = fresh()
        for bad in (claims(A, hd=None), claims(A, hd="gmail.com"),
                    claims(A, hd="iitgn.ac.in.example.com")):
            self.assertFalse(identity_allowed(bad), bad)
            with self.assertRaises(AuthError):
                s.sign_in("token", lambda t, bad=bad: bad)
        self.assertEqual(count(s, "users"), 0)

    def test_google_token_checks(self):
        """Only a Google-issued token for this app's client ID counts."""
        ok = auth.google_verifier("t", CLIENT_ID, lambda t: google())
        self.assertIs(ok["email_verified"], True)
        self.assertEqual(verify_token("t", lambda t: ok)["email"], A)
        for bad in (google(aud="someone-elses-app.apps.googleusercontent.com"),
                    google(aud=None), google(iss="https://evil.example.com"),
                    google(email_verified="false"), google(hd=None)):
            with self.assertRaises(AuthError, msg=bad):
                verify_token("t", lambda t, bad=bad: auth.google_verifier(
                    t, CLIENT_ID, lambda _t: bad))
        with self.assertRaises(AuthError):
            auth.google_verifier("t", "", lambda t: google())

    def test_live_sign_in_only_through_google(self):
        """The real server, no injected verifier: a token for another app or
        without `hd` gets no session, nor does a dev-style token even with
        DEV_AUTH=1 set; a good Google token does."""
        s = fresh()
        app = live(self, s, verifier=None)
        answers = {"good": google(), "other-app": google(aud="other-app"),
                   "no-hd": google(hd=None)}

        def fake_tokeninfo(token):
            if token not in answers:
                raise AuthError("Google could not verify this sign-in")
            return answers[token]

        env = {"GOOGLE_CLIENT_ID": CLIENT_ID, "DEV_AUTH": "1"}
        with mock.patch.dict("os.environ", env),                 mock.patch.object(auth, "tokeninfo", fake_tokeninfo):
            for token in ("other-app", "no-hd", "dev:x@iitgn.ac.in"):
                code, text = app.call("POST", "/signin", {"token": token})
                self.assertEqual(code, 401, f"{token}: {text}")
                self.assertNotIn("session", text)
            self.assertEqual(count(s, "users"), 0)
            code, text = app.call("POST", "/signin", {"token": "good"})
            self.assertEqual(code, 200, text)
            self.assertEqual(json.loads(text)["email"], A)
            config = json.loads(app.call("GET", "/config")[1])
        self.assertEqual(config, {"google_client_id": CLIENT_ID})

    def test_no_session_cannot_post(self):
        s = fresh()
        with self.assertRaises(Error):
            post(s, "nobody@iitgn.ac.in")
        self.assertEqual(count(s, "requests"), 0)

    def test_every_request_endpoint_needs_a_session(self):
        s = fresh(A)
        rid = post(s, A)
        app = live(self, s)
        calls = [("POST", "/requests", {"destination": "kudasan",
                                        "slots": [SLOT], "handbags": 0,
                                        "suitcases": 0}),
                 ("GET", "/requests", None),
                 ("GET", f"/requests/{rid}", None),
                 ("POST", f"/requests/{rid}/accept", {}),
                 ("POST", f"/requests/{rid}/cancel", {}),
                 ("GET", "/me", None),
                 ("POST", "/signout", {})]
        for session in (None, "made-up-token"):
            for method, path, body in calls:
                code, text = app.call(method, path, body, session)
                self.assertEqual(code, 401, f"{method} {path} -> {code} {text}")
        self.assertEqual(count(s, "requests"), 1)
        self.assertEqual(s.view(A, rid)["state"], "waiting")


class T2_PostWithSeveralSlots(unittest.TestCase):
    def test_two_slots_listed_as_waiting(self):
        s = fresh(A)
        post(s, A, slots=(LATER, SLOT))
        mine = s.my_requests(A)
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["state"], "waiting")
        self.assertEqual(mine[0]["slots"], [SLOT, LATER])

    def test_refusals(self):
        s = fresh(A)
        for slots in ((), (NOW - HOUR,), (SLOT, NOW - 1)):
            with self.assertRaises(Error):
                post(s, A, slots=slots)
        with self.assertRaises(Error):
            post(s, A, destination="mumbai")
        self.assertEqual(count(s, "requests"), 0)

    def test_refuses_slots_that_are_not_real_times(self):
        """Issue #22. NaN slipped through because every comparison against NaN
        is False, so `slot <= now` never caught it; the database then refused
        it as NULL and the request died with a crash instead of a refusal.
        Infinity was accepted outright and made a trip that can never reveal."""
        s = fresh(A)
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(Error):
                post(s, A, slots=(bad,))
        self.assertEqual(count(s, "requests"), 0)

    def test_refuses_absurdly_distant_slots(self):
        """Issue #22. 1e308 was accepted, parking a trip in the list forever."""
        s = fresh(A)
        for bad in (1e308, NOW + 60 * DAY):
            with self.assertRaises(Error):
                post(s, A, slots=(bad,))
        post(s, A, slots=(NOW + 29 * DAY,))        # just inside the limit
        self.assertEqual(count(s, "requests"), 1)

    def test_over_http(self):
        s = fresh()
        app = live(self, s)
        a = app.sign_in(A)
        code, text = app.call("POST", "/requests", {
            "destination": "airport", "direction": "to_campus",
            "slots": [SLOT, LATER], "handbags": 0, "suitcases": 1}, a)
        self.assertEqual(code, 201, text)
        body = json.loads(app.call("GET", "/requests", session=a)[1])
        self.assertEqual(body["requests"][0]["slots"], [SLOT, LATER])
        self.assertEqual(body["requests"][0]["state"], "waiting")


class T2_PostIsAllOrNothing(unittest.TestCase):
    """Issue #33: a write that fails halfway must leave nothing behind.

    On Postgres every statement committed on its own (autocommit); on SQLite a
    half-finished insert stayed in the open transaction and was committed by
    whatever wrote next. Either way a request could exist with no slots."""

    def test_failure_after_the_first_insert_leaves_no_request(self):
        s = fresh(A)
        def boom(rid):
            raise RuntimeError("simulated failure while grouping")
        real, s._place = s._place, boom
        with self.assertRaises(RuntimeError):
            post(s, A)
        s._place = real
        post(s, A, slots=(LATER,))               # an ordinary later write
        self.assertEqual(count(s, "requests"), 1)
        self.assertEqual(count(s, "request_slots"), 1)


class T2_SearchADestinationOrSayOtherPlace(unittest.TestCase):
    """#56 (Prof. Neeldhara): the destination list was a fixed scroll with no
    search and no way to name a place that is not on it. A rider can now
    search the list, and for a place not on it say where exactly they are
    going and pick the nearest listed stop. Matching, fares and check-in use
    that stop (T4, T18, T19); the exact place is a note the group can read."""

    def test_a_request_can_carry_where_exactly(self):
        s = fresh(A)
        rid = s.post_request(A, "kudasan", "from_campus", [SLOT], 0, 0,
                             place_note="  Infocity,   Sector 21 ")
        self.assertEqual(s.view(A, rid)["place_note"], "Infocity, Sector 21")

    def test_no_note_is_the_default(self):
        s = fresh(A)
        self.assertIsNone(s.view(A, post(s, A))["place_note"])
        rid = s.post_request(A, "kudasan", "from_campus", [SLOT + HOUR], 0, 0,
                             place_note="   ")
        self.assertIsNone(s.view(A, rid)["place_note"])

    def test_a_bad_note_is_refused_and_nothing_is_written(self):
        s = fresh(A)
        for bad in ("x" * 61, 42, ["Infocity"], "line\nbreak"):
            with self.subTest(note=bad):
                with self.assertRaises(Error):
                    s.post_request(A, "kudasan", "from_campus", [SLOT], 0, 0,
                                   place_note=bad)
        self.assertEqual(count(s, "requests"), 0)

    def test_riders_are_matched_by_the_stop_not_the_note(self):
        s = fresh(A, B)
        a = s.post_request(A, "kudasan", "from_campus", [SLOT], 0, 0,
                           place_note="Infocity")
        s.post_request(B, "kudasan", "from_campus", [SLOT], 0, 0)
        self.assertEqual(s.view(A, a)["state"], "grouped")

    def test_the_group_sees_the_note_but_never_who_wrote_it(self):
        s = fresh(A, B)
        s.post_request(A, "kudasan", "from_campus", [SLOT], 0, 0,
                       place_note="Infocity")
        s.post_request(B, "kudasan", "from_campus", [SLOT], 0, 0)
        trip = s.my_trips(B)["trips"][0]
        notes = [r.get("place_note") for r in trip["riders"]]
        self.assertIn("Infocity", notes)
        self.assertNotIn(A, json.dumps(trip))

    def test_a_waiting_request_shows_its_note(self):
        s = fresh(A)
        s.post_request(A, "kudasan", "from_campus", [SLOT], 0, 0,
                       place_note="Infocity")
        self.assertEqual(s.my_trips(A)["requests"][0]["place_note"], "Infocity")

    def test_http_carries_the_note(self):
        server = live(self, fresh())
        a = server.sign_in(A)
        code, text = server.call("POST", "/requests", {
            "destination": "kudasan", "slots": [SLOT], "handbags": 0,
            "suitcases": 0, "place_note": "Infocity"}, a)
        self.assertEqual(code, 201, text)
        self.assertEqual(json.loads(text)["place_note"], "Infocity")

    def test_the_page_searches_places_and_offers_other(self):
        page = (pathlib.Path(__file__).resolve().parent.parent
                / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="place-q"', page)
        self.assertIn('id="place-note"', page)
        self.assertIn("place_note: draft.place_note", page)


class T3_DeclareLuggage(unittest.TestCase):
    def test_missing_counts_refused(self):
        s = fresh(A)
        for handbags, suitcases in ((None, 0), (0, None), (None, None),
                                    (-1, 0), (0, -2)):
            with self.assertRaises(Error):
                s.post_request(A, "kudasan", "from_campus", [SLOT],
                               handbags, suitcases)
        self.assertEqual(count(s, "requests"), 0)

    def test_counts_stored(self):
        s = fresh(A)
        rid = post(s, A, handbags=2, suitcases=1)
        view = s.view(A, rid)
        self.assertEqual((view["suitcases"], view["handbags"]), (1, 2))


class T4_SystemFormsTheGroup(unittest.TestCase):
    def test_compatible_grouped(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        self.assertEqual(sorted(s.group_of(a)), sorted([a, b]))

    def test_incompatible_never_grouped(self):
        for other in (dict(destination="airport"),
                      dict(direction="to_campus"),
                      dict(slots=(LATER,))):
            s = fresh(A, B)
            a, b = post(s, A), post(s, B, **other)
            self.assertIsNone(s.group_of(a), other)
            self.assertIsNone(s.group_of(b), other)

    def test_no_endpoint_lists_other_students_requests(self):
        s = fresh()
        app = live(self, s)
        a, b = app.sign_in(A), app.sign_in(B)
        app.call("POST", "/requests", {"destination": "kudasan",
                                       "slots": [SLOT], "handbags": 0,
                                       "suitcases": 0}, a)
        body = json.loads(app.call("GET", "/requests", session=b)[1])
        self.assertEqual(body["requests"], [])
        for path in ("/slots", "/requests/all", "/requests/open", "/groups"):
            self.assertEqual(app.call("GET", path, session=b)[0], 404, path)


class T4_PickATimeNeverAPerson(unittest.TestCase):
    """The amended half of T4: choosing a departure time, not a person."""

    def test_lists_counts_only_and_hides_your_own(self):
        s = fresh(A, B, C, D)
        post(s, B)                                    # waiting alone at SLOT
        post(s, C, slots=(LATER,)); post(s, D, slots=(LATER,))
        mine = post(s, A, slots=(NOW + 9 * HOUR,))    # A's own, must not show
        slots = s.open_slots(A, "kudasan", "from_campus")
        self.assertEqual([o["departure"] for o in slots], [SLOT, LATER])
        self.assertEqual([o["riders"] for o in slots], [1, 2])
        text = repr(slots)
        for leak in ("@", "relay-", "bhav", "chit", "dev"):
            self.assertNotIn(leak, text)
        self.assertIsNotNone(mine)

    def test_joining_a_listed_time_lands_in_that_group(self):
        s = fresh(A, B, C)
        b, c = post(s, B, slots=(LATER,)), post(s, C, slots=(LATER,))
        a = post(s, A, slots=(LATER,))
        self.assertEqual(sorted(s.group_of(a)), sorted([a, b, c]))

    def test_full_cab_is_not_listed(self):
        s = fresh(A, B, C, D, E)
        for e in (B, C, D, E):
            post(s, e)
        self.assertEqual(s.open_slots(A, "kudasan", "from_campus"), [])

    def test_luggage_that_would_not_fit_is_not_listed(self):
        s = fresh(A, B, C)
        post(s, B, suitcases=2); post(s, C)
        self.assertEqual(
            s.open_slots(A, "kudasan", "from_campus", suitcases=2), [])
        self.assertEqual(
            len(s.open_slots(A, "kudasan", "from_campus", suitcases=1)), 1)

    def test_times_are_listed_until_they_leave(self):
        # T34 (Nov 2026): it used to stop 15 minutes before
        s = fresh(A, B)
        post(s, B)
        at(s, SLOT, 10)
        self.assertEqual([o["departure"] for o in
                          s.open_slots(A, "kudasan", "from_campus")], [SLOT])
        at(s, SLOT, 0)
        self.assertEqual(s.open_slots(A, "kudasan", "from_campus"), [])

    def test_other_destination_and_direction_not_listed(self):
        s = fresh(A, B, C)
        post(s, B, destination="airport")
        post(s, C, direction="to_campus")
        self.assertEqual(s.open_slots(A, "kudasan", "from_campus"), [])

    def test_bad_input_refused(self):
        s = fresh(A)
        for kw in (dict(destination="mumbai"), dict(direction="sideways"),
                   dict(suitcases=-1)):
            args = dict(destination="kudasan", direction="from_campus")
            args.update(kw)
            with self.assertRaises(Error):
                s.open_slots(A, **args)

    def test_over_http_needs_a_session(self):
        s = fresh()
        app = live(self, s)
        self.assertEqual(app.call(
            "GET", "/open-slots?destination=kudasan")[0], 401)
        a = app.sign_in(A)
        code, text = app.call(
            "GET", "/open-slots?destination=kudasan&direction=from_campus",
            session=a)
        self.assertEqual(code, 200, text)
        self.assertEqual(json.loads(text)["slots"], [])


class T4_MultiSlotEdgeCases(unittest.TestCase):
    """A request offers several times but rides at one. What happens to the
    people who joined one of those times when the plan changes."""

    NOON = SLOT + 3 * HOUR

    def test_grouping_at_one_time_withdraws_the_others(self):
        s = fresh(A, B, C)
        post(s, B, slots=(SLOT, self.NOON))
        post(s, A, slots=(self.NOON,))
        times = [o["departure"] for o in s.open_slots(C, "kudasan", "from_campus")]
        self.assertNotIn(SLOT, times)          # B's other time is gone

    def test_partner_leaves_and_you_are_told(self):
        s = fresh(A, B)
        b = post(s, B, slots=(SLOT, self.NOON))
        a = post(s, A, slots=(SLOT,))
        s.cancel(B, b)
        view = s.view(A, a)
        self.assertEqual(view["state"], "waiting")
        self.assertEqual(view["notice"], "partner_left")
        s.dismiss_notice(A, a)
        self.assertIsNone(s.view(A, a)["notice"])

    def test_displaced_and_told(self):
        s = fresh(A, B, C, D, E)
        set_score(s, B, 60)
        b = post(s, B)
        for e in (C, D, E):
            post(s, e)
        post(s, A)                             # a 100 takes the 60's seat
        self.assertEqual(s.view(B, b)["notice"], "displaced")

    def test_displaced_but_placed_again_is_told_it_moved(self):
        s = fresh(A, B, C, D, E, F)
        set_score(s, B, 60)
        b = post(s, B, slots=(SLOT, self.NOON))
        for e in (C, D, E):
            post(s, e)
        post(s, F, slots=(self.NOON,))         # someone B can ride with at noon
        post(s, A)
        view = s.view(B, b)
        self.assertEqual(view["state"], "grouped")
        self.assertEqual(view["notice"], "moved")

    def test_join_refuses_a_time_that_just_filled(self):
        s = fresh(A, B, C)
        post(s, B, slots=(SLOT, self.NOON))
        seen = [o["departure"] for o in s.open_slots(A, "kudasan", "from_campus")]
        self.assertIn(self.NOON, seen)          # A's list shows B at noon
        post(s, C, slots=(SLOT,))               # meanwhile C takes B at nine
        with self.assertRaises(Error):
            s.join_time(A, "kudasan", "from_campus", self.NOON)
        self.assertEqual(count(s, "requests"), 2)   # nothing left behind for A

    def test_join_an_open_time_lands_you_in_it(self):
        s = fresh(A, B)
        b = post(s, B, slots=(SLOT, self.NOON))
        a = s.join_time(A, "kudasan", "from_campus", self.NOON)
        self.assertEqual(sorted(s.group_of(a)), sorted([a, b]))

    def test_an_existing_database_gains_the_notice_column(self):
        import sqlite3, tempfile
        path = tempfile.mktemp(suffix=".db")
        self.addCleanup(lambda: pathlib.Path(path).unlink(missing_ok=True))
        old = sqlite3.connect(path)
        old.execute("CREATE TABLE requests (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "email TEXT NOT NULL, destination TEXT NOT NULL, "
                    "direction TEXT NOT NULL, handbags INTEGER NOT NULL, "
                    "suitcases INTEGER NOT NULL, state TEXT NOT NULL DEFAULT "
                    "'waiting', cab_id INTEGER, accepted INTEGER NOT NULL "
                    "DEFAULT 0, created REAL NOT NULL)")
        old.commit(); old.close()
        s = Store("sqlite://" + path, clock=lambda: NOW)
        self.addCleanup(s.db.close)
        s.sign_in("t", lambda t: claims(A))
        a = post(s, A)
        self.assertIsNone(s.view(A, a)["notice"])

    def test_join_over_http(self):
        s = fresh()
        app = live(self, s)
        sa, sb = app.sign_in(A), app.sign_in(B)
        app.call("POST", "/requests", {"destination": "kudasan",
                 "slots": [SLOT], "handbags": 0, "suitcases": 0}, sb)
        code, text = app.call("POST", "/join", {"destination": "kudasan",
                              "departure": SLOT}, sa)
        self.assertEqual(code, 201, text)
        self.assertEqual(json.loads(text)["state"], "grouped")
        code, _ = app.call("POST", "/join", {"destination": "kudasan",
                           "departure": SLOT + 9 * HOUR}, sa)
        self.assertEqual(code, 400)


class T5_NeverInTwoGroups(unittest.TestCase):
    def test_other_slots_released(self):
        s = fresh(A, B, C)
        a = post(s, A, slots=(SLOT, LATER))
        b = post(s, B, slots=(SLOT,))
        self.assertEqual(sorted(s.group_of(a)), sorted([a, b]))
        c = post(s, C, slots=(LATER,))
        self.assertIsNone(s.group_of(c))
        self.assertEqual(sorted(s.group_of(a)), sorted([a, b]))
        self.assertEqual(s.view(A, a)["group"]["departure"], SLOT)
        ids = [rid for g in s.groups() for rid in g]
        self.assertEqual(len(ids), len(set(ids)))


class T5_OnlyTheSameTimeClashes(unittest.TestCase):
    """T5 amended (Nov 2026): the 40-minute gap between one student's trips
    (#92, #108) is gone. Only a second trip at a time the student already
    holds is refused; how many they book is capped instead (below)."""

    def test_a_second_trip_at_the_same_time_is_refused(self):
        s = fresh(A, B, C)
        a1 = post(s, A)
        post(s, B)
        self.assertIsNotNone(s._row(a1)["cab_id"])
        before = count(s, "requests")
        with self.assertRaises(Error):
            post(s, A, slots=(SLOT,), destination="airport")
        self.assertEqual(count(s, "requests"), before)
        post(s, C, slots=(SLOT,), destination="airport")
        with self.assertRaises(Error):            # joining is refused too
            s.join_time(A, "airport", "from_campus", SLOT)
        self.assertNotIn(SLOT, [r["departure"] for r in s.browse(A)])
        self.assertEqual(count(s, "requests"), before + 1)

    def test_a_trip_a_minute_apart_is_allowed(self):
        s = fresh(A, B)
        post(s, A)
        for gap in (MIN, -MIN, 39 * MIN):
            later = post(s, A, slots=(SLOT + gap,), destination="airport")
            self.assertEqual(s._row(later)["state"], "waiting")


class T5_BookingLimits(unittest.TestCase):
    """T5 amended (Nov 2026): a student books (posts or joins) at most 5 rides
    in any 10 minutes and 10 in any hour; cancelled bookings count too."""

    def book(self, s, n, start=0):
        return [post(s, A, slots=(SLOT + (start + i) * HOUR,))
                for i in range(n)]

    def test_the_limits_are_five_in_ten_minutes_and_ten_in_an_hour(self):
        self.assertEqual(BOOKING_LIMITS, ((10 * MIN, 5), (HOUR, 10)))

    def test_a_sixth_booking_in_ten_minutes_is_refused(self):
        s = fresh(A)
        self.book(s, 5)
        with self.assertRaises(Error) as e:
            post(s, A, slots=(SLOT + 20 * HOUR,))
        self.assertIn("5 rides in 10 minutes", str(e.exception))
        self.assertEqual(count(s, "requests"), 5)
        s.box["t"] += 10 * MIN + 1                # the window has moved on
        post(s, A, slots=(SLOT + 20 * HOUR,))
        self.assertEqual(count(s, "requests"), 6)

    def test_an_eleventh_booking_in_an_hour_is_refused(self):
        s = fresh(A)
        self.book(s, 5)
        s.box["t"] += 11 * MIN
        self.book(s, 5, start=5)
        s.box["t"] += 11 * MIN                    # 10 minutes are clear again
        with self.assertRaises(Error) as e:
            post(s, A, slots=(SLOT + 20 * HOUR,))
        self.assertIn("10 rides in an hour", str(e.exception))
        s.box["t"] = NOW + HOUR + 1               # the first five are past an hour
        post(s, A, slots=(SLOT + 20 * HOUR,))
        self.assertEqual(count(s, "requests"), 11)

    def test_cancelled_bookings_still_count(self):
        s = fresh(A)
        for rid in self.book(s, 5):
            s.cancel(A, rid)
        with self.assertRaises(Error):
            post(s, A, slots=(SLOT + 20 * HOUR,))

    def test_joining_counts_as_a_booking(self):
        s = fresh(A, B)
        post(s, B, slots=(SLOT + 20 * HOUR,))
        self.book(s, 5)
        with self.assertRaises(Error):
            s.join_time(A, "kudasan", "from_campus", SLOT + 20 * HOUR)
        self.assertEqual(count(s, "requests"), 6)

    def test_other_students_are_not_limited(self):
        s = fresh(A, B)
        self.book(s, 5)
        post(s, B, slots=(SLOT + 20 * HOUR,))


class T6_GroupFitsOneCab(unittest.TestCase):
    def test_suitcases(self):
        s = fresh(A, B, C)
        a = post(s, A, suitcases=2)
        post(s, B)
        c = post(s, C, suitcases=2)
        self.assertNotIn(c, s.group_of(a))

    def test_at_most_four(self):
        s = fresh(A, B, C, D, E)
        for e in (A, B, C, D, E):
            post(s, e)
        for g in s.groups():
            self.assertLessEqual(len(g), matching.MAX_SEATS)
        self.assertEqual(sum(len(g) for g in s.groups()), 4)

    def test_limits(self):
        Req = matching.Req
        self.assertFalse(matching.fits(
            [Req(i, "kudasan", "from_campus", [SLOT]) for i in range(5)]))
        self.assertFalse(matching.fits(
            [Req(1, "kudasan", "from_campus", [SLOT], handbags=3),
             Req(2, "kudasan", "from_campus", [SLOT], handbags=2)]))
        self.assertTrue(matching.fits(
            [Req(1, "kudasan", "from_campus", [SLOT], handbags=4, suitcases=3)]))


class T22_VehicleAndPeopleTravelling(unittest.TestCase):
    """T22 (#57): a rider says which vehicle - cab or auto - and how many
    people travel on the request (a friend already coming takes a seat).
    Requests share only the same vehicle, and a group's people, not its
    requests, never exceed that vehicle's seats."""

    def post(self, s, email, party=1, vehicle="cab", suitcases=0, handbags=0,
             slots=(SLOT,)):
        return s.post_request(email, "kudasan", "from_campus", list(slots),
                              handbags, suitcases, party=party,
                              vehicle=vehicle)

    def test_the_defaults_are_one_person_in_a_cab(self):
        s = fresh(A)
        v = s.view(A, post(s, A))
        self.assertEqual((v["party"], v["vehicle"]), (1, "cab"))

    def test_a_cab_and_an_auto_are_never_grouped(self):
        s = fresh(A, B)
        a = self.post(s, A, vehicle="cab")
        b = self.post(s, B, vehicle="auto")
        self.assertEqual(s.view(A, a)["state"], "waiting")
        self.assertEqual(s.view(B, b)["state"], "waiting")

    def test_two_autos_share(self):
        s = fresh(A, B)
        a = self.post(s, A, vehicle="auto")
        self.post(s, B, vehicle="auto")
        self.assertEqual(s.view(A, a)["state"], "grouped")

    def test_seats_count_people_not_requests(self):
        s = fresh(A, B, C)
        a = self.post(s, A, party=2)
        self.post(s, B, party=2)            # 2 + 2 = 4 people: one full cab
        g = s.view(A, a)["group"]
        self.assertEqual(g["riders"], 4)
        c = self.post(s, C)                 # a fifth person does not fit
        self.assertEqual(s.view(C, c)["state"], "waiting")

    def test_a_party_too_big_to_share_with_is_never_grouped_over(self):
        s = fresh(A, B)
        a = self.post(s, A, party=3)        # 3 of 4 cab seats
        b = self.post(s, B, party=2)        # 3 + 2 > 4
        self.assertEqual(s.view(A, a)["state"], "waiting")
        self.assertEqual(s.view(B, b)["state"], "waiting")

    def test_an_auto_takes_three_people_and_one_suitcase(self):
        s = fresh(A, B, C)
        a = self.post(s, A, vehicle="auto", party=2)
        self.post(s, B, vehicle="auto")     # 3 people: full
        c = self.post(s, C, vehicle="auto")
        self.assertEqual(s.view(A, a)["group"]["riders"], 3)
        self.assertEqual(s.view(C, c)["state"], "waiting")
        s2 = fresh(A, B)
        x = self.post(s2, A, vehicle="auto", suitcases=1)
        self.post(s2, B, vehicle="auto", suitcases=1)   # 2 > 1 suitcase
        self.assertEqual(s2.view(A, x)["state"], "waiting")

    def test_bad_values_are_refused(self):
        s = fresh(A)
        for kw in (dict(party=0), dict(party=4), dict(party=2.5),
                   dict(party=True), dict(party="two"),
                   dict(vehicle="auto", party=3), dict(vehicle="bike"),
                   dict(vehicle="auto", suitcases=2),
                   dict(vehicle="auto", handbags=4)):
            with self.subTest(**kw):
                with self.assertRaises(Error):
                    self.post(s, A, **kw)
        self.assertEqual(count(s, "requests"), 0)

    def test_open_times_count_people_and_match_the_vehicle(self):
        s = fresh(A, B, C)
        self.post(s, A, party=2)
        self.assertEqual(
            [o["seats_left"] for o in s.open_slots(B, "kudasan", "from_campus",
                                                   0, 0, party=1)], [1])
        self.assertEqual(s.open_slots(B, "kudasan", "from_campus", 0, 0,
                                      party=3), [])       # 2 + 3 > 4 seats
        self.assertEqual(s.open_slots(B, "kudasan", "from_campus", 0, 0,
                                      vehicle="auto"), [])

    def test_joining_carries_party_and_vehicle(self):
        s = fresh(A, B)
        self.post(s, A, vehicle="auto")
        b = s.join_time(B, "kudasan", "from_campus", SLOT, 0, 0,
                        party=2, vehicle="auto")
        v = s.view(B, b)
        self.assertEqual((v["state"], v["party"], v["vehicle"]),
                         ("grouped", 2, "auto"))
        self.assertEqual(v["group"]["riders"], 3)

    def test_http_and_the_vehicles_endpoint(self):
        server = live(self, fresh())
        a = server.sign_in(A)
        code, text = server.call("POST", "/requests", {
            "destination": "kudasan", "slots": [SLOT], "handbags": 0,
            "suitcases": 0, "party": 2, "vehicle": "auto"}, a)
        self.assertEqual(code, 201, text)
        v = json.loads(text)
        self.assertEqual((v["party"], v["vehicle"]), (2, "auto"))
        cfg = json.loads(server.call("GET", "/vehicles")[1])
        self.assertEqual(cfg["vehicles"]["cab"],
                         {"seats": 4, "suitcases": 3, "handbags": 4})
        self.assertEqual(cfg["vehicles"]["auto"],
                         {"seats": 3, "suitcases": 1, "handbags": 3})

    def test_an_existing_database_gains_party_and_vehicle(self):
        """The live database already has trips. They must keep working and
        read as one person in a cab, with no manual migration."""
        import sqlite3, tempfile
        path = tempfile.mktemp(suffix=".db")
        self.addCleanup(lambda: pathlib.Path(path).unlink(missing_ok=True))
        old = sqlite3.connect(path)
        old.execute("CREATE TABLE requests (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "email TEXT NOT NULL, destination TEXT NOT NULL, "
                    "direction TEXT NOT NULL, handbags INTEGER NOT NULL, "
                    "suitcases INTEGER NOT NULL, state TEXT NOT NULL DEFAULT "
                    "'waiting', cab_id INTEGER, accepted INTEGER NOT NULL "
                    "DEFAULT 0, created REAL NOT NULL)")
        old.execute("INSERT INTO requests(email,destination,direction,handbags,"
                    "suitcases,created) VALUES(?,'kudasan','from_campus',0,0,?)",
                    (A, NOW))
        old.commit(); old.close()
        s = Store("sqlite://" + path, clock=lambda: NOW)
        self.addCleanup(s.db.close)
        s.sign_in("t", lambda t: claims(A))
        v = s.view(A, 1)
        self.assertEqual((v["party"], v["vehicle"]), (1, "cab"))

    def test_my_trips_shows_vehicle_and_people(self):
        s = fresh(A, B, C)
        self.post(s, A, vehicle="auto", party=2)
        c = self.post(s, C, vehicle="cab", slots=(SLOT + HOUR,))
        self.post(s, B, vehicle="auto")
        over = s.my_trips(A)
        trip = over["trips"][0]
        self.assertEqual((trip["vehicle"], trip["people"]), ("auto", 3))
        you = [r for r in trip["riders"] if r["you"]][0]
        self.assertEqual(you["party"], 2)
        waiting = s.my_trips(C)["requests"][0]
        self.assertEqual((waiting["vehicle"], waiting["party"]), ("cab", 1))

    def test_a_party_pays_a_share_for_each_person(self):
        """T19's split counts people: a rider with a friend pays two shares,
        and every share still adds up to the fare."""
        from app import fares
        s = fresh(A, B)
        a = self.post(s, A, party=2)
        b = self.post(s, B)
        fa = s.my_trips(A)["trips"][0]["fare"]
        fb = s.my_trips(B)["trips"][0]["fare"]
        each = fares.split(fa["total"], 3)
        self.assertEqual(fa["riders"], 3)
        self.assertEqual(fa["your_share"] + fb["your_share"], fa["total"])
        self.assertEqual(sorted([fa["your_share"], fb["your_share"]]),
                         sorted([each[0] + each[1], each[2]]))

    def test_a_waiting_auto_shows_the_share_in_a_full_auto(self):
        from app import fares
        s = fresh(A)
        self.post(s, A, vehicle="auto")
        f = s.my_trips(A)["requests"][0]["fare"]
        self.assertEqual(f["full_cab_share"], fares.split(f["total"], 3)[-1])

    def test_the_final_regroup_keeps_vehicles_apart_and_counts_people(self):
        """T20 regroups everyone at the freeze; it must still obey T22."""
        s = fresh(A, B, C)
        a = self.post(s, A, vehicle="auto")
        b = self.post(s, B, vehicle="cab")
        c = self.post(s, C, party=3, vehicle="cab", slots=(SLOT,))
        at(s, SLOT, 15)
        s.my_trips(A)                          # the regroup runs on a read
        states = {e: s.view(e, r)["state"] for e, r in ((A, a), (B, b), (C, c))}
        self.assertEqual(states[A], "waiting")  # no other auto
        # B (1) + C (3) = 4 people: exactly one cab; never with the auto
        self.assertEqual((states[B], states[C]), ("grouped", "grouped"))
        self.assertEqual(s.view(B, b)["group"]["riders"], 4)

    def test_the_page_asks_for_vehicle_and_people(self):
        page = (pathlib.Path(__file__).resolve().parent.parent
                / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-vehicle="auto"', page)
        self.assertIn('data-more="party"', page)
        self.assertIn("party: draft.party", page)


class T7_HighCredibilityTogether(unittest.TestCase):
    def check(self, order):
        s = fresh(A, B, C, D, E)
        set_score(s, E, 60)
        ids = {e: post(s, e) for e in order}
        group = s.group_of(ids[A])
        self.assertEqual(sorted(group), sorted(ids[e] for e in (A, B, C, D)))
        self.assertNotIn(ids[E], group)

    def test_low_score_posted_first(self):
        self.check((E, A, B, C, D))

    def test_low_score_posted_last(self):
        self.check((A, B, C, D, E))

    def test_freed_seat_goes_to_the_most_credible_waiting_rider(self):
        """`by_credibility` is what orders candidates for a freed seat, but the
        checks above pass even with it sorted backwards: riders are placed one
        at a time as they post, a full cab is never re-sorted, and displacement
        goes through `weakest()` instead.

        It only decides anything when two waiting riders compete for one seat.
        Getting two riders to *wait* takes luggage: three suitcases each means
        they cannot share a cab with one another (6 > MAX_SUITCASES) while
        either one still fits beside the empty-handed four (T7)."""
        s = fresh(A, B, C, D, E, F)
        for e in (A, B, C, D):                  # T21: the start is no longer 100
            set_score(s, e, 100)
        ids = {e: post(s, e) for e in (A, B, C, D)}       # four 100s, no bags
        set_score(s, E, 50)
        set_score(s, F, 90)
        ids[E] = post(s, E, suitcases=matching.MAX_SUITCASES)
        ids[F] = post(s, F, suitcases=matching.MAX_SUITCASES)
        self.assertIsNone(s.group_of(ids[E]), "E should be waiting, not paired")
        self.assertIsNone(s.group_of(ids[F]), "F should be waiting, not paired")

        s.cancel(D, ids[D])                               # frees one seat
        group = s.group_of(ids[A])
        self.assertIn(ids[F], group, "the 90 should take the freed seat")
        self.assertNotIn(ids[E], group, "the 50 should still be waiting")


class T23_ClearPastTripsAndConfirmCancel(unittest.TestCase):
    """T23 (asked for by the SeshX testers): My trips kept every past ride and
    every unmatched request for ever, and one tap on Cancel cancelled at once.
    A student can clear their finished history, and every cancel asks first."""

    def setUp(self):
        self.s = fresh(A, B, C)

    def past_ids(self, email):
        return [x["request"] for x in self.s.my_trips(email)["past"]]

    def ride(self, slot):
        a = post(self.s, A, slots=(slot,))
        b = post(self.s, B, slots=(slot,))
        return a, b

    def test_clearing_hides_finished_rides_and_expired_requests(self):
        s = self.s
        a, b = self.ride(SLOT)                       # a ride that settles
        lone = post(s, A, slots=(SLOT + 2 * HOUR,))  # nobody joins: expires
        s.box["t"] = SLOT + 5 * HOUR                 # both over; ride settled
        self.assertEqual(sorted(self.past_ids(A)), sorted([a, lone]))
        self.assertEqual(s.clear_history(A), 2)
        self.assertEqual(self.past_ids(A), [])
        self.assertEqual(self.past_ids(A), [])       # stays cleared on reload

    def test_a_ride_still_to_settle_is_kept(self):
        s = self.s
        a, b = self.ride(SLOT)
        s.box["t"] = SLOT + MIN                      # left, not yet settled
        self.assertEqual(s.clear_history(A), 0)
        self.assertEqual(self.past_ids(A), [a])      # can still confirm/report
        s.confirm_ride(A, a)

    def test_upcoming_and_waiting_trips_are_never_cleared(self):
        s = self.s
        a, b = self.ride(SLOT)
        w = post(s, C, slots=(SLOT + HOUR,))
        s.clear_history(A)
        s.clear_history(C)
        self.assertEqual([t["request"] for t in s.my_trips(A)["trips"]], [a])
        self.assertEqual([r["request"] for r in s.my_trips(C)["requests"]], [w])

    def test_only_your_own_history_and_never_your_score(self):
        s = self.s
        a, b = self.ride(SLOT)
        at(s, SLOT, 60)
        s.cancel(A, a)                               # late cancel: -10
        score = s.score(A)
        log = s.profile(A)["credibility"]["history"]
        s.box["t"] = SLOT + 5 * HOUR
        s.clear_history(A)
        self.assertEqual(s.score(A), score)
        self.assertEqual(s.profile(A)["credibility"]["history"], log)
        self.assertNotEqual(self.past_ids(B), [])    # B's no-match is still B's

    def test_http_needs_a_session(self):
        server = live(self, fresh())
        a = server.sign_in(A)
        self.assertEqual(server.call("POST", "/history/clear", {})[0], 401)
        code, text = server.call("POST", "/history/clear", {}, a)
        self.assertEqual((code, json.loads(text)), (200, {"cleared": 0}))

    def test_the_page_offers_clear_and_confirms_every_cancel(self):
        page = (pathlib.Path(__file__).resolve().parent.parent
                / "index.html").read_text(encoding="utf-8")
        self.assertIn("data-clear-history", page)
        self.assertIn("'/history/clear'", page)
        handler = page[page.index("$$('#trips [data-cancel]')"):]
        handler = handler[:handler.index("}));")]
        # a confirm on every cancel, not only behind the late-cancel check
        self.assertRegex(handler, r"if \(!confirm\(")
        self.assertNotRegex(handler, r"b\.dataset\.late && !confirm")


class T8_RearrangeUntilReveal(unittest.TestCase):
    def full_group_with_a_60(self):
        s = fresh(A, B, C, D, E)
        set_score(s, E, 60)
        ids = {e: post(s, e) for e in (E, A, B, C)}
        self.assertEqual(len(s.group_of(ids[E])), 4)
        return s, ids

    def test_swap_an_hour_before(self):
        s, ids = self.full_group_with_a_60()
        at(s, SLOT, 60)
        d = post(s, D)
        self.assertIn(d, s.group_of(ids[A]))
        self.assertEqual(s.view(E, ids[E])["state"], "waiting")

    def test_fixed_ten_minutes_before(self):
        s, ids = self.full_group_with_a_60()
        before = sorted(s.group_of(ids[A]))
        at(s, SLOT, 10)
        d = post(s, D)
        self.assertEqual(sorted(s.group_of(ids[A])), before)
        self.assertIsNone(s.group_of(d))


class T9_NeverRevealedEarly(unittest.TestCase):
    def setUp(self):
        self.s = fresh(A, B)
        self.a, self.b = post(self.s, A), post(self.s, B)

    def hidden(self, view):
        self.assertFalse(view["group"]["revealed"])
        self.assertEqual(view["group"]["partners"], [])
        self.assertNotIn("bhav", repr(view))
        self.assertNotIn(self.s._handle(B), repr(view))

    def test_everyone_accepted_an_hour_before(self):
        at(self.s, SLOT, 60)
        self.s.accept(A, self.a)
        self.s.accept(B, self.b)
        view = self.s.view(A, self.a)
        self.hidden(view)
        self.assertEqual(view["group"]["riders"], 2)

    def test_fifteen_minutes_with_nobody_tapping_accept(self):
        """T9 amended: there is no Accept step; a seat is accepted when it
        is taken, so at 15 minutes everyone in the cab is revealed."""
        at(self.s, SLOT, 15)
        view = self.s.view(A, self.a)
        self.assertTrue(view["group"]["revealed"])
        self.assertEqual(view["group"]["partners"],
                         [{"name": "bhav", "contact": self.s._handle(B)}])

    def test_a_rider_seated_by_the_final_regroup_is_revealed_too(self):
        s = fresh(A, B, C, D, E)
        set_score(s, E, 40)
        ids = {e: post(s, e) for e in (E, A, B, C)}
        at(s, SLOT, 60)
        post(s, D)                                  # E is pushed out (T8)
        at(s, SLOT, 15)
        s.regroup_due()                             # and seated again (T20)
        self.assertTrue(s.view(E, ids[E])["group"]["revealed"])

    def test_fifteen_minutes_all_accepted(self):
        self.s.accept(A, self.a)
        self.s.accept(B, self.b)
        at(self.s, SLOT, 15)
        view = self.s.view(A, self.a)
        self.assertTrue(view["group"]["revealed"])
        self.assertEqual(view["group"]["partners"],
                         [{"name": "bhav", "contact": self.s._handle(B)}])


class T9_AHandleNeverLinksTwoRides(unittest.TestCase):
    """Issue #89: one handle for every ride let a co-rider who saw your name
    beside it at one reveal recognise you in every later ride, long before
    that ride's reveal."""

    @staticmethod
    def handles(*things):
        import re
        return set(re.findall(r"relay-[0-9a-f]+",
                              json.dumps(things, default=str)))

    def test_riders_grouped_again_get_handles_never_seen_before(self):
        s = fresh(A, B)
        a1, b1 = post(s, A), post(s, B)
        s.send_message(B, b1, "first ride")
        at(s, SLOT, 10)                        # the first reveal
        view1 = s.view(A, a1)
        self.assertEqual(view1["group"]["partners"][0]["name"], "bhav")
        first = self.handles(view1, s.my_trips(A), s.messages(A, a1),
                             s.notifications(A))
        self.assertTrue(first)

        second = SLOT + 2 * DAY                # grouped together again
        a2 = post(s, A, slots=(second,))
        b2 = post(s, B, slots=(second,))
        cab2 = s._row(a2)["cab_id"]
        self.assertEqual(cab2, s._row(b2)["cab_id"])
        s.send_message(B, b2, "hi")
        at(s, second, 120)                     # well before its reveal
        view2 = s.view(A, a2)
        self.assertFalse(view2["group"]["revealed"])
        news = [n for n in s.notifications(A)["notifications"]
                if n["trip"] == cab2]
        cards = [c for c in s.my_trips(A)["trips"] if c["trip"] == cab2]
        self.assertTrue(news and cards)
        later = self.handles(view2, s.messages(A, a2), news, cards)
        self.assertTrue(later)                 # B's message shows a handle
        self.assertEqual(later & first, set())


class T9_GenderIsOptionalAndRevealedOnlyWithTheName(unittest.TestCase):
    """#55 (Prof. Neeldhara) and the SeshX testers asked for a profile with
    details such as gender; our survey's top worries were safety and not
    knowing the other passengers. A student may say their gender in Settings.
    It is optional, and a co-rider sees it only when they see the name: after
    everyone accepted and within 15 minutes of the slot (T9). No phone number
    is collected; riders reach each other through the relay chat (T10, T16)."""

    def group(self, s):
        a, b = post(s, A), post(s, B)
        s.accept(A, a)
        s.accept(B, b)
        return a, b

    def test_it_is_optional_and_can_be_changed_or_removed(self):
        s = fresh(A)
        self.assertIsNone(s.profile(A)["gender"])
        s.set_gender(A, "woman")
        self.assertEqual(s.profile(A)["gender"], "woman")
        s.set_gender(A, None)
        self.assertIsNone(s.profile(A)["gender"])

    def test_only_the_offered_choices(self):
        s = fresh(A)
        for bad in ("female ", "robot", 3, True, ["woman"]):
            with self.subTest(value=bad):
                with self.assertRaises(Error):
                    s.set_gender(A, bad)
        for good in ("woman", "man", "non_binary"):
            s.set_gender(A, good)

    def test_never_shown_before_the_reveal(self):
        s = fresh(A, B)
        s.set_gender(A, "woman")
        a, b = self.group(s)
        at(s, SLOT, 60)                          # accepted, but an hour out
        self.assertNotIn("woman", json.dumps(s.my_trips(B)))
        self.assertNotIn("woman", json.dumps(s.view(B, b)))

    def test_shown_with_the_name_after_the_reveal(self):
        s = fresh(A, B)
        s.set_gender(A, "woman")
        a, b = self.group(s)
        at(s, SLOT, 10)
        partner = s.view(B, b)["group"]["partners"][0]
        self.assertEqual(partner["gender"], "woman")
        riders = s.my_trips(B)["trips"][0]["riders"]
        other = [r for r in riders if not r["you"]][0]
        self.assertEqual((other["name"], other["gender"]), ("asha", "woman"))

    def test_left_out_when_not_given(self):
        s = fresh(A, B)
        a, b = self.group(s)
        at(s, SLOT, 10)
        self.assertNotIn("gender", s.view(B, b)["group"]["partners"][0])

    def test_http_needs_a_session_and_no_phone_is_asked(self):
        server = live(self, fresh())
        a = server.sign_in(A)
        self.assertEqual(server.call("POST", "/me/gender", {"gender": "man"})[0], 401)
        code, text = server.call("POST", "/me/gender", {"gender": "man"}, a)
        self.assertEqual((code, json.loads(text)["gender"]), (200, "man"))
        page = (pathlib.Path(__file__).resolve().parent.parent
                / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-gender="non_binary"', page)
        self.assertNotIn('type="tel"', page)


class T10_NeverRawPhone(unittest.TestCase):
    def test_store(self):
        s = fresh(A, B)
        s.db.execute("UPDATE users SET phone=? WHERE email=?", ("9876543210", B))
        a, b = post(s, A), post(s, B)
        s.accept(A, a)
        s.accept(B, b)
        at(s, SLOT, 10)
        view = s.view(A, a)
        partner = view["group"]["partners"][0]
        self.assertEqual(set(partner), {"name", "contact"})
        self.assertTrue(partner["contact"].startswith("relay-"))
        self.assertNotIn("9876543210", repr(view))

    def test_no_http_response_carries_the_raw_phone(self):
        s = fresh()
        app = live(self, s)
        a, b = app.sign_in(A), app.sign_in(B)
        s.db.execute("UPDATE users SET phone=? WHERE email=?", ("9876543210", A))
        s.db.execute("UPDATE users SET phone=? WHERE email=?", ("9123456780", B))
        trip = {"destination": "kudasan", "slots": [SLOT], "handbags": 0,
                "suitcases": 0}
        ra = json.loads(app.call("POST", "/requests", trip, a)[1])["request"]
        rb = json.loads(app.call("POST", "/requests", trip, b)[1])["request"]
        app.call("POST", f"/requests/{ra}/accept", {}, a)
        app.call("POST", f"/requests/{rb}/accept", {}, b)
        at(s, SLOT, 10)
        bodies = [app.call("GET", "/requests", session=a)[1],
                  app.call("GET", f"/requests/{ra}", session=a)[1],
                  app.call("GET", f"/requests/{rb}", session=b)[1],
                  app.call("GET", "/me", session=a)[1]]
        for body in bodies:
            self.assertNotIn("9876543210", body)
            self.assertNotIn("9123456780", body)
        self.assertIn(s._handle(B), bodies[1])
        self.assertIn(s._handle(A), bodies[2])

    def test_handle_is_stable(self):
        s = fresh(A, B)
        self.assertEqual(s._handle(A), s._handle(A))     # stable per account
        self.assertNotEqual(s._handle(A), s._handle(B))

    def test_an_existing_database_gains_the_handle_column(self):
        """The live database was created before `handle` existed. Without a
        migration, merging this would break every reveal on deploy."""
        import sqlite3, tempfile
        path = tempfile.mktemp(suffix=".db")
        self.addCleanup(lambda: pathlib.Path(path).unlink(missing_ok=True))
        old = sqlite3.connect(path)
        old.execute("CREATE TABLE users (email TEXT PRIMARY KEY, name TEXT "
                    "NOT NULL, phone TEXT NOT NULL, score REAL NOT NULL)")
        old.execute("INSERT INTO users VALUES (?, 'asha', '0', 100)", (A,))
        old.commit(); old.close()
        s = Store("sqlite://" + path, clock=lambda: NOW)
        self.addCleanup(s.db.close)
        self.assertTrue(s._handle(A).startswith("relay-"))

    def test_handle_cannot_be_derived_from_the_address(self):
        """A hash of the email looked masked but was not: IITGN addresses have
        a predictable shape, so hashing guesses until one matched named the
        partner in under a millisecond. The handle must carry no information
        about the account, so the same address gets different handles in
        different deployments."""
        # two separate databases, i.e. two deployments; fresh() would share
        # one database when DATABASE_URL points at Postgres
        one, two = (Store("sqlite://:memory:", clock=lambda: NOW) for _ in range(2))
        for s in (one, two):
            s.sign_in("t", lambda t: claims(A))
        self.assertNotEqual(one._handle(A), two._handle(A))
        self.assertNotIn("asha", one._handle(A))


class Page_RideHistoryHasItsOwnPage(unittest.TestCase):
    """#58 (Prof. Neeldhara): "separate pages for available rides and ride
    history". Available rides are the front-page feed (T24). Past rides now
    live on their own Ride history page, opened from My trips, so My trips
    is only what is still to come."""

    def page(self):
        return (pathlib.Path(__file__).resolve().parent.parent
                / "index.html").read_text(encoding="utf-8")

    def render_trips(self):
        page = self.page()
        body = page[page.index("function renderTrips(){"):]
        return body[:body.index("\nfunction ")]

    def test_my_trips_links_to_history_instead_of_listing_it(self):
        body = self.render_trips()
        self.assertIn("data-history", body)
        main = body[body.index("? updates"):]
        main = main[:main.index("renderDetail();")]
        self.assertNotIn("mine.past.map", main)      # past rides are not inline

    def test_the_history_page_lists_past_rides_with_clear_and_a_way_back(self):
        body = self.render_trips()
        page = body[body.index("if (historyOpen)"):]
        self.assertIn("mine.past.map", page)
        self.assertIn("data-clear-history", page)
        self.assertIn("data-history-close", page)

    def test_the_my_trips_tab_returns_from_history(self):
        page = self.page()
        handler = page[page.index("$('#tab-trips').addEventListener"):]
        handler = handler[:handler.index("});")]
        self.assertIn("historyOpen = false", handler)


class T11_CancelWindow(unittest.TestCase):
    def test_free_three_hours_before(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        at(s, SLOT, 180)
        self.assertEqual(s.cancel(A, a), "cancelled")
        self.assertEqual(s.view(A, a)["state"], "cancelled")
        self.assertEqual(s.score(A), credibility.START)

    def test_late_cancel_costs_and_reopens_the_seat(self):
        s = fresh(A, B, C, D, E)
        ids = {e: post(s, e) for e in (A, B, C, E)}
        d = post(s, D)                       # fifth: waits for a seat
        self.assertIsNone(s.group_of(d))
        at(s, SLOT, 60)
        s.cancel(A, ids[A])
        self.assertEqual(s.score(A), credibility.START - 10)
        group = s.group_of(ids[B])
        self.assertEqual(sorted(group), sorted([ids[B], ids[C], ids[E], d]))
        self.assertNotIn(ids[A], group)

    def test_ten_minutes_before_is_allowed_and_costs_ten(self):
        # T11 amended by T34 (Nov 2026): it used to be refused
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        at(s, SLOT, 10)
        self.assertEqual(s.cancel(A, a), "cancelled")
        self.assertEqual(s.score(A), credibility.START - 10)
        self.assertEqual(s.view(B, b)["state"], "waiting")   # cab of one ends

    def test_waiting_request_cancels_free_and_never_matches(self):
        s = fresh(A, B)
        a = post(s, A)
        at(s, SLOT, 30)
        s.cancel(A, a)
        self.assertEqual(s.score(A), credibility.START)
        at(s, SLOT, 120)
        b = post(s, B)
        self.assertIsNone(s.group_of(b))

    def test_window_constants(self):
        self.assertEqual(FREE_CANCEL_BEFORE, 2 * HOUR)
        self.assertEqual(REVEAL_BEFORE, 15 * MIN)


class T11_CancelBoundariesExactly(unittest.TestCase):
    """Issue #32: the edges of the T11 window. Changing `<=` to `<` at either
    edge used to leave the whole suite passing."""

    def grouped(self):
        s = fresh(A, B, C)
        return s, post(s, A), post(s, B), post(s, C)

    def test_at_departure_is_refused(self):
        # T11 amended by T34 (Nov 2026): the refusal moved from 15 minutes
        # before to the moment the ride leaves
        s, a, _, _ = self.grouped()
        s.box["t"] = SLOT
        with self.assertRaises(Error):
            s.cancel(A, a)
        s.box["t"] = SLOT - 1                     # one second earlier: allowed
        s.cancel(A, a)
        self.assertEqual(s.score(A), credibility.START - 10)

    def test_exactly_two_hours_before_costs_ten(self):
        s, a, b, _ = self.grouped()
        s.box["t"] = SLOT - 2 * HOUR
        s.cancel(A, a)
        self.assertEqual(s.score(A), credibility.START - 10)
        s.box["t"] = SLOT - 2 * HOUR - 1          # one second earlier: free
        s.cancel(B, b)
        self.assertEqual(s.score(B), credibility.START)


class T4_AGroupIsNeverOnePerson(unittest.TestCase):
    """Issue #32: a cab left with a single rider must dissolve, putting that
    rider back to waiting - otherwise they sit "grouped" with nobody."""

    def test_partner_cancels_and_the_cab_dissolves(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        s.cancel(B, b)
        self.assertEqual(s._row(a)["state"], "waiting")
        self.assertIsNone(s.group_of(a))
        self.assertEqual(count(s, "cabs"), 0)

    def test_the_remaining_rider_can_be_grouped_again(self):
        s = fresh(A, B, C)
        a, b = post(s, A), post(s, B)
        s.cancel(B, b)
        c = post(s, C)
        self.assertEqual(sorted(s.group_of(a)), sorted([a, c]))


class T12_NeverActOnAnothersRequest(unittest.TestCase):
    def test_store(self):
        s = fresh(A, B, C)
        a, c = post(s, A), post(s, C)
        before = s.view(A, a)
        for action in (s.view, s.accept, s.cancel):
            with self.assertRaises(NotYours):
                action(B, a)
        self.assertEqual(s.view(A, a), before)

    def test_http(self):
        s = fresh()
        app = live(self, s)
        a, b = app.sign_in(A), app.sign_in(B)
        rid = json.loads(app.call("POST", "/requests", {
            "destination": "kudasan", "slots": [SLOT], "handbags": 0,
            "suitcases": 0}, a)[1])["request"]
        for method, path in (("GET", f"/requests/{rid}"),
                             ("POST", f"/requests/{rid}/accept"),
                             ("POST", f"/requests/{rid}/cancel")):
            code, _ = app.call(method, path, {} if method == "POST" else None, b)
            self.assertEqual(code, 403, path)
        self.assertEqual(s.view(A, rid)["state"], "waiting")


class Page_UsesTheScreenOnLaptops(unittest.TestCase):
    """#59 (Prof. Neeldhara): on a laptop the app was one phone-width column
    in the middle of the screen. From 1100px wide, Find a ride and My trips
    sit side by side; on a phone nothing changes."""

    def page(self):
        return (pathlib.Path(__file__).resolve().parent.parent
                / "index.html").read_text(encoding="utf-8")

    def test_wide_screens_get_two_columns(self):
        page = self.page()
        self.assertIn("@media (min-width:1100px)", page)
        self.assertIn("grid-template-columns:minmax(0,1fr) minmax(0,1fr)", page)
        self.assertIn("matchMedia('(min-width:1100px)')", page)

    def test_both_columns_show_on_find_and_trips_but_not_settings(self):
        page = self.page()
        body = page[page.index("function showTab(which){"):]
        body = body[:body.index("\n}\n")]
        self.assertIn("sideBySide(which)", body)
        self.assertIn("$('#find').hidden = !(which === 'find' || both)", body)
        self.assertIn("$('#trips').hidden = !(which === 'trips' || both)", body)
        self.assertIn("which !== 'settings'", page)

    def test_an_open_trip_can_be_closed_without_the_top_back_button(self):
        page = self.page()
        self.assertIn("data-close-trip", page)


class T13_NeverMoney(unittest.TestCase):
    # T13 amended: an estimated fare is shown (T19), payment never is
    WORDS = ("payment", "upi", "wallet", "checkout", "pay_url")

    def test_no_money_in_any_response(self):
        s = fresh()
        app = live(self, s)
        a, b = app.sign_in(A), app.sign_in(B)
        trip = {"destination": "airport", "slots": [SLOT], "handbags": 1,
                "suitcases": 1}
        ra = json.loads(app.call("POST", "/requests", trip, a)[1])["request"]
        rb = json.loads(app.call("POST", "/requests", trip, b)[1])["request"]
        bodies = [app.call("POST", f"/requests/{ra}/accept", {}, a)[1],
                  app.call("POST", f"/requests/{rb}/accept", {}, b)[1]]
        at(s, SLOT, 10)
        bodies += [app.call("GET", f"/requests/{ra}", session=a)[1],
                   app.call("GET", "/requests", session=b)[1],
                   app.call("GET", "/places")[1]]
        self.assertIn('"revealed": true', bodies[2])
        for body in bodies:
            for word in self.WORDS:
                self.assertNotIn(word, body.lower(), word)

    def test_no_payment_endpoint(self):
        s = fresh()
        app = live(self, s)
        a = app.sign_in(A)
        for path in ("/pay", "/payment", "/payments", "/checkout", "/fares"):
            self.assertEqual(app.call("POST", path, {}, a)[0], 404, path)
            self.assertEqual(app.call("GET", path, session=a)[0], 404, path)


class T14_NameFromInstitute(unittest.TestCase):
    def test_reveal_shows_the_google_name_not_a_typed_one(self):
        s = fresh()
        app = live(self, s, names={A: "Asha Raman", B: "Bhavya Shah"})
        a, b = app.sign_in(A), app.sign_in(B)
        trip = {"destination": "kudasan", "slots": [SLOT], "handbags": 0,
                "suitcases": 0, "name": "Somebody Else"}
        ra = json.loads(app.call("POST", "/requests", trip, a)[1])["request"]
        rb = json.loads(app.call("POST", "/requests", trip, b)[1])["request"]
        app.call("POST", f"/requests/{ra}/accept", {}, a)
        app.call("POST", f"/requests/{rb}/accept", {}, b)
        at(s, SLOT, 10)
        view = json.loads(app.call("GET", f"/requests/{rb}", session=b)[1])
        self.assertEqual(view["group"]["partners"][0]["name"], "Asha Raman")
        self.assertNotIn("Somebody Else", json.dumps(view))

    def test_no_endpoint_sets_a_name(self):
        s = fresh()
        app = live(self, s)
        a = app.sign_in(A)
        for path in ("/me", "/profile", "/name"):
            code, _ = app.call("POST", path, {"name": "Fake"}, a)
            self.assertEqual(code, 404, path)
        self.assertEqual(s.profile(A)["name"], "asha")

    def test_name_follows_google_on_next_sign_in(self):
        s = fresh(A)
        s.sign_in("token", lambda t: claims(A, name="Asha R."))
        self.assertEqual(s.profile(A)["name"], "Asha R.")


class T15_SigningOutLeavesNothingOnThePage(unittest.TestCase):
    """Issue #91: after signing out the bell still showed the previous
    student's notifications, message text included, and a second student
    signing in in the same tab saw them mixed into their own."""

    def page(self):
        return (pathlib.Path(__file__).resolve().parent.parent
                / "index.html").read_text(encoding="utf-8")

    def function(self, name):
        page = self.page()
        body = page[page.index(f"function {name}("):]
        return body[:body.index("\nfunction ", 1)]

    def test_signing_out_forgets_the_student(self):
        out = self.function("signedOut")
        self.assertIn("session = null", out)
        self.assertIn("forgetStudent()", out)
        forget = self.function("forgetStudent")
        # the bell's list and count are emptied, then the bell is redrawn
        # (hidden, since there is no session) and its window closed
        self.assertIn("list: []", forget)
        self.assertIn("unread: 0", forget)
        self.assertIn("first: true", forget)       # no pop-ups of old ones
        self.assertIn("renderBell()", forget)
        self.assertIn("$('#notes').close()", forget)
        self.assertIn("$('#notes-list').innerHTML = ''", forget)
        # and the rest of what the page held about them
        for cache in ("threads", "drafts", "mine =", "cards =", "blocked ="):
            self.assertIn(cache, forget)

    def test_the_bell_is_hidden_without_a_session(self):
        self.assertIn("$('#bell').hidden = !session", self.function("renderBell"))


class T16_MembersCanMessage(unittest.TestCase):
    def grouped(self):
        s = fresh(A, B, C)
        return s, post(s, A), post(s, B)

    def test_exchange_and_ownership(self):
        s, a, b = self.grouped()
        s.send_message(A, a, "  at the mess gate in 5  ")
        s.send_message(B, b, "on my way")
        seen = s.messages(A, a)
        self.assertEqual([m["body"] for m in seen],
                         ["at the mess gate in 5", "on my way"])
        self.assertEqual([m["mine"] for m in seen], [True, False])
        self.assertEqual([m["mine"] for m in s.messages(B, b)], [False, True])

    def test_never_reveals_an_address(self):
        s, a, b = self.grouped()
        s.send_message(B, b, "hello")
        payload = repr(s.messages(A, a))
        self.assertNotIn("@iitgn.ac.in", payload)
        self.assertIn(s._handle(B), payload)

    def test_outsider_is_refused(self):
        s, a, _ = self.grouped()
        c = post(s, C, destination="airport")
        with self.assertRaises((Error, NotYours)):
            s.messages(C, a)
        with self.assertRaises((Error, NotYours)):
            s.send_message(C, a, "let me in")

    def test_waiting_rider_has_no_thread(self):
        s = fresh(A)
        a = post(s, A)
        self.assertEqual(s.messages(A, a), [])
        with self.assertRaises(Error):
            s.send_message(A, a, "anyone there")

    def test_bad_bodies_refused(self):
        s, a, _ = self.grouped()
        for bad in ("", "   ", None, 7, "x" * 501):
            with self.assertRaises(Error):
                s.send_message(A, a, bad)
        self.assertEqual(s.messages(A, a), [])
class T16_OnlyMessagesWrittenWhileYouWereThere(unittest.TestCase):
    """Issue #93: a rider placed in a cab read everything written earlier,
    including by riders no longer in it."""

    def test_a_rider_who_joins_later_reads_only_what_follows(self):
        s = fresh(A, B, C)
        a, b = post(s, A), post(s, B)
        s.send_message(B, b, "bhav here")
        s.box["t"] += MIN
        c = post(s, C)
        self.assertEqual(s._row(c)["cab_id"], s._row(a)["cab_id"])
        self.assertEqual([m["body"] for m in s.messages(C, c)], [])
        s.send_message(A, a, "hello all")
        self.assertEqual([m["body"] for m in s.messages(C, c)], ["hello all"])
        self.assertEqual([m["body"] for m in s.messages(A, a)],
                         ["bhav here", "hello all"])

    def test_the_final_regroup_never_shows_a_cab_its_old_riders_messages(self):
        riders = [f"r{i}@iitgn.ac.in" for i in range(8)]
        s = fresh(*riders)
        ids = [post(s, e) for e in riders]
        cab_of = {i: s._row(i)["cab_id"] for i in ids}
        for i, rid in enumerate(ids):           # each cab says something
            s.send_message(riders[i], rid, f"from {i}")
        for e, sc in zip(riders, (100, 100, 10, 10, 100, 100, 10, 10)):
            set_score(s, e, sc)                 # the freeze reshuffles them
        at(s, SLOT, 14)
        s.regroup_due()
        moved = [i for i in ids if s._row(i)["cab_id"] != cab_of[i]]
        self.assertTrue(moved)
        for k, rid in enumerate(ids):
            seen = {m["body"] for m in s.messages(riders[k], rid)}
            for j, other in enumerate(ids):
                wrote_to_me = (cab_of[other] == cab_of[rid]
                               and s._row(rid)["cab_id"] == cab_of[rid])
                self.assertEqual(f"from {j}" in seen, wrote_to_me, (k, j))


class T17_NoShowCostsCredibility(unittest.TestCase):
    def grouped(self):
        s = fresh(A, B)
        return s, post(s, A), post(s, B)

    def after_departure(self, s):
        s.box["t"] = SLOT + 60

    def settled(self, s, rid):
        s.box["t"] = SLOT + s.SETTLE_AFTER + 60
        return s.settle(s._row(rid)["cab_id"])

    def test_an_existing_database_gains_the_new_columns(self):
        """The live database predates `rode` and `settled`; without adding
        them, the first confirm or settle after deploy would fail."""
        import sqlite3, tempfile
        path = tempfile.mktemp(suffix=".db")
        self.addCleanup(lambda: pathlib.Path(path).unlink(missing_ok=True))
        old = sqlite3.connect(path)
        old.execute("CREATE TABLE cabs (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "destination TEXT NOT NULL, direction TEXT NOT NULL, "
                    "departure REAL NOT NULL)")
        old.execute("CREATE TABLE requests (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "email TEXT NOT NULL, destination TEXT NOT NULL, "
                    "direction TEXT NOT NULL, handbags INTEGER NOT NULL, "
                    "suitcases INTEGER NOT NULL, state TEXT NOT NULL DEFAULT "
                    "'waiting', cab_id INTEGER, accepted INTEGER NOT NULL "
                    "DEFAULT 0, created REAL NOT NULL)")
        old.commit(); old.close()
        box = {"t": NOW}
        s = Store("sqlite://" + path, clock=lambda: box["t"])
        self.addCleanup(s.db.close)
        s.box = box
        for e in (A, B):
            s.sign_in("t", lambda t, e=e: claims(e))
        a, b = post(s, A), post(s, B)
        s.box["t"] = SLOT + 60
        s.confirm_ride(A, a)
        s.report_no_show(A, a, s._handle(B))
        s.box["t"] = SLOT + s.SETTLE_AFTER + 60
        self.assertEqual(s.settle(s._row(a)["cab_id"]), "settled")
        self.assertEqual(s.score(B), credibility.START + credibility.NO_SHOW_PENALTY)

    def test_nothing_before_the_cab_leaves(self):
        s, a, _ = self.grouped()
        with self.assertRaises(Error):
            s.confirm_ride(A, a)
        with self.assertRaises(Error):
            s.report_no_show(A, a, s._handle(B))
        with self.assertRaises(Error):
            s.settle(s._row(a)["cab_id"])

    def test_reporting_is_restricted_to_your_own_cab(self):
        s, a, _ = self.grouped()
        self.after_departure(s)
        with self.assertRaises(Error):
            s.report_no_show(A, a, s._handle(A))              # yourself
        with self.assertRaises(Error):
            s.report_no_show(A, a, "relay-deadbeef00@share.iitgn")

    def test_reported_and_never_confirmed_loses_twentyfive(self):
        s, a, _ = self.grouped()
        self.after_departure(s)
        s.confirm_ride(A, a)
        s.report_no_show(A, a, s._handle(B))
        self.settled(s, a)
        self.assertEqual(s.score(B), credibility.START + credibility.NO_SHOW_PENALTY)

    def test_a_lone_report_against_someone_who_checked_in_does_nothing(self):
        """T17 amended: tapping "I took this ride" cost nothing, so it no
        longer cancels a report; a GPS check-in still does (T18)."""
        from app import checkin
        s, a, b = self.grouped()
        set_score(s, B, 80)                   # below the 100 cap (T21 amended)
        at(s, SLOT, 5)
        s.check_in(B, b, *checkin.campus_point())
        self.after_departure(s)
        with self.assertRaises(Error):        # a checked-in rider cannot be reported
            s.report_no_show(A, a, s._handle(B))
        self.settled(s, a)
        self.assertEqual(s.score(B), 80 + credibility.RODE_REWARD)

    def test_tapping_confirm_no_longer_cancels_a_report(self):
        s, a, b = self.grouped()
        self.after_departure(s)
        s.confirm_ride(B, b)                  # B taps it, but never came
        s.report_no_show(A, a, s._handle(B))
        self.settled(s, a)
        self.assertEqual(s.score(B), credibility.START + credibility.NO_SHOW_PENALTY)

    def test_forgetting_to_confirm_is_not_punished_on_its_own(self):
        s, a, _ = self.grouped()
        self.after_departure(s)
        s.confirm_ride(A, a)                 # B simply never confirms
        self.settled(s, a)
        self.assertEqual(s.score(B), credibility.START)

    def test_riding_earns_credibility_back(self):
        s, a, b = self.grouped()
        set_score(s, A, 60)
        self.after_departure(s)
        s.confirm_ride(A, a)
        self.settled(s, a)
        self.assertEqual(s.score(A), 60 + credibility.RODE_REWARD)

    def test_settling_is_once_only(self):
        s, a, _ = self.grouped()
        self.after_departure(s)
        s.confirm_ride(A, a)
        s.report_no_show(A, a, s._handle(B))
        self.settled(s, a)
        after = s.score(B)
        self.assertEqual(s.settle(s._row(a)["cab_id"]), "already settled")
        self.assertEqual(s.score(B), after)

    def test_settles_on_an_ordinary_read_without_a_scheduler(self):
        """Issue #19 was that close_attendance and decay_all existed but were
        never called, so the penalty never applied in a running app. The rule
        has to fire without anyone invoking settle() by hand."""
        s, a, _ = self.grouped()
        self.after_departure(s)
        s.confirm_ride(A, a)
        s.report_no_show(A, a, s._handle(B))
        s.box["t"] = SLOT + s.SETTLE_AFTER + 60
        self.assertEqual(s.score(B), credibility.START)   # not yet read
        s.my_requests(A)                                  # a normal page load
        self.assertEqual(s.score(B), credibility.START + credibility.NO_SHOW_PENALTY)

    def test_over_http(self):
        s = fresh()
        app = live(self, s)
        sa, sb = app.sign_in(A), app.sign_in(B)
        ra = json.loads(app.call("POST", "/requests", {
            "destination": "kudasan", "slots": [SLOT],
            "handbags": 0, "suitcases": 0}, sa)[1])["request"]
        rb = json.loads(app.call("POST", "/requests", {
            "destination": "kudasan", "slots": [SLOT],
            "handbags": 0, "suitcases": 0}, sb)[1])["request"]
        code, text = app.call("POST", f"/requests/{ra}/messages",
                              {"body": "meeting at the gate"}, sa)
        self.assertEqual(code, 201, text)
        body = app.call("GET", f"/requests/{rb}/messages", session=sb)[1]
        self.assertIn("meeting at the gate", body)
        self.assertNotIn("@iitgn.ac.in", body)
        self.assertEqual(app.call("POST", f"/requests/{ra}/messages",
                                  {"body": ""}, sa)[0], 400)
        app.call("POST", "/requests", {
            "destination": "kudasan", "slots": [SLOT],
            "handbags": 0, "suitcases": 0}, sb)
        self.assertEqual(app.call("POST", f"/requests/{ra}/rode", {}, sa)[0], 400)
        s.box["t"] = SLOT + 60
        self.assertEqual(app.call("POST", f"/requests/{ra}/rode", {}, sa)[0], 200)
        code, text = app.call("POST", f"/requests/{ra}/no-show",
                              {"handle": s._handle(B)}, sa)
        self.assertEqual(code, 200, text)


class T15_NeverAfterSignOut(unittest.TestCase):
    def test(self):
        s = fresh()
        app = live(self, s)
        a = app.sign_in(A)
        self.assertEqual(app.call("GET", "/me", session=a)[0], 200)
        self.assertEqual(app.call("POST", "/signout", {}, a)[0], 200)
        for method, path, body in (("GET", "/me", None),
                                   ("GET", "/requests", None),
                                   ("POST", "/requests", {
                                       "destination": "kudasan",
                                       "slots": [SLOT], "handbags": 0,
                                       "suitcases": 0}),
                                   ("POST", "/signout", {})):
            self.assertEqual(app.call(method, path, body, a)[0], 401, path)
        self.assertEqual(count(s, "requests"), 0)


class T4_APastTripIsNotShownAsUpcoming(unittest.TestCase):
    """After the cab leaves, or once every time a waiting trip offered has
    passed, the trip is history. The page kept showing "You have a trip"
    and counting it in the My trips badge, because it treated every trip
    that was not cancelled as live. The server owns time, so it says when a
    trip is over."""

    def test_a_grouped_trip_is_over_once_the_cab_has_left(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        at(s, SLOT, 1)
        self.assertFalse(s.view(A, a)["over"])
        s.box["t"] = SLOT
        self.assertTrue(s.view(A, a)["over"])

    def test_a_waiting_trip_is_over_when_its_last_time_has_passed(self):
        s = fresh(A)
        a = post(s, A, slots=(SLOT, SLOT + HOUR))
        s.box["t"] = SLOT + MIN
        self.assertFalse(s.view(A, a)["over"])     # 18:30 still to come
        s.box["t"] = SLOT + HOUR
        self.assertTrue(s.view(A, a)["over"])

    def test_a_cancelled_trip_is_over(self):
        s = fresh(A)
        a = post(s, A)
        s.cancel(A, a)
        self.assertTrue(s.view(A, a)["over"])

    def test_the_page_counts_only_trips_that_are_not_over(self):
        page = (pathlib.Path(__file__).resolve().parent.parent
                / "index.html").read_text(encoding="utf-8")
        # since #64 the server leaves finished waits out of `trips` and
        # `requests` (they go to `past`), so the badge counts just those two
        self.assertIn("mine.trips.length + mine.requests.length", page)


class T17_ARideEarns5ANoShowCosts20(unittest.TestCase):
    """T17 as amended twice: a ride earns 5 back (it was 2, then 10) and a
    reported no-show costs 20. With +10 nearly everyone above a chronic
    no-show sat at 100 and the score could not tell reliable riders from
    cheaters; +5 leaves room, and two good rides undo one late cancel."""

    def settle(self, s, a_rode, report_b):
        a, b = post(s, A), post(s, B)
        s.box["t"] = SLOT + MIN
        if a_rode:
            s.confirm_ride(A, a)
        if report_b:
            s.report_no_show(A, a, s._handle(B))
        s.box["t"] = SLOT + 3 * HOUR
        s.my_requests(A)

    def test_the_numbers(self):
        self.assertEqual(credibility.RODE_REWARD, 5)
        self.assertEqual(credibility.NO_SHOW_PENALTY, -20)

    def test_a_confirmed_ride_earns_5(self):
        s = fresh(A, B)
        set_score(s, A, 60)
        self.settle(s, a_rode=True, report_b=False)
        self.assertEqual(s.score(A), 65)

    def test_a_reported_no_show_costs_20(self):
        s = fresh(A, B)
        self.settle(s, a_rode=True, report_b=True)
        self.assertEqual(s.score(B), credibility.START - 20)

    def test_two_rides_undo_one_late_cancel(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        at(s, SLOT, 60)
        s.cancel(A, a)                                  # 70 -> 60
        s.cancel(B, b)
        for day in (1, 2):
            s.box["t"] = NOW + day * 24 * HOUR
            slot = SLOT + day * 24 * HOUR
            a, b = post(s, A, slots=(slot,)), post(s, B, slots=(slot,))
            s.box["t"] = slot + MIN
            s.confirm_ride(A, a)
            s.box["t"] = slot + 3 * HOUR
            s.my_requests(A)
        self.assertEqual(s.score(A), credibility.START)  # 60 -> 65 -> 70


class T17_TheTripViewOffersConfirmAndReport(unittest.TestCase):
    """T17 had an API but the page never called it, so in the running app
    nobody could confirm a ride or report a no-show and no score ever moved
    (the shape of #19). The view now tells the page what it needs: whether
    the cab has left, whether you confirmed, whether it is settled, and the
    handles you can report - only handles, never an address."""

    def setUp(self):
        self.s = fresh(A, B)
        self.a, self.b = post(self.s, A), post(self.s, B)

    def test_before_departure_there_is_nothing_to_confirm_or_report(self):
        g = self.s.view(A, self.a)["group"]
        self.assertFalse(g["departed"])
        self.assertEqual(g["co_riders"], [])

    def test_after_departure_the_view_lists_co_riders_by_handle(self):
        self.s.box["t"] = SLOT + MIN
        g = self.s.view(A, self.a)["group"]
        self.assertTrue(g["departed"])
        self.assertFalse(g["rode"])
        self.assertFalse(g["settled"])
        self.assertEqual([c["contact"] for c in g["co_riders"]],
                         [self.s._handle(B)])
        self.assertNotIn(B, json.dumps(g))

    def test_confirming_and_reporting_show_up_and_settling_is_visible(self):
        self.s.box["t"] = SLOT + MIN
        self.s.confirm_ride(A, self.a)
        self.s.report_no_show(A, self.a, self.s._handle(B))
        g = self.s.view(A, self.a)["group"]
        self.assertTrue(g["rode"])
        self.assertEqual([c["reported"] for c in g["co_riders"]], [True])
        self.s.box["t"] = SLOT + 3 * HOUR
        self.s.my_requests(A)
        self.assertTrue(self.s.view(A, self.a)["group"]["settled"])

    def test_the_page_calls_the_confirm_and_report_endpoints(self):
        page = (pathlib.Path(__file__).resolve().parent.parent
                / "index.html").read_text(encoding="utf-8")
        self.assertIn("'rode'", page)          # act(id, 'rode', ...)
        self.assertIn("/no-show", page)


class T3_LuggageCountsAreRealWholeNumbers(unittest.TestCase):
    """Issues #22/#23 again: #38 made departure times refuse NaN and infinity,
    but luggage counts still crashed. `int(inf)` raises OverflowError and a
    huge whole number overflows the database column; neither was caught, so
    the server dropped the connection instead of answering."""

    BAD = [float("inf"), float("-inf"), float("nan"), 1e308, 10 ** 30,
           2.7, True, "two", None, [1], 4, 5]

    def test_bad_counts_are_refused_and_nothing_is_written(self):
        s = fresh(A)
        for bad in self.BAD:
            for field in ("handbags", "suitcases"):
                if field == "handbags" and bad == 4:
                    continue          # four handbags fit one cab
                with self.subTest(field=field, value=bad):
                    kw = {"handbags": 0, "suitcases": 0, field: bad}
                    with self.assertRaises(Error):
                        post(s, A, **kw)
        self.assertEqual(count(s, "requests"), 0)

    def test_more_than_one_cab_can_carry_is_refused(self):
        s = fresh(A)
        with self.assertRaises(Error):
            post(s, A, suitcases=matching.MAX_SUITCASES + 1)
        with self.assertRaises(Error):
            post(s, A, handbags=matching.MAX_HANDBAGS + 1)
        post(s, A, suitcases=matching.MAX_SUITCASES,
             handbags=matching.MAX_HANDBAGS)

    def test_whole_numbers_in_any_form_are_accepted(self):
        s = fresh(A)
        rid = post(s, A, handbags="2", suitcases=1.0)
        v = s.view(A, rid)
        self.assertEqual((v["handbags"], v["suitcases"]), (2, 1))

    def test_open_slots_and_join_refuse_bad_counts(self):
        s = fresh(A, B)
        post(s, A)
        for bad in (float("inf"), 1e308, "nan", 2.7):
            with self.subTest(value=bad):
                with self.assertRaises(Error):
                    s.open_slots(B, "kudasan", "from_campus", bad, 0)
                with self.assertRaises(Error):
                    s.join_time(B, "kudasan", "from_campus", SLOT, 0, bad)

    def test_http_answers_400_instead_of_dropping_the_connection(self):
        server = live(self, fresh())
        session = server.sign_in(A)
        for bad in (float("inf"), 1e30):
            with self.subTest(value=bad):
                code, text = server.call(
                    "POST", "/requests",
                    {"destination": "kudasan", "slots": [SLOT],
                     "handbags": bad, "suitcases": 0}, session)
                self.assertEqual(code, 400, text)


class Server_UnexpectedErrorsAnswer500(unittest.TestCase):
    """A bug anywhere below the router must still produce a reply. Before,
    any exception the router did not list (a database error, an overflow)
    escaped the handler and the client saw the connection drop (#23, #24)."""

    def test_an_unexpected_error_is_a_500_with_a_json_body(self):
        s = fresh()
        server = live(self, s)
        session = server.sign_in(A)
        with mock.patch.object(Store, "my_requests",
                               side_effect=RuntimeError("boom")):
            code, text = server.call("GET", "/requests", session=session)
        self.assertEqual(code, 500)
        self.assertNotIn("boom", text)        # internals stay in the log
        self.assertIn("error", json.loads(text))


class T17_SettledOnceEvenWhenTwoReadsRace(unittest.TestCase):
    """The server is threaded and every read of /requests settles due rides.
    `settle` checked `settled` outside the lock and wrote each score in its
    own transaction, so two reads at the same moment both saw an unsettled
    ride and both applied it: one no-show cost 50 instead of 25."""

    def test_two_concurrent_settles_apply_the_outcome_once(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        s.box["t"] = SLOT + MIN
        s.confirm_ride(A, a)
        s.report_no_show(A, a, s._handle(B))
        set_score(s, A, 50)
        s.box["t"] = SLOT + 3 * HOUR
        # hold each settling thread just before it reads a score, so both
        # are inside `settle` together if nothing stops the second one
        gate, real = threading.Barrier(2, timeout=1), s.score

        def score(email):
            try:
                gate.wait()
            except threading.BrokenBarrierError:
                pass
            return real(email)
        s.score = score
        threads = [threading.Thread(target=s.settle_due) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        s.score = real
        # the penalty and the reward applied once each, not twice
        self.assertEqual(s.score(B), credibility.START + credibility.NO_SHOW_PENALTY)
        self.assertEqual(s.score(A), 50 + credibility.RODE_REWARD)


class Run_DocumentedStartCommandListens(unittest.TestCase):
    """Issue #31 asked for this test: the README's start command really
    starts the server, from the repo root."""

    def test_python_dash_m_app_server_prints_listening(self):
        import os, subprocess, tempfile
        root = pathlib.Path(__file__).resolve().parent.parent
        db = tempfile.mktemp(suffix=".db")
        self.addCleanup(lambda: pathlib.Path(db).unlink(missing_ok=True))
        env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
        env.update(PORT="0", HOST="127.0.0.1", DATABASE_URL="sqlite://" + db)
        proc = subprocess.Popen([sys.executable, "-m", "app.server"],
                                cwd=root, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.kill)
        line = proc.stdout.readline()
        self.assertIn("listening", line)


PAGE = pathlib.Path(__file__).resolve().parent.parent / "index.html"
EVIL = '<img src=x onerror="document.title=1">'


def interpolations(text):
    """Every ${...} in the page's template literals, with its line."""
    out, i = [], 0
    while True:
        i = text.find("${", i)
        if i < 0:
            return out
        depth, j = 0, i + 1
        while True:
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        out.append((text.count("\n", 0, i) + 1, text[i + 2:j]))
        i = j


def strip_safe(expr):
    """Drop what cannot inject markup: esc(...) calls and nested template
    literals (their own ${...} are checked separately)."""
    import re
    while "esc(" in expr:
        k = expr.index("esc(") + 3
        depth, j = 0, k
        while True:
            depth += {"(": 1, ")": -1}.get(expr[j], 0)
            if depth == 0:
                break
            j += 1
        expr = expr[:k - 3] + expr[j + 1:]
    return re.sub(r"`[^`]*`", "", expr)


class T9_ANameNeverRunsAsCode(unittest.TestCase):
    """Issues #16 and #61: a rider's name comes from their Google account and
    is shown to co-riders at the reveal (T9). A name like
    <img src=x onerror=...> must reach other riders' pages as text, never as
    markup. Two layers: the page escapes every server string it puts into
    HTML, and the CSP forbids inline script, so an injected handler would not
    run even if one place forgot to escape."""

    SERVER_TEXT = (r"\.(name|contact|body|from|email|destination|error|"
                   r"message|handle|notice|direction)\b|placeName\(")

    def test_the_name_reaches_the_page_only_as_json_data(self):
        server = live(self, fresh(), names={B: EVIL})
        a, b = server.sign_in(A), server.sign_in(B)
        body = {"destination": "kudasan", "slots": [SLOT],
                "handbags": 0, "suitcases": 0}
        ra = json.loads(server.call("POST", "/requests", body, a)[1])["request"]
        rb = json.loads(server.call("POST", "/requests", body, b)[1])["request"]
        server.call("POST", f"/requests/{ra}/accept", {}, a)
        server.call("POST", f"/requests/{rb}/accept", {}, b)
        at(server.store, SLOT, 10)
        req = urllib.request.Request(server.base + f"/requests/{ra}",
                                     headers={"Authorization": "Bearer " + a})
        with urllib.request.urlopen(req, timeout=5) as r:
            kind = r.headers["Content-Type"]
            sniff = r.headers["X-Content-Type-Options"]
            view = json.loads(r.read())
        self.assertEqual(view["group"]["partners"][0]["name"], EVIL)
        self.assertEqual(kind, "application/json")   # data, never a page
        self.assertEqual(sniff, "nosniff")

    def test_the_page_escapes_every_server_string_it_renders(self):
        import re
        page = PAGE.read_text(encoding="utf-8")
        unsafe = []
        for line, expr in interpolations(page):
            rest = strip_safe(expr)
            if "===" in rest:              # a comparison renders true/false
                continue
            if re.search(self.SERVER_TEXT, rest):
                unsafe.append((line, expr.strip()[:80]))
        self.assertEqual(unsafe, [], "server text put into HTML unescaped")

    def test_esc_replaces_all_five_html_characters(self):
        import re
        page = PAGE.read_text(encoding="utf-8")
        m = re.search(r"const esc = .*?replace\(/\[([^\]]+)\]/g", page)
        self.assertIsNotNone(m)
        self.assertEqual(set(m.group(1)), set("&<>\"'"))

    def test_the_policy_forbids_inline_script_except_the_page_itself(self):
        import base64, hashlib, re
        server = live(self, fresh())
        with urllib.request.urlopen(server.base + "/", timeout=5) as r:
            csp = r.headers["Content-Security-Policy"]
            # a browser turns CRLF into LF before hashing a script
            html = r.read().decode("utf-8").replace("\r\n", "\n")
        script_src = re.search(r"script-src ([^;]+)", csp).group(1)
        self.assertNotIn("'unsafe-inline'", script_src)
        inline = re.findall(r"<script>(.*?)</script>", html, re.S)
        self.assertEqual(len(inline), 1)
        digest = base64.b64encode(
            hashlib.sha256(inline[0].encode("utf-8")).digest()).decode()
        self.assertIn(f"'sha256-{digest}'", script_src)
        self.assertNotRegex(html, r"<[^>]+\son[a-z]+\s*=")   # no onclick= etc.


class T15_ReloadingKeepsYourTrip(unittest.TestCase):
    """Issues #20 and #61: reloading the page, reopening the phone browser,
    or a redeploy must not lose the rider's trip."""

    def setUp(self):
        import os
        import tempfile
        self.path = tempfile.mktemp(suffix=".db")
        self.addCleanup(lambda: pathlib.Path(self.path).unlink(missing_ok=True))
        self.server = self.start()
        self.session = self.server.sign_in(A)
        code, text = self.server.call(
            "POST", "/requests", {"destination": "kudasan", "slots": [SLOT],
                                  "handbags": 0, "suitcases": 0}, self.session)
        self.rid = json.loads(text)["request"]

    def start(self):
        store = Store("sqlite://" + self.path, clock=lambda: NOW)
        self.addCleanup(store.db.close)
        return live(self, store)

    def trips(self, server, session):
        code, text = server.call("GET", "/requests", session=session)
        self.assertEqual(code, 200, text)
        return [r["request"] for r in json.loads(text)["requests"]]

    def test_a_reload_with_the_stored_session_finds_the_trip(self):
        self.assertEqual(self.trips(self.server, self.session), [self.rid])

    def test_signing_in_again_on_another_device_finds_the_trip(self):
        other = self.server.sign_in(A)
        self.assertNotEqual(other, self.session)
        self.assertEqual(self.trips(self.server, other), [self.rid])

    def test_a_restart_or_redeploy_keeps_the_session_and_the_trip(self):
        self.server.close()
        again = self.start()
        self.assertEqual(self.trips(again, self.session), [self.rid])

    def test_the_page_restores_the_session_and_keeps_it_on_a_server_hiccup(self):
        """Azure answers 502/503 while it restarts the app on every deploy.
        The page used to treat any failure on load as a lost session: it
        cleared the stored session and showed the sign-in screen, so a reload
        at the wrong moment signed the rider out. Only a 401 may do that."""
        import re
        page = PAGE.read_text(encoding="utf-8")
        start = page[page.index("async function restore"):]
        start = start[:start.index("\n}\n")]
        # the page loads trips from /trips since #64 (it was /requests)
        self.assertIn("GET', '/trips'", page)
        self.assertIn("store.get()", page)
        self.assertNotIn("signedOut(", start)          # 401 is handled in call()
        self.assertRegex(start, r"setTimeout\(restore")


class T5_AStudentNeverSharesACabWithThemselves(unittest.TestCase):
    """T5: "Never: a student is in two groups at once." Two requests from one
    student offering the same time were grouped into the same cab, so one
    person filled two seats, the cab showed riders who did not exist, and
    after the ride they could confirm both requests and earn the T17 +2
    twice without sharing a cab with anyone (score farming, as in #17)."""

    def test_a_second_trip_at_a_time_you_already_offered_is_refused(self):
        s = fresh(A)
        post(s, A, slots=(SLOT, SLOT + HOUR))
        with self.assertRaises(Error):
            post(s, A, slots=(SLOT + HOUR,))
        with self.assertRaises(Error):          # another place, same time
            post(s, A, slots=(SLOT,), destination="gift_city")
        self.assertEqual(count(s, "requests"), 1)

    def test_a_different_time_or_a_cancelled_trip_is_fine(self):
        s = fresh(A)
        first = post(s, A)
        post(s, A, slots=(SLOT + 3 * HOUR,))
        s.cancel(A, first)
        post(s, A)                              # the cancelled one is gone

    def test_joining_an_open_time_you_already_offered_is_refused(self):
        s = fresh(A, B)
        post(s, B)
        post(s, A, slots=(SLOT,), destination="gift_city")
        with self.assertRaises(Error):
            s.join_time(A, "kudasan", "from_campus", SLOT)

    def test_placing_never_puts_one_student_in_a_cab_twice(self):
        # bypass the posting check, as a displaced request placed again could
        s = fresh(A, B)
        with s.lock:
            one = s._insert_and_place(A, "kudasan", "from_campus", [SLOT], 0, 0)
            two = s._insert_and_place(A, "kudasan", "from_campus", [SLOT], 0, 0)
        self.assertEqual(s.view(A, one)["state"], "waiting")
        self.assertEqual(s.view(A, two)["state"], "waiting")
        b = post(s, B)
        cab = s._row(b)["cab_id"]
        emails = [s._row(m.id)["email"] for m in s._members(cab)]
        self.assertEqual(sorted(emails), [A, B])


class T5_TheTripIsTheOneSeatingRule(unittest.TestCase):
    """T4-T6 asked of one object. `Trip.refusal` is the single answer to
    "can this request take a seat here?", used by placing, joining and
    refilling alike, so the rule cannot drift between copies again."""

    def trip(self, *members):
        from app import models
        return models.Trip(id=1, destination="kudasan", direction="from_campus",
                           departure=SLOT, members=list(members))

    def req(self, rid, email, **over):
        from app import models
        f = dict(id=rid, email=email, destination="kudasan",
                 direction="from_campus", slots=(SLOT,), handbags=0,
                 suitcases=0, state="waiting")
        f.update(over)
        return models.Request(**f)

    def test_a_student_already_aboard_is_refused(self):
        t = self.trip(self.req(1, A, state="grouped"))
        self.assertIn("already", t.refusal(self.req(2, A)))
        self.assertIsNone(t.refusal(self.req(3, B)))

    def test_place_direction_time_and_room(self):
        t = self.trip(self.req(1, A, state="grouped"))
        self.assertIsNotNone(t.refusal(self.req(2, B, destination="gift_city")))
        self.assertIsNotNone(t.refusal(self.req(2, B, direction="to_campus")))
        self.assertIsNotNone(t.refusal(self.req(2, B, slots=(LATER,))))
        full = self.trip(*[self.req(i, e, state="grouped")
                           for i, e in enumerate((A, B, C, D), 1)])
        self.assertEqual(full.seats_left, 0)
        self.assertIsNotNone(full.refusal(self.req(9, E)))

    def test_the_store_loads_trips_people_and_requests_as_objects(self):
        s = fresh(A, B)
        a, b = post(s, A, handbags=1), post(s, B, suitcases=1)
        req = s.request(a)
        self.assertTrue(req.is_grouped)
        trip = s.trip(req.trip_id)
        self.assertEqual(sorted(m.id for m in trip.members), sorted([a, b]))
        self.assertEqual((trip.handbags, trip.suitcases, trip.riders), (1, 1, 2))
        self.assertTrue(trip.has_student(B))
        self.assertEqual(s.student(A).email, A)
        self.assertEqual([r.id for r in s.requests_of(A)], [a])
        with self.assertRaises(Error):
            s.trip(999)


class T5_TheDatabaseRefusesASecondSeat(unittest.TestCase):
    """T5 backed by the database: even a write that skips the code's checks
    cannot give one student two seats in one cab."""

    def test_a_direct_second_seat_is_rejected(self):
        s = fresh(A, B)
        a = post(s, A)
        post(s, B)
        cab = s._row(a)["cab_id"]
        with self.assertRaises(Exception):
            with s.lock:
                s.db.execute(
                    "INSERT INTO requests (email, destination, direction, "
                    "handbags, suitcases, state, cab_id, created) "
                    "VALUES (?, 'kudasan', 'from_campus', 0, 0, 'grouped', ?, ?)",
                    (A, cab, NOW))
        self.assertEqual(count(s, "requests"), 2)

    def test_an_old_database_with_a_duplicate_still_starts(self):
        import os
        import os
        import tempfile
        from app.db import Database
        path = os.path.join(tempfile.mkdtemp(), "old.db")
        old = Database("sqlite://" + path)
        old.execute("""CREATE TABLE requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL,
            destination TEXT NOT NULL, direction TEXT NOT NULL,
            handbags INTEGER NOT NULL, suitcases INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'waiting', cab_id INTEGER,
            accepted INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL)""")
        for _ in range(2):
            old.execute("INSERT INTO requests (email, destination, direction,"
                        " handbags, suitcases, state, cab_id, created) VALUES"
                        " (?, 'kudasan', 'from_campus', 0, 0, 'grouped', 1, 0)",
                        (A,))
        old.commit()
        old.close()
        with mock.patch("sys.stderr"):
            s = Store("sqlite://" + path)           # warns, does not crash
        self.assertEqual(count(s, "requests"), 2)
        self.assertTrue(s.db.add_index("requests_by_email", "requests", ["email"]))


class T9_MyTripsShowsObjectsAndHidesWhoUntilTheReveal(unittest.TestCase):
    """GET /trips: each trip an object with one object per rider, waiting
    requests apart, rides that have left under `past`. Who a co-rider is
    follows T9/T10 exactly as `view` does."""

    def setUp(self):
        self.s = fresh(A, B, C)
        self.a = post(self.s, A, handbags=1)
        self.b = post(self.s, B, suitcases=2)
        self.c = post(self.s, C, slots=(LATER,), destination="gift_city")

    def test_trip_waiting_request_and_riders_as_objects(self):
        mine = self.s.my_trips(A)
        self.assertEqual(len(mine["trips"]), 1)
        self.assertEqual(mine["requests"], [])
        self.assertEqual(mine["past"], [])
        trip = mine["trips"][0]
        self.assertEqual(trip["request"], self.a)
        self.assertEqual(trip["departure"], SLOT)
        self.assertEqual([r["label"] for r in trip["riders"]], ["You", "Rider 2"])
        self.assertEqual(trip["riders"][1]["suitcases"], 2)
        self.assertEqual((trip["handbags"], trip["suitcases"]), (1, 2))
        self.assertEqual(trip["seats_left"], matching.MAX_SEATS - 2)
        theirs = self.s.my_trips(C)
        self.assertEqual(theirs["trips"], [])
        self.assertEqual([r["request"] for r in theirs["requests"]], [self.c])
        self.assertEqual(theirs["requests"][0]["slots"], [LATER])

    def test_no_name_or_handle_before_the_reveal(self):
        self.s.accept(A, self.a)
        self.s.accept(B, self.b)
        at(self.s, SLOT, 60)
        text = repr(self.s.my_trips(A))
        self.assertNotIn("bhav", text)
        self.assertNotIn(self.s._handle(B), text)

    def test_name_and_handle_after_the_reveal(self):
        self.s.accept(A, self.a)
        self.s.accept(B, self.b)
        at(self.s, SLOT, 15)
        other = self.s.my_trips(A)["trips"][0]["riders"][1]
        self.assertEqual(other["name"], "bhav")
        self.assertEqual(other["contact"], self.s._handle(B))
        self.assertNotIn("phone", repr(self.s.my_trips(A)))

    def test_after_departure_it_is_past_with_handles_to_report(self):
        at(self.s, SLOT, -1)
        mine = self.s.my_trips(A)
        self.assertEqual(mine["trips"], [])
        ride = mine["past"][0]
        self.assertTrue(ride["departed"])
        other = ride["riders"][1]
        self.assertEqual(other["contact"], self.s._handle(B))
        self.assertFalse(other["reported"])
        self.assertEqual(other["name"], "bhav")   # T9: revealed once fixed
        self.s.report_no_show(A, self.a, other["contact"])
        self.assertTrue(self.s.my_trips(A)["past"][0]["riders"][1]["reported"])

    def test_a_wait_whose_times_have_passed_is_past_not_upcoming(self):
        # #65 on the object view: nothing left to wait for or cancel
        self.assertEqual(len(self.s.my_trips(C)["requests"]), 1)
        at(self.s, LATER, -1)
        mine = self.s.my_trips(C)
        self.assertEqual(mine["requests"], [])
        self.assertEqual([r["request"] for r in mine["past"]], [self.c])
        self.assertTrue(mine["past"][0]["over"])

    def test_over_http_needs_a_session_and_returns_only_your_own(self):
        server = live(self, self.s)
        code, _ = server.call("GET", "/trips")
        self.assertEqual(code, 401)
        code, text = server.call("GET", "/trips", session=server.sign_in(C))
        self.assertEqual(code, 200)
        body = json.loads(text)
        self.assertEqual(body["trips"], [])
        self.assertEqual(len(body["requests"]), 1)
        self.assertNotIn("bhav", text)


class T17_TheScoreExplainsItself(unittest.TestCase):
    """Issue #54 and riders' questions ("I cancelled and my score did not
    drop"): the score must say how it is worked out. Every change is
    recorded with its reason, including the free cancels that change
    nothing, and the account shows the rule, the counts and the history.
    The rules themselves are unchanged (T11, T17)."""

    def history(self, s, email):
        return [(h["reason"], h["change"])
                for h in s.profile(email)["credibility"]["history"]]

    def test_a_cancel_before_anyone_joined_is_free_and_says_why(self):
        s = fresh(A)
        s.cancel(A, post(s, A))
        self.assertEqual(s.score(A), credibility.START)
        self.assertEqual(self.history(s, A), [("cancel_waiting", 0)])

    def test_cancelling_a_group_early_is_free_late_costs_10(self):
        s = fresh(A, B, C)
        a, b = post(s, A), post(s, B)
        at(s, SLOT, 3 * 60)
        s.cancel(A, a)
        c = post(s, C)
        at(s, SLOT, 60)
        s.cancel(B, b)
        self.assertEqual(self.history(s, A), [("cancel_early", 0)])
        self.assertEqual(self.history(s, B), [("late_cancel", -10)])
        cred = s.profile(B)["credibility"]
        self.assertEqual((cred["late_cancels"], cred["rides"],
                          cred["no_shows"]), (1, 0, 0))

    def test_rides_and_no_shows_are_recorded_after_settling(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        set_score(s, A, 50)
        s.box["t"] = SLOT + MIN
        s.confirm_ride(A, a)
        s.report_no_show(A, a, s._handle(B))
        s.box["t"] = SLOT + 3 * HOUR
        s.my_requests(A)
        self.assertEqual(self.history(s, A), [("rode", credibility.RODE_REWARD)])
        self.assertEqual(self.history(s, B), [("no_show", credibility.NO_SHOW_PENALTY)])
        self.assertEqual(s.profile(A)["credibility"]["rides"], 1)
        self.assertEqual(s.profile(B)["credibility"]["no_shows"], 1)

    def test_a_reward_at_the_maximum_shows_as_zero(self):
        s = fresh(A, B)
        set_score(s, A, credibility.HIGH)       # T21: nobody starts there now
        a, b = post(s, A), post(s, B)
        s.box["t"] = SLOT + MIN
        s.confirm_ride(A, a)
        s.box["t"] = SLOT + 3 * HOUR
        s.my_requests(A)
        self.assertEqual(s.score(A), credibility.HIGH)
        self.assertEqual(self.history(s, A), [("rode", 0)])
        self.assertEqual(s.profile(A)["credibility"]["rides"], 1)

    def test_start_plus_every_recorded_change_is_the_score(self):
        s = fresh(A, B)
        for day in range(3):                   # three late cancels: -30
            s.box["t"] = NOW + day * 24 * HOUR
            slot = SLOT + day * 24 * HOUR
            a, b = post(s, A, slots=(slot,)), post(s, B, slots=(slot,))
            at(s, slot, 60)
            s.cancel(A, a)
            s.cancel(B, b)                     # B is waiting again: free
        s.box["t"] = NOW + 5 * 24 * HOUR       # then a ride: +2
        slot = SLOT + 5 * 24 * HOUR
        a, b = post(s, A, slots=(slot,)), post(s, B, slots=(slot,))
        s.box["t"] = slot + MIN
        s.confirm_ride(A, a)
        s.box["t"] = slot + 3 * HOUR
        s.my_requests(A)
        cred = s.profile(A)["credibility"]
        # T21: over these six days part of the -30 has faded back
        self.assertEqual(s.score(A), credibility.START - 30
                         + credibility.RODE_REWARD + cred["faded"])
        self.assertEqual(credibility.START + sum(
            h["change"] for h in cred["history"]), s.score(A))
        self.assertEqual(cred["score"], s.score(A))

    def test_the_rule_comes_from_the_code_and_no_other_rider_is_named(self):
        server = live(self, fresh())
        a, b = server.sign_in(A), server.sign_in(B)
        body = {"destination": "kudasan", "slots": [SLOT],
                "handbags": 0, "suitcases": 0}
        ra = json.loads(server.call("POST", "/requests", body, a)[1])["request"]
        server.call("POST", "/requests", body, b)
        at(server.store, SLOT, 60)
        server.call("POST", f"/requests/{ra}/cancel", {}, a)
        code, text = server.call("GET", "/me", session=a)
        rule = json.loads(text)["credibility"]["rule"]
        self.assertEqual(rule, {
            "start": credibility.START, "min": credibility.LOW,
            "max": credibility.HIGH,
            "late_cancel": credibility.LATE_CANCEL_PENALTY,
            "no_show": credibility.NO_SHOW_PENALTY,
            "rode": credibility.RODE_REWARD})
        self.assertNotIn(B, text)
        self.assertNotIn("bhav", text)

    def test_the_account_sheet_shows_the_rule_and_history(self):
        page = (pathlib.Path(__file__).resolve().parent.parent
                / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="sheet-rule"', page)
        self.assertIn('id="sheet-history"', page)
        self.assertIn("renderCredibility(m.credibility)", page)
        self.assertNotIn("Cancelling late costs 10", page)   # rule from the server


class T19_EstimatedFareAndShare(unittest.TestCase):
    def test_split_adds_up_and_differs_by_at_most_a_rupee(self):
        from app import fares
        self.assertEqual(fares.split(403, 4), [101, 101, 101, 100])
        for amount in (50, 99, 403, 1000):
            for n in (1, 2, 3, 4):
                shares = fares.split(amount, n)
                self.assertEqual(sum(shares), amount)
                self.assertLessEqual(max(shares) - min(shares), 1)
        with self.assertRaises(ValueError):
            fares.split(100, 0)

    def test_fare_is_base_plus_per_km(self):
        from app import fares
        self.assertEqual(fares.total(10), round(fares.BASE + 10 * fares.PER_KM))

    def test_the_estimate_carries_its_rates_so_the_page_can_show_the_sum(self):
        from app import fares
        f = fares.estimate(10, 2, "maps")
        self.assertEqual((f["base"], f["per_km"]), (fares.BASE, fares.PER_KM))
        self.assertEqual(f["total"], round(f["base"] + f["per_km"] * f["km"]))

    def test_a_trip_of_two_shows_half_each_and_the_saving(self):
        from app import fares
        s = fresh(A, B)
        a = post(s, A, destination="airport")
        post(s, B, destination="airport")
        fare = s.my_trips(A)["trips"][0]["fare"]
        self.assertEqual(fare["riders"], 2)
        self.assertEqual(fare["your_share"] + fares.split(fare["total"], 2)[1],
                         fare["total"])
        self.assertEqual(fare["you_save"], fare["total"] - fare["your_share"])
        self.assertGreater(fare["you_save"], 0)
        self.assertEqual(s.request(a).destination, "airport")

    def test_waiting_rider_sees_solo_fare_and_full_cab_share(self):
        from app import fares
        s = fresh(A)
        post(s, A, destination="gift_city")
        fare = s.my_trips(A)["requests"][0]["fare"]
        self.assertEqual(fare["your_share"], fare["total"])
        self.assertEqual(fare["full_cab_share"],
                         fares.split(fare["total"], matching.MAX_SEATS)[-1])

    def test_maps_answer_replaces_the_estimate_and_a_failure_keeps_it(self):
        s = fresh()
        km, source = s.route_km("airport")
        self.assertEqual(source, "estimate")
        self.assertGreater(km, 0)
        s.warm_routes(lambda a, b: None)              # maps service down
        self.assertEqual(s.route_km("airport")[1], "estimate")
        s.warm_routes(lambda a, b: 31.4)
        self.assertEqual(s.route_km("airport"), (31.4, "maps"))
        s.warm_routes(lambda a, b: 30.0)              # refreshed, not doubled
        self.assertEqual(s.route_km("airport"), (30.0, "maps"))
        self.assertEqual(count(s, "routes"), len(places_list()))

    def test_missing_road_distances_are_retried_until_they_arrive(self):
        s = fresh()
        calls, waits = [], []

        def flaky(a, b):                  # the first round answers nothing
            calls.append(b)
            return None if len(calls) <= len(places_list()) else 12.0
        s.warm_routes = (lambda real: lambda **kw: real(lookup=flaky, **{
            k: v for k, v in kw.items() if k != "pause"}))(s.warm_routes)
        self.assertEqual(s.keep_routes_warm(tries=3, every=5,
                                            sleep=waits.append), 0)
        self.assertEqual(waits, [5])
        self.assertTrue(all(s.route_km(p) == (12.0, "maps")
                            for p in places_list()))
        self.assertEqual(len(calls), 2 * len(places_list()))

    def test_the_second_maps_server_is_tried_when_the_first_fails(self):
        from app import geo
        tried = []

        class Answer:
            def __init__(self, km): self.km = km
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self):
                return json.dumps({"routes": [{"distance": self.km * 1000}]}).encode()

        def urlopen(req, timeout):
            tried.append(req.full_url.split("/route/")[0])
            if len(tried) == 1:
                raise OSError("handshake failure")
            return Answer(23.7)
        with mock.patch.dict("os.environ", {}, clear=False), \
                mock.patch("urllib.request.urlopen", urlopen):
            os_env = __import__("os").environ
            os_env.pop("ROUTING_URL", None)
            os_env.pop("ROUTING", None)
            km = geo.road_km((23.21, 72.68), (23.07, 72.63))
        self.assertEqual(km, 23.7)
        self.assertEqual(tried, [geo.OSRM, geo.OSRM_DE])
        self.assertEqual(geo.STATUS["server"], geo.OSRM_DE)
        self.assertIn("handshake failure", geo.STATUS["last_error"])

    def test_when_every_server_fails_the_estimate_stays_and_says_why(self):
        from app import geo

        def urlopen(req, timeout):
            raise OSError("no route out")
        with mock.patch("urllib.request.urlopen", urlopen), \
                mock.patch.dict("os.environ", {"ROUTING_URL": "https://a, https://b"}):
            self.assertIsNone(geo.road_km((23.21, 72.68), (23.07, 72.63)))
        s = fresh()
        app = live(self, s)
        status = json.loads(app.call("GET", "/places")[1])["routing"]
        self.assertEqual(status["road_distances"], 0)
        self.assertEqual(status["stops"], len(places_list()))
        self.assertIn("no route out", status["last_error"])

    def test_on_azure_the_first_request_starts_the_lookup_once(self):
        # the live site never ran main(), so nothing ever fetched a road
        # distance (/places said lookup_started: false)
        s = fresh()
        started = []
        s.keep_routes_warm = lambda: started.append(1)
        s.keep_legs_warm = lambda: None       # the second half of the job (T26)
        app = live(self, s)
        app.call("GET", "/places")
        self.assertEqual(started, [])                 # not outside Azure
        with mock.patch.dict("os.environ", {"WEBSITE_HOSTNAME": "x.azurewebsites.net"}):
            for _ in range(3):
                app.call("GET", "/places")
        s._lookup_thread.join(timeout=2)
        self.assertEqual(started, [1])                # once, not per request

    def test_the_place_list_carries_the_solo_fare(self):
        s = fresh()
        app = live(self, s)
        body = json.loads(app.call("GET", "/places")[1])["places"]
        self.assertTrue(all(p["fare"]["total"] > 0 for p in body))


def places_list():
    from app import places
    return [p for p in places.PLACES if p != places.CAMPUS]


class T17_NothingChangesOnceSettled(unittest.TestCase):
    """Issue #95: confirming or reporting after the ride settled answered
    'confirmed' / 'reported' and changed nothing."""

    def test_confirm_and_report_are_refused_after_settling(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        s.box["t"] = SLOT + 2 * HOUR + MIN
        s.settle_due()
        handle = s._handle(B)
        before = (s.score(A), s.score(B), count(s, "reports"))
        with self.assertRaises(Error):
            s.confirm_ride(A, a)
        with self.assertRaises(Error):
            s.report_no_show(A, a, handle)
        self.assertEqual((s.score(A), s.score(B), count(s, "reports")), before)
        self.assertFalse(s._row(a)["rode"])

    def test_the_two_hour_cut_off_applies_before_anyone_settles(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        s.box["t"] = SLOT + 2 * HOUR          # nobody has read since
        with self.assertRaises(Error):
            s.confirm_ride(A, a)


class T16_AMessageNeverReachesACabYouJustLeft(unittest.TestCase):
    """Issue #95: membership was read before the lock, so a message sent
    while the rider cancelled reached the cab they had just left."""

    def test_a_cancel_between_check_and_insert_refuses_the_message(self):
        s = fresh(A, B, C)
        a, b, c = post(s, A), post(s, B), post(s, C)
        cab = s._row(a)["cab_id"]
        real = s._own
        calls = []

        def own(email, rid):
            row = real(email, rid)
            if not calls:                      # the moment between the two
                calls.append(1)
                s.cancel(A, a)
            return row
        s._own = own
        with self.assertRaises(Error):
            s.send_message(A, a, "still here?")
        s._own = real
        self.assertEqual(s.db.one("SELECT COUNT(*) AS n FROM messages "
                                  "WHERE cab_id=?", (cab,))["n"], 0)


class T29_NotificationPagesNeverRepeat(unittest.TestCase):
    """Issue #95: a merged chat notification took a new time but kept its
    old id, so pages cut by id repeated it and pushed the newest down."""

    def test_every_page_size_lists_each_once_newest_first(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        s.send_message(B, b, "first")          # A's message notification
        for i in range(35):                    # newer notifications for A
            s.box["t"] += MIN
            s._notify(A, "soon", f"n{i}", "x", None, None, f"t:{i}")
        s.box["t"] += MIN
        s.send_message(B, b, "latest")         # merges into the old one
        whole = s.notifications(A, limit=100)["notifications"]
        self.assertEqual(whole[0]["kind"], "message")
        self.assertIn("latest", whole[0]["body"])
        self.assertEqual(sum(n["kind"] == "message" for n in whole), 1)
        for size in (1, 5, 10, 30):
            seen, before = [], None
            while True:
                page = s.notifications(A, limit=size, before=before)
                seen += [n["id"] for n in page["notifications"]]
                before = page["older"]
                if not before:
                    break
            self.assertEqual(seen, [n["id"] for n in whole], size)


class T20_UnseatedAtTheFreezeIsToldWhy(unittest.TestCase):
    """Issue #95: a rider the freeze regroup left without a seat was told
    'Your co-rider cancelled', which did not happen."""

    def test_the_notice_says_the_final_groups_changed(self):
        s = fresh(A, B, C)
        l1 = s.post_request(A, "kudasan", "from_campus", [SLOT], 0, 0, 1, "auto")
        l2 = s.post_request(B, "kudasan", "from_campus", [SLOT], 0, 0, 2, "auto")
        w = s.post_request(C, "kudasan", "from_campus", [SLOT], 0, 0, 2, "auto")
        self.assertEqual(s._row(w)["state"], "waiting")    # the auto is full
        for e, sc in ((A, 100), (B, 10), (C, 100)):
            set_score(s, e, sc)
        at(s, SLOT, 14)
        s.regroup_due()
        self.assertEqual(s._row(l2)["state"], "waiting")
        self.assertEqual(s._row(l2)["notice"], "regrouped_out")
        news = [n for n in s.notifications(B)["notifications"]
                if n["kind"] == "changed"]
        self.assertTrue(news)
        self.assertNotIn("cancel", json.dumps(news).lower())
        self.assertEqual(s._row(l1)["state"], "grouped")


class T29_TheHourReminderOnlyInsideItsHour(unittest.TestCase):
    """Issue #95: widening the 'leaving in about an hour' window to three
    hours kept every test green."""

    def soon(self, s):
        return [n for n in s.notifications(A)["notifications"]
                if n["kind"] == "soon"]

    def test_not_at_61_minutes_exactly_once_at_59(self):
        s = fresh(A, B)
        post(s, A), post(s, B)
        for minutes in (180, 120, 61):
            at(s, SLOT, minutes)
            self.assertEqual(self.soon(s), [], minutes)
        at(s, SLOT, 59)
        self.soon(s)
        self.assertEqual(len(self.soon(s)), 1)


class T18_GpsCheckInAtThePickup(unittest.TestCase):
    def setUp(self):
        from app import checkin
        self.checkin = checkin
        self.s = fresh(A, B, C)
        self.a, self.b = post(self.s, A), post(self.s, B)
        self.here = checkin.campus_point()
        # about 1 km north of the pickup point
        self.far = (self.here[0] + 0.009, self.here[1])

    def test_window_is_ten_minutes_either_side(self):
        at(self.s, SLOT, 11)
        with self.assertRaises(Error):
            self.s.check_in(A, self.a, *self.here)
        at(self.s, SLOT, -11)
        with self.assertRaises(Error):
            self.s.check_in(A, self.a, *self.here)
        at(self.s, SLOT, 10)
        self.assertEqual(self.s.check_in(A, self.a, *self.here), "checked in")

    def test_outside_the_radius_says_how_far(self):
        at(self.s, SLOT, 5)
        with self.assertRaises(Error) as e:
            self.s.check_in(A, self.a, *self.far)
        self.assertIn(" m from the pickup point", str(e.exception))
        self.assertFalse(self.s._row(self.a)["checked_in"])

    def test_not_a_real_position(self):
        at(self.s, SLOT, 5)
        for lat, lng in ((None, 1), ("x", 2), (91, 0), (0, 181),
                         (float("nan"), 0), (True, False)):
            with self.assertRaises(Error):
                self.s.check_in(A, self.a, lat, lng)

    def test_counts_as_riding_and_cannot_be_reported(self):
        at(self.s, SLOT, 5)
        self.s.check_in(A, self.a, *self.here)
        at(self.s, SLOT, -1)
        with self.assertRaises(Error):
            self.s.report_no_show(B, self.b, self.s._handle(A))
        before = self.s.score(A)
        at(self.s, SLOT, -3 * 60)
        self.s.settle_due()
        self.assertEqual(self.s.score(A), credibility.after_rode(before))

    def test_a_report_made_before_the_check_in_does_not_count(self):
        at(self.s, SLOT, -1)
        self.s.report_no_show(B, self.b, self.s._handle(A))
        self.s.check_in(A, self.a, *self.here)
        before = self.s.score(A)
        at(self.s, SLOT, -3 * 60)
        self.s.settle_due()
        self.assertEqual(self.s.score(A), credibility.after_rode(before))

    def test_waiting_rider_and_other_student_cannot(self):
        c = post(self.s, C, slots=(LATER,))
        at(self.s, LATER, 5)
        with self.assertRaises(Error):
            self.s.check_in(C, c, *self.here)
        at(self.s, SLOT, 5)
        with self.assertRaises(NotYours):
            self.s.check_in(C, self.a, *self.here)

    def test_coming_back_the_pickup_is_the_stop(self):
        from app import places
        s = fresh(A, B)
        a = post(s, A, direction="to_campus")
        post(s, B, direction="to_campus")
        at(s, SLOT, 5)
        with self.assertRaises(Error):
            s.check_in(A, a, *self.here)                 # campus is not it
        self.assertEqual(s.check_in(A, a, *places.coords("kudasan")), "checked in")

    def test_the_page_is_allowed_to_ask_for_location(self):
        # the security headers once blocked geolocation for every page,
        # which made check-in impossible in a real browser
        app = live(self, fresh())
        req = urllib.request.Request(app.base + "/")
        with urllib.request.urlopen(req, timeout=5) as r:
            policy = r.headers["Permissions-Policy"]
        self.assertIn("geolocation=(self)", policy)
        self.assertIn("camera=()", policy)

    def test_the_pickup_point_and_radius_come_from_settings(self):
        with mock.patch.dict("os.environ", {"CHECKIN_LAT": "23.0",
                                            "CHECKIN_LNG": "72.0",
                                            "CHECKIN_RADIUS_M": "40"}):
            self.assertEqual(self.checkin.campus_point(), (23.0, 72.0))
            self.assertEqual(self.checkin.radius_m(), 40.0)

    def test_over_http_and_in_my_trips(self):
        app = live(self, self.s)
        sa = app.sign_in(A)
        at(self.s, SLOT, 5)
        card = self.s.my_trips(A)["trips"][0]["checkin"]
        self.assertTrue(card["open"])
        self.assertFalse(card["done"])
        code, _ = app.call("POST", f"/requests/{self.a}/checkin",
                           {"lat": self.far[0], "lng": self.far[1]}, sa)
        self.assertEqual(code, 400)
        code, _ = app.call("POST", f"/requests/{self.a}/checkin",
                           {"lat": self.here[0], "lng": self.here[1]}, sa)
        self.assertEqual(code, 200)
        self.assertTrue(self.s.my_trips(A)["trips"][0]["checkin"]["done"])
        self.assertTrue(self.s.my_trips(B)["trips"][0]["riders"][1]["checked_in"])


class T20_OneFinalRegroupAtTheFreeze(unittest.TestCase):
    def reqs(self, *scores):
        return [matching.Req(i, "kudasan", "from_campus", (SLOT,), score=sc,
                             created=i) for i, sc in enumerate(scores)]

    def test_nobody_left_out_for_their_score(self):
        groups, alone = matching.regroup(self.reqs(100, 100, 100, 100, 60))
        self.assertEqual(alone, [])
        self.assertEqual(sorted(len(g) for g in groups), [2, 3])

    def test_similar_scores_ride_together(self):
        groups, alone = matching.regroup(
            self.reqs(25, 100, 40, 95, 30, 90, 35, 85))
        self.assertEqual(alone, [])
        self.assertEqual(sorted(sorted(r.score for r in g) for g in groups),
                         [[25, 30, 35, 40], [85, 90, 95, 100]])

    def test_luggage_still_fits_and_a_lone_rider_is_unmatched(self):
        groups, alone = matching.regroup(self.reqs(100))
        self.assertEqual((groups, len(alone)), ([], 1))
        rs = self.reqs(100, 90, 80)
        for r in rs:
            r.suitcases = 2                   # no two fit in one cab
        groups, alone = matching.regroup(rs)
        self.assertEqual((groups, len(alone)), ([], 3))
        rs = self.reqs(100, 90, 80, 70, 60)
        rs[0].suitcases = 3
        groups, alone = matching.regroup(rs)
        for g in groups:
            self.assertTrue(matching.fits(g))

    def test_the_rider_pushed_out_earlier_rides_after_all(self):
        s = fresh(A, B, C, D, E)
        set_score(s, E, 60)
        ids = {e: post(s, e) for e in (E, A, B, C)}
        at(s, SLOT, 60)
        ids[D] = post(s, D)                       # T8: the 60 is pushed out
        self.assertEqual(s.view(E, ids[E])["state"], "waiting")
        at(s, SLOT, 15)
        s.regroup_due()
        self.assertEqual(s.view(E, ids[E])["state"], "grouped")
        sizes = sorted(len(g) for g in s.groups())
        self.assertEqual(sizes, [2, 3])
        self.assertEqual(len(s.group_of(ids[E])), 2)

    def eight(self):
        more = [f"r{i}@iitgn.ac.in" for i in range(8)]
        s = fresh(*more)
        scores = (25, 100, 40, 95, 30, 90, 35, 85)
        for e, sc in zip(more, scores):
            set_score(s, e, sc)
        ids = {e: post(s, e) for e in more}
        return s, more, scores, ids

    def test_eight_riders_end_up_by_score(self):
        s, more, scores, ids = self.eight()
        at(s, SLOT, 14)
        s.my_trips(more[0])                       # any read runs it
        by_cab = {}
        for e, sc in zip(more, scores):
            by_cab.setdefault(s._row(ids[e])["cab_id"], []).append(sc)
        self.assertEqual(sorted(sorted(v) for v in by_cab.values()),
                         [[25, 30, 35, 40], [85, 90, 95, 100]])

    def test_runs_once_keeps_acceptance_and_tells_who_moved(self):
        s, more, scores, ids = self.eight()
        before = {e: s._row(ids[e])["cab_id"] for e in more}
        for e in more:
            s.accept(e, ids[e])
        at(s, SLOT, 15)
        s.regroup_due()
        after = {e: s._row(ids[e])["cab_id"] for e in more}
        self.assertTrue(all(s._row(ids[e])["accepted"] for e in more))
        moved = [e for e in more if s._row(ids[e])["notice"] == "regrouped"]
        self.assertTrue(moved)
        self.assertNotEqual(before, after)
        set_score(s, more[0], 100)                # too late to matter
        at(s, SLOT, 10)
        self.assertEqual(s.regroup_due(), 0)
        self.assertEqual({e: s._row(ids[e])["cab_id"] for e in more}, after)

    def test_before_the_freeze_nothing_regroups(self):
        s, more, scores, ids = self.eight()
        before = {e: s._row(ids[e])["cab_id"] for e in more}
        at(s, SLOT, 16)
        self.assertEqual(s.regroup_due(), 0)
        self.assertEqual({e: s._row(ids[e])["cab_id"] for e in more}, before)

    def test_a_cab_keeps_its_thread(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        s.send_message(A, a, "mess gate")
        at(s, SLOT, 15)
        s.regroup_due()
        self.assertEqual([m["body"] for m in s.messages(B, b)], ["mess gate"])


class T20_TheFreezeNeverTakesASeatAway(unittest.TestCase):
    """Issue #90: the greedy fill at the freeze could seat fewer riders than
    were already seated, 15 minutes before leaving."""

    def test_the_review_example_keeps_all_five_seated(self):
        s = fresh(A, B, C, D, E)
        riders = ((A, 90, "rakshashakti", 1, 1), (B, 70, "rakshashakti", 0, 1),
                  (C, 80, "airport", 2, 0), (D, 60, "kudasan", 0, 1),
                  (E, 100, "kudasan", 0, 2))
        ids = {}
        for e, sc, stop, bags, cases in riders:
            set_score(s, e, sc)
            ids[e] = post(s, e, destination=stop, handbags=bags,
                          suitcases=cases)
        at(s, SLOT, 60)
        before = [i for i in ids.values() if s._row(i)["state"] == "grouped"]
        self.assertEqual(len(before), 5)
        at(s, SLOT, 14)
        s.regroup_due()
        for e, rid in ids.items():
            self.assertEqual(s._row(rid)["state"], "grouped", e)
            self.assertNotEqual(s._row(rid)["notice"], "partner_left", e)

    def test_six_riders_split_by_score_with_no_spread(self):
        # issue #28: 0, 100, 0, 100, 0, 100 used to come back as a 0 riding
        # with three 100s; two cabs of three seat everyone with spread 0
        rs = [matching.Req(i, "kudasan", "from_campus", (SLOT,), score=sc,
                           created=i)
              for i, sc in enumerate((0, 100, 0, 100, 0, 100))]
        groups, alone = matching.regroup(rs)
        self.assertEqual(alone, [])
        self.assertEqual(sorted(sorted(r.score for r in g) for g in groups),
                         [[0, 0, 0], [100, 100, 100]])
        self.assertEqual(sum(max(r.score for r in g) - min(r.score for r in g)
                             for g in groups), 0)

    @staticmethod
    def most_seated(reqs):
        """Exhaustive: the most people any arrangement seats."""
        best = 0

        def walk(i, groups):
            nonlocal best
            if i == len(reqs):
                best = max(best, sum(matching.people(g) for g in groups
                                     if len(g) >= 2))
                return
            for g in groups:
                if matching.fits(g + [reqs[i]]):
                    g.append(reqs[i]); walk(i + 1, groups); g.pop()
            groups.append([reqs[i]]); walk(i + 1, groups); groups.pop()
        walk(0, [])
        return best

    def test_random_riders_are_seated_as_well_as_possible(self):
        import random
        rnd = random.Random(90)
        stops = ("kudasan", "airport", "rakshashakti", "dholakuva_metro",
                 "sargasan")
        for _ in range(150):
            n = rnd.randint(2, 7)
            reqs = [matching.Req(i, rnd.choice(stops), "from_campus", (SLOT,),
                                 handbags=rnd.randint(0, 2),
                                 suitcases=rnd.randint(0, 2),
                                 score=rnd.choice((20, 50, 70, 90, 100)),
                                 created=i, party=rnd.choice((1, 1, 1, 2)))
                    for i in range(n)]
            # the groups as they stood: any arrangement that fits
            current, pool = [], list(reqs)
            rnd.shuffle(pool)
            for r in pool:
                home = [g for g in current if matching.fits(g + [r])]
                (rnd.choice(home).append(r) if home and rnd.random() < 0.8
                 else current.append([r]))
            groups, alone = matching.regroup(reqs, current)
            got = sum(matching.people(g) for g in groups)
            for g in groups:
                self.assertTrue(len(g) >= 2 and matching.fits(g), g)
            ids = [r.id for g in groups for r in g]
            self.assertEqual(len(ids), len(set(ids)))     # one seat each
            self.assertEqual(len(alone) + sum(map(len, groups)), n)
            self.assertGreaterEqual(got, sum(matching.people(g)
                                             for g in current if len(g) >= 2))
            self.assertEqual(got, self.most_seated(reqs), reqs)


class T21_StartInTheMiddleAndMistakesFade(unittest.TestCase):
    def test_a_new_student_starts_at_100(self):
        # T21 amended (Nov 2026): the start moved from 70 to 100
        s = fresh(A)
        self.assertEqual(credibility.START, 100)
        self.assertEqual(s.score(A), 100)

    def no_show(self, s):
        a, b = post(s, A), post(s, B)
        s.box["t"] = SLOT + MIN
        s.report_no_show(B, b, s._handle(A))
        s.box["t"] = SLOT + 3 * HOUR
        s.settle_due()
        self.assertEqual(s.score(A), credibility.START + credibility.NO_SHOW_PENALTY)
        return SLOT + 3 * HOUR

    def test_half_the_gap_back_every_thirty_days(self):
        s = fresh(A, B)
        when = self.no_show(s)
        s.box["t"] = when + 30 * credibility.DAY
        back = -credibility.NO_SHOW_PENALTY // 2          # half the gap
        self.assertEqual(s.score(A),
                         credibility.START + credibility.NO_SHOW_PENALTY + back)
        hist = s.profile(A)["credibility"]["history"]
        self.assertEqual((hist[0]["reason"], hist[0]["change"]), ("fading", back))
        s.box["t"] = when + 400 * credibility.DAY
        self.assertEqual(s.score(A), credibility.START)    # never past it
        s.box["t"] = when + 800 * credibility.DAY
        self.assertEqual(s.score(A), credibility.START)
        cred = s.profile(A)["credibility"]
        self.assertEqual(credibility.START + sum(
            h["change"] for h in cred["history"]), s.score(A))

    def test_a_ride_at_the_start_stays_there_and_never_fades(self):
        # T21 amended: the start is now the maximum, so a ride at 100 earns
        # nothing more and the score stays at 100 for good
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        s.box["t"] = SLOT + MIN
        s.confirm_ride(A, a)
        s.box["t"] = SLOT + 3 * HOUR
        s.settle_due()
        self.assertEqual(s.score(A), credibility.HIGH)
        s.box["t"] += 365 * credibility.DAY
        self.assertEqual(s.score(A), credibility.HIGH)

    def test_the_fade_rule(self):
        # T21 amended: gaps are measured from the new start, 100
        self.assertEqual(credibility.faded(45, 30 * credibility.DAY), 72.5)
        self.assertEqual(credibility.faded(100, 999 * credibility.DAY), 100)
        self.assertEqual(credibility.faded(45, 0), 45)



class T24_TheFrontPageShowsEveryRideToJoin(unittest.TestCase):
    def test_every_place_and_direction_soonest_first(self):
        s = fresh(A, B, C, D)
        post(s, A, slots=(LATER,), destination="airport")
        post(s, B, slots=(SLOT,), destination="kudasan", direction="to_campus")
        rides = s.browse(D)
        self.assertEqual([(r["destination"], r["direction"], r["departure"])
                          for r in rides],
                         [("kudasan", "to_campus", SLOT),
                          ("airport", "from_campus", LATER)])
        self.assertEqual(rides[0]["going"], 1)
        self.assertEqual(rides[0]["seats_free"], matching.MAX_SEATS - 1)
        self.assertEqual(rides[0]["fare"]["riders"], 2)
        self.assertEqual([r["destination"] for r in s.browse(D, "from_campus")],
                         ["airport"])

    def test_full_soon_own_and_held_times_are_left_out(self):
        s = fresh(A, B, C, D, E, F)
        for e in (A, B, C, D):
            post(s, e, slots=(SLOT,))                  # a full cab
        post(s, E, slots=(LATER,))                     # E's own trip
        self.assertEqual(s.browse(F), [r for r in s.browse(F)
                                       if r["departure"] == LATER])
        self.assertEqual(s.browse(E), [])              # own trip, full cab
        post(s, F, slots=(LATER,), destination="gift_city")
        self.assertEqual(s.browse(F), [])              # F already holds LATER
        at(s, LATER, 10)                               # T34: still listed
        self.assertTrue(s.browse(C))
        at(s, LATER, 0)
        self.assertEqual(s.browse(C), [])              # it has left

    def test_an_auto_is_listed_as_an_auto_and_nobody_is_named(self):
        s = fresh(A, B)
        s.post_request(A, "gift_city", "from_campus", [SLOT], 0, 0, 1, "auto")
        rides = s.browse(B)
        self.assertEqual([(r["vehicle"], r["seats"]) for r in rides],
                         [("auto", matching.VEHICLES["auto"]["seats"])])
        text = repr(rides)
        for leak in ("asha", "@", s._handle(A)):
            self.assertNotIn(leak, text)

    def test_joining_a_listed_ride_groups_you_into_it(self):
        s = fresh(A, B)
        a = post(s, A, slots=(SLOT, LATER))
        ride = s.browse(B)[0]
        b = s.join_time(B, ride["destination"], ride["direction"],
                        ride["departure"], 0, 0, 1, ride["vehicle"])
        self.assertEqual(sorted(s.group_of(a)), sorted([a, b]))

    def test_over_http_needs_a_session(self):
        s = fresh(A, B)
        post(s, A)
        app = live(self, s)
        self.assertEqual(app.call("GET", "/browse")[0], 401)
        code, text = app.call("GET", "/browse?direction=from_campus",
                              session=app.sign_in(B))
        self.assertEqual(code, 200)
        self.assertEqual(len(json.loads(text)["rides"]), 1)
        import re                     # whole words: "rakshashakti" contains "asha"
        self.assertIsNone(re.search(r"\basha\b|@iitgn|relay-", text))


class T27_LongListsComeAPageAtATime(unittest.TestCase):
    """T27: the feed, past trips, a chat and the request list grow with
    every rider, so each comes a page at a time with a cursor for the next;
    following the cursors gives exactly the whole list, in the same order."""

    def feed(self):
        s = fresh(A, B, C, D, E, F)
        # five rides spread over weeks, so a page has to look further ahead;
        # B waits with two times a week apart, one ride offering both (T26)
        s.first = post(s, A, slots=(SLOT,))
        post(s, B, slots=(SLOT + HOUR, SLOT + 9 * DAY))
        post(s, C, slots=(SLOT + 3 * DAY,), destination="airport")
        post(s, F, slots=(SLOT + 9 * DAY,), destination="airport")
        post(s, E, slots=(SLOT + 20 * DAY,), direction="to_campus")
        return s

    def pages(self, s, email, limit, **kw):
        seen, after = [], None
        while True:
            page = s.browse_page(email, limit=limit, after=after, **kw)
            self.assertLessEqual(len(page["rides"]), limit)
            seen.append(page["rides"])
            after = page["next"]
            if after is None:
                return seen

    def test_feed_pages_add_up_to_the_whole_feed(self):
        s = self.feed()
        whole = s.browse(D)
        self.assertEqual(len(whole), 5)
        self.assertEqual(whole[1]["times"], [SLOT + HOUR, SLOT + 9 * DAY])
        for limit in (1, 2, 3, 4, 5, 50):
            pages = self.pages(s, D, limit)
            self.assertEqual([r for p in pages for r in p], whole)
            self.assertEqual(len(pages), max(1, -(-len(whole) // limit)))
        self.assertEqual([r for p in self.pages(s, D, 2,
                                                direction="from_campus")
                          for r in p], s.browse(D, "from_campus"))

    def test_the_default_page_and_the_cap(self):
        s = self.feed()
        page = s.browse_page(D)
        self.assertEqual((page["rides"], page["next"]), (s.browse(D), None))
        self.assertEqual(s.FEED_PAGE, 50)
        s.FEED_PAGE_MAX = 3                     # the cap applies to any ask
        self.assertEqual(len(s.browse_page(D, limit=1000)["rides"]), 3)
        for bad in (0, -1, "x", 2.5, True):
            with self.assertRaises(Error):
                s.browse_page(D, limit=bad)
        for bad in ("nope", "1~kudasan", "nan~a~b~c", "1~kudasan~up~cab"):
            with self.assertRaises(Error):
                s.browse_page(D, after=bad)

    def test_a_ride_going_between_pages_skips_and_repeats_nothing(self):
        s = self.feed()
        first = s.browse_page(D, limit=2)
        self.assertEqual([r["departure"] for r in first["rides"]],
                         [SLOT, SLOT + HOUR])
        s.cancel(A, s.first)                 # a ride on the first page goes
        rest = s.browse_page(D, limit=50, after=first["next"])["rides"]
        self.assertEqual([r["departure"] for r in rest],
                         [SLOT + 3 * DAY, SLOT + 9 * DAY, SLOT + 20 * DAY])

    def test_past_trips_newest_first_a_page_at_a_time(self):
        s = fresh(A, B)
        rides = []
        for k in range(3):                       # three rides, a day apart
            rides.append(post(s, A, slots=(SLOT + k * DAY,)))
            post(s, B, slots=(SLOT + k * DAY,))
        lone = post(s, A, slots=(SLOT + 4 * DAY,))   # nobody joins: expires
        s.box["t"] = SLOT + 5 * DAY
        whole = [x["request"] for x in s.my_trips(A)["past"]]
        self.assertEqual(whole, [lone] + rides[::-1])
        self.assertIsNone(s.my_trips(A)["past_next"])
        got, cursor = [], None
        while True:
            out = s.my_trips(A, past_limit=2, past_before=cursor)
            self.assertLessEqual(len(out["past"]), 2)
            got += [x["request"] for x in out["past"]]
            cursor = out["past_next"]
            if cursor is None:
                break
        self.assertEqual(got, whole)
        with self.assertRaises(Error):
            s.my_trips(A, past_limit=2, past_before="yesterday")

    def test_a_chat_shows_the_latest_and_loads_older(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        for k in range(5):
            s.box["t"] = NOW + k * MIN
            s.send_message(A if k % 2 else B, a if k % 2 else b, f"m{k}")
        self.assertEqual([m["body"] for m in s.messages(A, a)],
                         ["m0", "m1", "m2", "m3", "m4"])
        page = s.messages_page(A, a, limit=2)
        self.assertEqual([m["body"] for m in page["messages"]], ["m3", "m4"])
        older = s.messages_page(A, a, limit=2, before=page["older"])
        self.assertEqual([m["body"] for m in older["messages"]], ["m1", "m2"])
        oldest = s.messages_page(A, a, limit=2, before=older["older"])
        self.assertEqual(([m["body"] for m in oldest["messages"]],
                          oldest["older"]), (["m0"], None))
        self.assertNotIn("@iitgn", repr(page))
        with self.assertRaises(NotYours):
            s.messages_page(B, a, limit=2)

    def test_over_http(self):
        s = self.feed()
        app = live(self, s)
        d = app.sign_in(D)
        code, text = app.call("GET", "/browse?limit=3", session=d)
        first = json.loads(text)
        self.assertEqual((code, len(first["rides"])), (200, 3))
        from urllib.parse import quote
        rest = json.loads(app.call(
            "GET", f"/browse?limit=50&after={quote(first['next'])}",
            session=d)[1])
        self.assertEqual(first["rides"] + rest["rides"], s.browse(D))
        self.assertIsNone(rest["next"])
        self.assertEqual(app.call("GET", "/browse?limit=0", session=d)[0], 400)
        self.assertEqual(app.call("GET", "/browse?after=x", session=d)[0], 400)
        trips = json.loads(app.call("GET", "/trips?past_limit=1",
                                    session=d)[1])
        self.assertIn("past_next", trips)
        reqs = json.loads(app.call("GET", "/requests?limit=1",
                                   session=app.sign_in(A))[1])
        self.assertEqual((len(reqs["requests"]), reqs["next"]), (1, None))
        self.assertEqual(app.call("GET", "/browse", session=None)[0], 401)

    def test_chat_and_requests_over_http(self):
        s = fresh()
        app = live(self, s)
        sa, sb = app.sign_in(A), app.sign_in(B)
        trip = {"destination": "kudasan", "slots": [SLOT],
                "handbags": 0, "suitcases": 0}
        ra = json.loads(app.call("POST", "/requests", trip, sa)[1])["request"]
        app.call("POST", "/requests", trip, sb)
        for k in range(3):
            s.box["t"] = NOW + k * MIN
            app.call("POST", f"/requests/{ra}/messages", {"body": f"m{k}"}, sa)
        page = json.loads(app.call(
            "GET", f"/requests/{ra}/messages?limit=2", session=sa)[1])
        self.assertEqual([m["body"] for m in page["messages"]], ["m1", "m2"])
        from urllib.parse import quote
        older = json.loads(app.call(
            "GET", f"/requests/{ra}/messages?limit=2&before="
                   f"{quote(page['older'])}", session=sa)[1])
        self.assertEqual(([m["body"] for m in older["messages"]],
                          older["older"]), (["m0"], None))
        for k in range(2):
            app.call("POST", "/requests", {**trip, "slots": [LATER + k * HOUR]},
                     sa)
        first = json.loads(app.call("GET", "/requests?limit=2", session=sa)[1])
        self.assertEqual(len(first["requests"]), 2)
        rest = json.loads(app.call(
            "GET", f"/requests?limit=2&before={first['next']}", session=sa)[1])
        self.assertEqual([r["request"] for r in first["requests"] + rest["requests"]],
                         sorted([r["request"] for r in first["requests"]
                                 + rest["requests"]], reverse=True))
        self.assertEqual((len(rest["requests"]), rest["next"]), (1, None))

    def test_the_page_loads_more_rides_older_trips_and_older_messages(self):
        page = PAGE.read_text(encoding="utf-8")
        self.assertIn("data-feed-more", page)
        self.assertIn("&after=", page)
        self.assertIn("data-older-trips", page)
        self.assertIn("past_before=", page)
        self.assertIn("data-older", page)
        self.assertIn("?before=", page)


class T28_NothingAClientSendsIsUnbounded(unittest.TestCase):
    """T28: one request cannot make the server read or store without limit:
    a body over MAX_BODY is refused unread, and a trip offers at most
    MAX_SLOTS times."""

    def raw(self, app, head):
        import socket
        host, port = app.base.replace("http://", "").split(":")
        with socket.create_connection((host, int(port)), timeout=5) as c:
            c.sendall(head.encode())
            data = b""
            while True:
                chunk = c.recv(65536)
                if not chunk:
                    break
                data += chunk
        return int(data.split()[1]), data

    def test_a_huge_body_is_refused_unread(self):
        from app.server import MAX_BODY
        s = fresh()
        app = live(self, s)
        token = app.sign_in(A)
        code, data = self.raw(app, (
            "POST /requests HTTP/1.1\r\nHost: x\r\n"
            f"Authorization: Bearer {token}\r\n"
            f"Content-Length: {10 ** 9}\r\n\r\n{{}}"))
        self.assertEqual(code, 413)
        self.assertIn(b"error", data)
        self.assertEqual(count(s, "requests"), 0)
        code, _ = self.raw(app, ("POST /signin HTTP/1.1\r\nHost: x\r\n"
                                 "Content-Length: lots\r\n\r\n"))
        self.assertEqual(code, 400)
        # a body just under the limit is still read and answered
        code, _ = app.call("POST", "/requests", {"pad": "x" * (MAX_BODY - 200)},
                           token)
        self.assertEqual(code, 400)               # no destination: refused

    def test_a_connection_that_never_finishes_is_dropped(self):
        import socket
        import time
        from app import server
        with mock.patch.object(server, "REQUEST_TIMEOUT", 0.5):
            app = live(self, fresh())
        host, port = app.base.replace("http://", "").split(":")
        with socket.create_connection((host, int(port)), timeout=5) as c:
            c.sendall(b"GET /config HTTP/1.1\r\nHost: x\r\n")   # never ends
            started = time.monotonic()
            self.assertEqual(c.recv(1024), b"")         # the server hung up
            self.assertLess(time.monotonic() - started, 4)

    def test_at_most_max_slots_times(self):
        from app.store import MAX_SLOTS
        s = fresh(A)
        too_many = [SLOT + k * HOUR for k in range(MAX_SLOTS + 1)]
        with self.assertRaises(Error):
            post(s, A, slots=too_many)
        self.assertEqual(count(s, "requests"), 0)
        rid = post(s, A, slots=too_many[:MAX_SLOTS])
        self.assertEqual(len(s.view(A, rid)["slots"]), MAX_SLOTS)


class Scale_ReadsDoNotWaitForAWrite(unittest.TestCase):
    """On Postgres, reads outside a write go to a small pool of connections
    (docs/scale-review.md), so one slow write does not stall every page
    load; the write still sees its own changes and commits all or nothing.
    SQLite keeps one connection, so this only runs on Postgres."""

    def setUp(self):
        self.s = fresh(A)
        if not self.s.db.readers:
            self.skipTest("one shared connection (SQLite or DB_POOL=1)")

    def test_a_read_goes_ahead_while_a_write_is_open(self):
        s = self.s
        inside, done = threading.Event(), threading.Event()

        def writer():
            with s.lock:
                s.db.execute("UPDATE users SET name='Mid write' WHERE email=?",
                             (A,))
                # the writer sees its own change before it commits
                self.seen = s.db.one("SELECT name FROM users WHERE email=?",
                                     (A,))["name"]
                inside.set()
                done.wait(5)
        t = threading.Thread(target=writer)
        t.start()
        self.assertTrue(inside.wait(5))
        try:
            # not blocked by the open write, and never sees it half-done
            self.assertEqual(s.db.one("SELECT name FROM users WHERE email=?",
                                      (A,))["name"], "asha")
        finally:
            done.set()
            t.join(5)
        self.assertEqual(self.seen, "Mid write")
        self.assertEqual(s.db.one("SELECT name FROM users WHERE email=?",
                                  (A,))["name"], "Mid write")


class T26_RidersOnTheWayShareOneRide(unittest.TestCase):
    """T26: riders to stops on one route from campus share a vehicle, are
    dropped (or picked up) in order along it, and split the fare leg by
    leg. Stops on diverging branches never share."""

    def test_on_the_way_shares_and_diverging_branches_never(self):
        from app import places
        # kudasan is on the way to sargasan, in either order of asking
        self.assertTrue(places.can_share("kudasan", "sargasan"))
        self.assertTrue(places.can_share("sargasan", "kudasan"))
        self.assertTrue(places.one_route(
            ["rakshashakti", "sargasan", "kudasan", "dholakuva_metro"]))
        # the airport and kudasan part at rakshashakti: no detour allowed
        for a, b in (("airport", "kudasan"), ("gift_city", "dholakuva_metro"),
                     ("sabarmati", "sargasan"), ("maninagar", "airport")):
            self.assertFalse(places.can_share(a, b), (a, b))
            self.assertFalse(places.one_route([a, b]), (a, b))
        self.assertFalse(places.one_route(["rakshashakti", "kudasan", "airport"]))
        Req = matching.Req
        on = [Req(1, "kudasan", "from_campus", [SLOT]),
              Req(2, "sargasan", "from_campus", [SLOT])]
        self.assertTrue(matching.fits(on))
        self.assertFalse(matching.fits(
            on + [Req(3, "airport", "from_campus", [SLOT])]))

    def trip(self, *dests):
        from app import models
        members = [models.Request(id=i, email=e, destination=d,
                                  direction="from_campus", slots=(SLOT,),
                                  handbags=0, suitcases=0, state="grouped")
                   for i, (e, d) in enumerate(zip((A, B, C), dests), 1)]
        return models.Trip(id=1, destination=dests[-1],
                           direction="from_campus", departure=SLOT,
                           members=members)

    def req(self, dest):
        from app import models
        return models.Request(id=9, email=D, destination=dest,
                              direction="from_campus", slots=(SLOT,),
                              handbags=0, suitcases=0, state="waiting")

    def test_the_trip_is_still_the_one_seating_rule(self):
        t = self.trip("kudasan", "sargasan")
        for ok in ("dholakuva_metro", "rakshashakti", "kudasan",
                   "sargasan", "gandhinagar_capital"):
            self.assertIsNone(t.refusal(self.req(ok)), ok)
        for no in ("airport", "gift_city", "sabarmati"):
            self.assertIn("route", t.refusal(self.req(no)), no)
        self.assertEqual(t.stops, ["kudasan", "sargasan"])

    def three(self, direction="from_campus"):
        s = fresh(A, B, C, D)
        ids = {e: post(s, e, destination=d, direction=direction)
               for e, d in ((A, "rakshashakti"), (B, "kudasan"),
                            (C, "sargasan"))}
        return s, ids

    def test_three_stops_ride_together_and_the_cab_ends_at_the_farthest(self):
        s, ids = self.three()
        self.assertEqual(sorted(s.group_of(ids[A])), sorted(ids.values()))
        cab = s._row(ids[A])["cab_id"]
        self.assertEqual(s.trip(cab).destination, "sargasan")
        d = post(s, D, destination="airport")       # another branch
        self.assertIsNone(s.group_of(d))

    def test_drop_order_out_and_pick_up_order_back(self):
        for way, order in (("from_campus", ["rakshashakti", "kudasan", "sargasan"]),
                           ("to_campus", ["sargasan", "kudasan", "rakshashakti"])):
            s, ids = self.three(way)
            card = s.my_trips(B)["trips"][0]
            self.assertEqual([x["place"] for x in card["stops"]], order, way)
            self.assertEqual([x["you"] for x in card["stops"]],
                             [p == "kudasan" for p in order])
            self.assertEqual(card["destination"], "kudasan")   # B's own stop
            self.assertEqual(card["final"], "sargasan")
            legs = card["fare"]["legs"]
            first = legs[0]["from"] if way == "from_campus" else legs[-1]["to"]
            self.assertEqual(first, "iitgn")
            self.assertEqual(len(legs), 3)

    def test_the_final_stop_follows_the_farthest_rider(self):
        s = fresh(A, B, C)
        a, b = post(s, A), post(s, B)                       # both to kudasan
        cab = s._row(a)["cab_id"]
        self.assertEqual(s.trip(cab).destination, "kudasan")
        c = post(s, C, destination="gandhinagar_capital")   # farther on
        self.assertEqual(s._row(c)["cab_id"], cab)
        self.assertEqual(s.trip(cab).destination, "gandhinagar_capital")
        s.cancel(C, c)                                      # and back again
        self.assertEqual(s.trip(cab).destination, "kudasan")

    def test_per_leg_split_adds_up_and_an_early_stop_pays_less(self):
        from app import fares
        fare, shares, legs = fares.by_legs([9.0, 3.0, 3.0],
                                           [(0, 1), (1, 1), (2, 1)])
        self.assertEqual(fare, fares.total(15.0))
        self.assertEqual(sum(shares), fare)
        self.assertLess(shares[0], shares[1])
        self.assertLess(shares[1], shares[2])
        self.assertEqual([n for _, n in legs], [3, 2, 1])
        # a rider dropped early pays nothing for the legs after their stop
        _, longer, _ = fares.by_legs([9.0, 3.0, 10.0],
                                     [(0, 1), (1, 1), (2, 1)])
        self.assertEqual(longer[:2], shares[:2])
        # the flag-down is on the campus leg, shared by everyone aboard
        # (within a rupee: leg costs are scaled to the whole-rupee fare)
        self.assertAlmostEqual(legs[0][0], fares.BASE + 9.0 * fares.PER_KM, delta=1)
        # one stop is the plain equal split, people counted (T19, T22)
        for km, riders in ((10, [(0, 1)] * 3), (7.3, [(0, 2), (0, 1)])):
            fare, shares, _ = fares.by_legs([km], riders)
            each = fares.split(fare, sum(p for _, p in riders))
            self.assertEqual(shares[0], sum(each[:riders[0][1]]))
            self.assertEqual(sum(shares), fare)
        with self.assertRaises(ValueError):
            fares.by_legs([], [(0, 1)])

    def test_an_auto_is_split_by_leg_on_its_own_rate_card(self):
        from app import fares
        fare, shares, legs = fares.by_legs([9.0, 3.0], [(0, 1), (1, 1)], "auto")
        self.assertEqual(fare, fares.total(12.0, "auto"))       # 25 + 20 x 10.8
        self.assertEqual(sum(shares), fare)
        self.assertLess(shares[0], shares[1])
        self.assertAlmostEqual(legs[0][0], 25 + 20 * (9.0 - 1.2), delta=1)
        self.assertAlmostEqual(legs[1][0], 20 * 3.0, delta=1)

    def test_each_rider_sees_their_share_and_saving_against_going_alone(self):
        s, ids = self.three()
        cards = {e: s.my_trips(e)["trips"][0]["fare"] for e in (A, B, C)}
        total = cards[A]["total"]
        self.assertTrue(all(f["total"] == total for f in cards.values()))
        self.assertEqual(sum(f["your_share"] for f in cards.values()), total)
        self.assertLess(cards[A]["your_share"], cards[B]["your_share"])
        self.assertLess(cards[B]["your_share"], cards[C]["your_share"])
        for e, f in cards.items():
            self.assertEqual(f["alone"], s.fare(f["stop"], 1)["total"])
            self.assertEqual(f["you_save"], f["alone"] - f["your_share"])
            self.assertGreater(f["you_save"], 0, e)
        # A rides only the first leg and pays nothing beyond it
        legs = cards[A]["legs"]
        self.assertEqual([l["you"] for l in legs], [True, False, False])
        self.assertEqual([l["people"] for l in legs], [3, 2, 1])
        self.assertEqual(legs[1]["your_part"] + legs[2]["your_part"], 0)

    def test_legs_use_road_distances_when_the_maps_service_has_them(self):
        from app import places
        s = fresh(A, B)
        km, source = s.leg_km("kudasan", "sargasan")
        self.assertEqual(source, "estimate")
        self.assertGreater(km, 0)
        self.assertEqual(s.leg_km("iitgn", "kudasan"), s.route_km("kudasan"))
        self.assertEqual(s.warm_legs(lambda a, b: None),
                         len(places.ancestor_pairs()))
        self.assertEqual(s.warm_legs(lambda a, b: 3.3), 0)
        self.assertEqual(s.leg_km("kudasan", "sargasan"), (3.3, "maps"))
        self.assertEqual(count(s, "route_legs"), len(places.ancestor_pairs()))
        self.assertNotIn(("kudasan", "airport"), places.ancestor_pairs())
        s.warm_routes(lambda a, b: 8.0)
        post(s, A, destination="kudasan")
        post(s, B, destination="sargasan")
        fare = s.my_trips(B)["trips"][0]["fare"]
        self.assertEqual((fare["km"], fare["source"]), (11.3, "maps"))

    def test_the_regroup_at_the_freeze_respects_routes(self):
        from app import places
        Req = matching.Req
        rs = [Req(i, d, "from_campus", (SLOT,), score=sc, created=i)
              for i, (d, sc) in enumerate((("kudasan", 100), ("airport", 95),
                                           ("sargasan", 90), ("airport", 85),
                                           ("dholakuva_metro", 80)))]
        groups, alone = matching.regroup(rs)
        self.assertEqual(alone, [])
        for g in groups:
            self.assertTrue(matching.on_one_route(g), g)
        s = fresh(A, B, C, D)
        for e, sc in ((A, 100), (B, 95), (C, 90), (D, 85)):
            set_score(s, e, sc)
        ids = {e: post(s, e, destination=d) for e, d in
               ((A, "kudasan"), (B, "airport"), (C, "sargasan"), (D, "airport"))}
        at(s, SLOT, 15)
        s.regroup_due()
        cabs = {}
        for e, rid in ids.items():
            self.assertEqual(s._row(rid)["state"], "grouped", e)
            cabs.setdefault(s._row(rid)["cab_id"], []).append(
                s._row(rid)["destination"])
        self.assertEqual(sorted(sorted(v) for v in cabs.values()),
                         [["airport", "airport"], ["kudasan", "sargasan"]])
        for cab, stops in cabs.items():
            self.assertEqual(s.trip(cab).destination, places.farthest(stops))

    def test_the_feed_lists_rides_going_past_your_stop(self):
        s = fresh(A, B, D)
        b = post(s, B, destination="sargasan")
        whole = s.browse(D, "from_campus")
        self.assertEqual([(r["destination"], r["final"]) for r in whole],
                         [("sargasan", "sargasan")])
        mine = s.browse(D, "from_campus", to="kudasan")
        self.assertEqual([(r["destination"], r["final"]) for r in mine],
                         [("kudasan", "sargasan")])
        self.assertEqual([(x["place"], x["you"]) for x in mine[0]["stops"]],
                         [("kudasan", True), ("sargasan", False)])
        self.assertLess(mine[0]["fare"]["your_share"],
                        whole[0]["fare"]["your_share"])
        # going on past the ride's last stop extends it
        on = s.browse(D, "from_campus", to="gandhinagar_capital")
        self.assertEqual([r["final"] for r in on], ["gandhinagar_capital"])
        self.assertEqual(s.browse(D, "from_campus", to="airport"), [])
        self.assertEqual([o["departure"] for o in
                          s.open_slots(D, "kudasan", "from_campus")], [SLOT])
        self.assertEqual(s.open_slots(D, "airport", "from_campus"), [])
        with self.assertRaises(Error):
            s.browse(D, to="mumbai")
        d = s.join_time(D, "kudasan", "from_campus", SLOT)
        self.assertEqual(sorted(s.group_of(d)), sorted([b, d]))
        self.assertEqual(s.trip(s._row(d)["cab_id"]).destination, "sargasan")

    def test_nothing_names_who_is_going(self):
        s = fresh(B, C, D, E)
        post(s, B, destination="kudasan")
        post(s, C, destination="sargasan")
        e = post(s, E, destination="kudasan", slots=(LATER,))
        texts = [repr(s.browse(D)), repr(s.browse(D, to="kudasan")),
                 repr(s.open_slots(D, "dholakuva_metro", "from_campus")),
                 repr(s.my_trips(B)), repr(s.view(E, e))]
        for text in texts:
            for leak in ("@", "relay-", "bhav", "chit", "esha",
                         s._handle(C), s._handle(B)):
                self.assertNotIn(leak, text)

    def test_coming_back_each_rider_checks_in_at_their_own_stop(self):
        from app import places
        s = fresh(A, B)
        a = post(s, A, destination="kudasan", direction="to_campus")
        b = post(s, B, destination="sargasan", direction="to_campus")
        self.assertEqual(sorted(s.group_of(a)), sorted([a, b]))
        at(s, SLOT, 5)
        with self.assertRaises(Error):
            s.check_in(A, a, *places.coords("sargasan"))
        self.assertEqual(s.check_in(A, a, *places.coords("kudasan")), "checked in")
        self.assertEqual(s.check_in(B, b, *places.coords("sargasan")), "checked in")

    def test_over_http(self):
        s = fresh(A, B)
        post(s, A, destination="sargasan")
        app = live(self, s)
        sb = app.sign_in(B)
        code, text = app.call("GET", "/browse?direction=from_campus&to=kudasan",
                              session=sb)
        self.assertEqual(code, 200, text)
        self.assertEqual(json.loads(text)["rides"][0]["final"], "sargasan")
        self.assertEqual(app.call("GET", "/browse?to=nowhere", session=sb)[0], 400)
        self.assertEqual(app.call("GET", "/browse?to=kudasan")[0], 401)

    def test_the_page_shows_the_stops_and_each_leg(self):
        page = (pathlib.Path(__file__).resolve().parent.parent
                / "index.html").read_text(encoding="utf-8")
        for needle in ("function routeList", "here</span>", "function legRows",
                       "your stop</span>", "&to=", "data-feed-to"):
            self.assertIn(needle, page)


class T25_NeverWithSomeoneYouBlocked(unittest.TestCase):
    def cab(self, s, rid):
        return s._row(rid)["cab_id"]

    def test_never_in_one_cab_in_either_order_or_direction(self):
        for first, blocker in ((A, A), (B, A), (A, B), (B, B)):
            s = fresh(A, B, C, D)
            s.block(blocker, B if blocker == A else A)
            other = B if first == A else A
            x = post(s, first)
            y = post(s, other)
            self.assertFalse(self.cab(s, x) and self.cab(s, x) == self.cab(s, y),
                             (first, blocker))
            c = post(s, C)                     # C can still ride with either
            self.assertIsNotNone(self.cab(s, c))

    def test_a_freed_seat_is_not_refilled_with_a_blocked_student(self):
        s = fresh(A, B, C, D)
        s.block(A, D)
        a, b, c = post(s, A), post(s, B), post(s, C)
        set_score(s, C, 10)
        d = post(s, D, slots=(SLOT, LATER))
        self.assertNotEqual(self.cab(s, d), self.cab(s, a))
        s.cancel(C, c)                         # a seat in A's cab frees up
        self.assertNotEqual(self.cab(s, d), self.cab(s, a))

    def test_the_final_regroup_never_seats_them_together(self):
        more = [f"r{i}@iitgn.ac.in" for i in range(6)]
        s = fresh(*more)
        s.block(more[0], more[1])
        ids = [post(s, e) for e in more]
        for e, sc in zip(more, (100, 99, 50, 40, 30, 20)):
            set_score(s, e, sc)               # by score the two would pair up
        at(s, SLOT, 15)
        s.regroup_due()
        self.assertNotEqual(self.cab(s, ids[0]), self.cab(s, ids[1]))
        for g in s.groups():
            emails = {s._row(i)["email"] for i in g}
            self.assertFalse({more[0], more[1]} <= emails)

    def test_joining_a_ride_of_someone_you_blocked_never_seats_you_with_them(self):
        # Amended for issue #88 (was: their rides are not in your feed and
        # joining is refused). Hiding the ride from the blocker's own feed
        # was how blocking and unblocking showed where someone was going.
        # The blocked student still does not see the blocker's rides, and
        # the seating rule keeps the two apart.
        s = fresh(A, B, C)
        b = post(s, B, slots=(SLOT,))
        post(s, C, slots=(LATER,), destination="airport")
        s.block(A, B)
        self.assertEqual([r["departure"] for r in s.browse(B)], [LATER])
        a = s.join_time(A, "kudasan", "from_campus", SLOT)
        self.assertFalse(self.cab(s, a) and self.cab(s, a) == self.cab(s, b))

    def test_blocking_and_unblocking_never_changes_what_you_see(self):
        # issue #88: comparing the feed with and without a block must not
        # show which ride, place and time belong to the blocked student
        s = fresh(A, B, C, D)
        post(s, B, slots=(SLOT,), destination="airport")
        post(s, C, slots=(LATER,))
        post(s, D, slots=(SLOT,), destination="kudasan", direction="to_campus")

        def seen():
            feed = s.browse(A)
            times = {f"{p} {w}": s.open_slots(A, p, w)
                     for p in ("airport", "kudasan", "rakshashakti")
                     for w in ("from_campus", "to_campus")}
            answers = [s._why_not_open(A, "airport", "from_campus", d,
                                       0, 0, 1, "cab")
                       for d in (SLOT, LATER, LATER + HOUR)]
            return json.dumps([feed, times, answers], sort_keys=True,
                              default=str)

        before = seen()
        self.assertIn("airport", before)
        s.block(A, B)
        during = seen()
        s.unblock(A, B)
        self.assertEqual(before, during)
        self.assertEqual(before, seen())

    def test_the_blocked_student_does_not_see_the_blockers_rides_either(self):
        s = fresh(A, B, C)
        post(s, A, slots=(SLOT,))
        post(s, C, slots=(LATER,), destination="airport")
        s.block(A, B)
        self.assertEqual([r["departure"] for r in s.browse(B)], [LATER])
        with self.assertRaises(Error):
            s.join_time(B, "kudasan", "from_campus", SLOT)

    def test_blocking_someone_in_your_cab_moves_you_out_for_free(self):
        s = fresh(A, B, C)
        a, b, c = post(s, A), post(s, B), post(s, C)
        self.assertEqual(self.cab(s, a), self.cab(s, b))
        before = s.score(A)
        s.block(A, B)
        self.assertNotEqual(self.cab(s, a), self.cab(s, b))
        self.assertEqual(s.score(A), before)
        self.assertEqual(self.cab(s, b), self.cab(s, c))    # B keeps riding
        self.assertIsNone(s._row(b)["notice"])             # and is told nothing

    def test_once_fixed_the_group_does_not_change(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        at(s, SLOT, 10)
        s.block(A, B)
        self.assertEqual(self.cab(s, a), self.cab(s, b))

    def test_unblocking_lets_them_ride_together_again(self):
        s = fresh(A, B)
        s.block(A, B)
        s.unblock(A, B)
        a, b = post(s, A), post(s, B)
        self.assertEqual(self.cab(s, a), self.cab(s, b))

    def test_what_can_be_blocked_and_who_sees_the_list(self):
        s = fresh(A, B)
        for bad in (A, "x@gmail.com", "not an email", "", None, "a@iitgn.ac.in.evil"):
            with self.assertRaises(Error):
                s.block(A, bad)
        self.assertEqual(s.block(A, " NEW.Student@IITGN.ac.in "), "blocked")
        self.assertEqual(s.block(A, "new.student@iitgn.ac.in"), "already blocked")
        s.block(A, B)
        self.assertEqual(sorted(s.blocked(A)), sorted([B, "new.student@iitgn.ac.in"]))
        self.assertEqual(s.blocked(B), [])       # never who blocked you

    def test_over_http(self):
        s = fresh(A, B)
        app = live(self, s)
        self.assertEqual(app.call("GET", "/blocks")[0], 401)
        self.assertEqual(app.call("POST", "/blocks", {"email": B})[0], 401)
        sa = app.sign_in(A)
        code, text = app.call("POST", "/blocks", {"email": B}, sa)
        self.assertEqual((code, json.loads(text)["blocked"]), (200, [B]))
        self.assertEqual(app.call("POST", "/blocks", {"email": A}, sa)[0], 400)
        code, text = app.call("POST", "/blocks/remove", {"email": B}, sa)
        self.assertEqual(json.loads(text)["blocked"], [])
        sb = app.sign_in(B)
        self.assertEqual(json.loads(app.call("GET", "/blocks", session=sb)[1]),
                         {"blocked": []})



class T1_TwoSignInsAtOnceBothSucceed(unittest.TestCase):
    """CI on Postgres once failed with "duplicate key ... users_pkey" in
    sign-in: it checked for the user, then inserted, so two connections
    signing the same new student in at once could both insert."""

    def test_a_second_store_signing_the_same_student_in(self):
        s = fresh(A)
        other = Store(s.db.url, clock=lambda: s.box["t"])   # another instance
        for store in (s, other, s):
            self.assertEqual(store.sign_in("t", lambda t: claims(A, name="Asha R")), A)
        self.assertEqual(count(s, "users"), 1)
        self.assertEqual(s.profile(A)["name"], "Asha R")

    def test_concurrent_sign_ins_of_one_new_student(self):
        s = fresh()
        errors = []

        def go():
            try:
                s.sign_in("t", lambda t: claims(B))
            except Exception as e:          # noqa: BLE001 - recorded below
                errors.append(e)
        threads = [threading.Thread(target=go) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(count(s, "users"), 1)


class T19_EachVehicleHasItsOwnRates(unittest.TestCase):
    def test_cab_and_auto_rate_cards(self):
        from app import fares
        self.assertEqual(fares.total(10, "cab"), 60 + 165)          # 60 + 16.5 x 10
        self.assertEqual(fares.total(1, "auto"), 25)               # inside 1.2 km
        self.assertEqual(fares.total(1.2, "auto"), 25)
        self.assertEqual(fares.total(5.2, "auto"), 25 + 80)         # 4 km more at 20
        self.assertEqual(fares.total(10), fares.total(10, "cab"))   # cab is the default

    def test_an_auto_trip_is_priced_as_an_auto_everywhere(self):
        from app import fares
        s = fresh(A, B, C)
        s.post_request(A, "gift_city", "from_campus", [SLOT], 0, 0, 1, "auto")
        b = s.post_request(B, "gift_city", "from_campus", [SLOT], 0, 0, 1, "auto")
        km = s.route_km("gift_city")[0]
        trip = s.my_trips(B)["trips"][0]["fare"]
        self.assertEqual((trip["vehicle"], trip["total"]),
                         ("auto", fares.total(km, "auto")))
        ride = s.browse(C)[0]
        self.assertEqual(ride["vehicle"], "auto")
        self.assertEqual(ride["fare"]["total"], fares.total(km, "auto"))
        c = s.post_request(C, "airport", "from_campus", [LATER], 0, 0, 1, "auto")
        wait = s.my_trips(C)["requests"][0]["fare"]
        self.assertEqual(wait["full_cab_share"],
                         fares.split(wait["total"], matching.VEHICLES["auto"]["seats"])[-1])
        self.assertTrue(b and c)

    def test_rates_can_be_overridden(self):
        import importlib
        from app import fares
        with mock.patch.dict("os.environ", {"AUTO_FARE_PER_KM": "18",
                                            "FARE_PER_KM": "14"}):
            importlib.reload(fares)
            self.assertEqual(fares.RATES["auto"]["per_km"], 18)
            self.assertEqual(fares.PER_KM, 14)
        importlib.reload(fares)
        self.assertEqual(fares.RATES["auto"]["per_km"], 20)



class T24_SeveralTimesAreOneRideInTheFeed(unittest.TestCase):
    """Someone waiting with three times showed as three rides: the feed looked
    fuller than it was, and two people joining two of the times could not
    both ride with them."""

    def test_one_waiting_student_with_three_times_is_one_ride(self):
        s = fresh(A, B, C)
        post(s, A, slots=(SLOT, LATER, LATER + HOUR))
        rides = s.browse(B)
        self.assertEqual(len(rides), 1)
        self.assertEqual(rides[0]["times"], [SLOT, LATER, LATER + HOUR])
        self.assertEqual(rides[0]["departure"], SLOT)
        self.assertEqual(rides[0]["going"], 1)

    def test_joining_one_time_groups_you_and_the_ride_becomes_one_cab(self):
        s = fresh(A, B, C)
        a = post(s, A, slots=(SLOT, LATER, LATER + HOUR))
        b = s.join_time(B, "kudasan", "from_campus", LATER)
        self.assertEqual(sorted(s.group_of(a)), sorted([a, b]))
        rides = s.browse(C)
        self.assertEqual([(r["departure"], r["times"], r["going"]) for r in rides],
                         [(LATER, [LATER], 2)])

    def test_two_students_waiting_are_two_rides_and_a_cab_keeps_one_time(self):
        s = fresh(A, B, C, D, E)
        post(s, A, slots=(SLOT, LATER))
        post(s, B, slots=(SLOT + 3 * HOUR, LATER + 3 * HOUR),
             destination="airport")
        post(s, C, slots=(LATER + 6 * HOUR,), destination="gift_city")
        post(s, D, slots=(LATER + 6 * HOUR,), destination="gift_city")
        rides = s.browse(E)
        self.assertEqual(sorted(len(r["times"]) for r in rides), [1, 2, 2])
        import re
        self.assertIsNone(re.search(r"\basha\b|@iitgn", repr(rides)))



# --- hard cases: invariants that must hold after anything happens -----------
def assert_invariants(test, s, feeds_of=None):
    """Every rule that must hold for every cab, request and feed, whatever
    sequence of posts, joins, cancels, blocks and settlements led here."""
    from app import places
    now = s.clock()
    for c in s.db.query("SELECT * FROM cabs WHERE settled=0"):
        members = s._members(c["id"])
        if not members:
            continue
        where = f"cab {c['id']}"
        test.assertGreaterEqual(len(members), 2, where + ": a group of one")
        if s._fixed(c["departure"]):
            # a fixed or departed group never changes (T8), so a block made
            # after that (say, right after the ride) leaves it as it was;
            # every other rule still holds
            import copy
            members = [copy.copy(m) for m in members]
            for m in members:
                m.avoid = frozenset()
        # checked here directly, not through matching.fits, so a bug in
        # fits cannot hide itself
        kinds = {m.vehicle for m in members}
        test.assertEqual(len(kinds), 1, where + ": mixed vehicles")
        cap = matching.VEHICLES[kinds.pop()]
        test.assertLessEqual(sum(m.party for m in members), cap["seats"], where + ": seats")
        test.assertLessEqual(sum(m.suitcases for m in members), cap["suitcases"], where)
        test.assertLessEqual(sum(m.handbags for m in members), cap["handbags"], where)
        stops = [m.destination for m in members]
        far = max(stops, key=lambda p: len(places.path_from_campus(p)))
        for p in stops:
            test.assertIn(p, places.path_from_campus(far), where + ": off the route")
        for m in members:
            test.assertFalse(m.avoid & {o.email for o in members if o is not m},
                             where + ": a blocked pair")
        test.assertTrue(matching.fits(members), where + ": does not fit: " + repr(
            [(m.email[:3], m.destination, m.vehicle, m.party, m.suitcases,
              m.handbags, sorted(a[:3] for a in m.avoid)) for m in members]))
        test.assertEqual(len({m.email for m in members}), len(members),
                         where + ": a student twice")
        test.assertEqual(c["destination"],
                         places.farthest([m.destination for m in members]),
                         where + ": not the farthest stop")
        for m in members:
            test.assertEqual(m.direction, c["direction"], where)
            test.assertIn(c["departure"], s._offered(m.id),
                          where + ": a time this rider never offered")
        shares = sum(s.trip_fare(members, m, c["direction"])["your_share"]
                     for m in members)
        test.assertEqual(shares, s.trip_fare(members, members[0],
                                             c["direction"])["total"],
                         where + ": shares do not add up")
    # never two live trips at one time (T5)
    for u in s.db.query("SELECT email FROM users"):
        if feeds_of is not None and u["email"] not in feeds_of:
            continue
        held = []
        for r in s.db.query("SELECT * FROM requests WHERE email=? AND "
                            "state IN ('waiting','grouped')", (u["email"],)):
            held += ([s._cab(r["cab_id"])["departure"]]
                     if r["state"] == "grouped" else s._offered(r["id"]))
        test.assertEqual(len(held), len(set(held)), u["email"] + " twice")
        # the feed: never your own, never a block, never full or fixed
        avoid = s._avoid(u["email"])
        for ride in s.browse(u["email"]):
            test.assertGreaterEqual(ride["seats_free"], 1)
            for d in ride["times"]:
                test.assertGreater(d - now, 0)    # until it leaves (T34)
            text = repr(ride)
            test.assertNotIn("@", text)


class Hard_TheScenarioFromTheTeam(unittest.TestCase):
    """Campus -> Kudasan at three times; riders to the metro (on the way),
    Sargasan (beyond), the airport (another branch), Kudasan, and a party of
    two all try to join; then the freeze."""

    def test_it_step_by_step(self):
        people = [f"u{i}@iitgn.ac.in" for i in range(8)]
        me, metro, sarg, air, kud, pair, late, other = people
        s = fresh(*people)
        t1, t2, t3 = SLOT, SLOT + HOUR, SLOT + 2 * HOUR
        mine = s.post_request(me, "kudasan", "from_campus", [t1, t2, t3], 0, 0)
        feed = s.browse(metro)
        self.assertEqual([(r["destination"], r["times"]) for r in feed],
                         [("kudasan", [t1, t2, t3])])         # one card
        # metro joins the first time: my other two times vanish
        s.join_time(metro, "dholakuva_metro", "from_campus", t1)
        self.assertEqual(s.request(mine).slots, (t1,))
        self.assertEqual([r["times"] for r in s.browse(sarg)], [[t1]])
        with self.assertRaises(Error) as e:
            s.join_time(sarg, "sargasan", "from_campus", t2)
        self.assertIn("Nobody is going at that time", str(e.exception))
        # Sargasan is past Kudasan on the same road: the cab goes on there
        s.join_time(sarg, "sargasan", "from_campus", t1)
        cab = s.trip(s._row(mine)["cab_id"])
        self.assertEqual(cab.destination, "sargasan")
        # the airport splits off at Rakshashakti: never in this cab
        with self.assertRaises(Error) as e:
            s.join_time(air, "airport", "from_campus", t1)
        self.assertIn("goes your way", str(e.exception))
        s.join_time(kud, "kudasan", "from_campus", t1)
        with self.assertRaises(Error) as e:                 # 4 + 2 > 4
            s.join_time(pair, "kudasan", "from_campus", t1, 0, 0, 2)
        self.assertIn("Not enough room", str(e.exception))
        cab = s.trip(cab.id)
        self.assertEqual(sorted(m.email for m in cab.members),
                         sorted([me, metro, sarg, kud]))
        # the fare: earlier stops pay less, and it all adds up
        share = {m.email: s.trip_fare(cab.members, m, "from_campus")["your_share"]
                 for m in cab.members}
        self.assertLess(share[metro], share[me])
        self.assertLess(share[me], share[sarg])
        self.assertEqual(share[me], share[kud])
        self.assertEqual(sum(share.values()),
                         s.trip_fare(cab.members, cab.members[0], "from_campus")["total"])
        # the freeze: a full cab takes nobody else, and the group stays
        # (T34: a late rider is refused for room, no longer for the time)
        at(s, t1, 14)
        s.regroup_due()
        with self.assertRaises(Error) as e:
            s.join_time(late, "kudasan", "from_campus", t1)
        self.assertIn("Not enough room", str(e.exception))
        self.assertEqual(len(s.trip(cab.id).members), 4)
        assert_invariants(self, s)

    def test_five_riders_racing_for_three_times(self):
        """One rider offers three times; five others each go for a different
        time and place at once. Everyone ends up somewhere legal."""
        people = [f"r{i}@iitgn.ac.in" for i in range(6)]
        s = fresh(*people)
        times = [SLOT, SLOT + HOUR, SLOT + 2 * HOUR]
        host = s.post_request(people[0], "kudasan", "from_campus", times, 0, 0)
        plan = [("dholakuva_metro", times[0]), ("kudasan", times[1]),
                ("sargasan", times[2]), ("airport", times[0]),
                ("rakshashakti", times[1])]
        results = []

        def go(email, stop, when):
            try:
                results.append(("in", s.join_time(email, stop, "from_campus", when)))
            except Error as e:
                results.append(("no", str(e)))
        threads = [threading.Thread(target=go, args=(e, p, w))
                   for e, (p, w) in zip(people[1:], plan)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(len(results), 5)
        host_cab = s._row(host)["cab_id"]
        self.assertIsNotNone(host_cab)                   # someone got the host
        seated = [s._row(rid)["cab_id"] for kind, rid in results if kind == "in"]
        # whoever got in rode with the host; the host is in one cab only
        self.assertTrue(all(c == host_cab for c in seated))
        self.assertEqual(len(s.request(host).slots), 1)
        assert_invariants(self, s)


class Hard_BackToWaitingNeverHoldsATimeTwice(unittest.TestCase):
    """Found by the random test (seed 8): grouped at 19:00, a student's 18:00
    was released and they posted another trip at 18:00. When their 19:00
    co-rider cancelled, the request went back to waiting offering 18:00 and
    19:00 again - holding 18:00 twice (T5)."""

    def test_a_dissolved_cab_gives_back_only_free_times(self):
        s2 = fresh(A, B, C)
        a = post(s2, A, slots=(SLOT, LATER))
        b = post(s2, B, slots=(LATER,))           # A is seated at LATER
        self.assertEqual(s2._cab(s2._row(a)["cab_id"])["departure"], LATER)
        other = post(s2, A, slots=(SLOT,), destination="airport")  # SLOT is free again
        post(s2, C, slots=(SLOT,), destination="airport")
        s2.cancel(B, b)                           # A's LATER cab dissolves
        self.assertEqual(s2._offered(a), [LATER])  # SLOT is not offered again
        self.assertEqual(s2.view(A, other)["state"], "grouped")
        assert_invariants(self, s2)


class Hard_ManyJoinAtOnce(unittest.TestCase):
    def test_twelve_students_racing_for_two_seats(self):
        people = [f"q{i}@iitgn.ac.in" for i in range(14)]
        s = fresh(*people)
        a = post(s, people[0])
        post(s, people[1])                                # 2 of 4 seats taken
        got, refused = [], []

        def go(e):
            try:
                got.append(s.join_time(e, "kudasan", "from_campus", SLOT))
            except Error:
                refused.append(e)
        threads = [threading.Thread(target=go, args=(e,)) for e in people[2:]]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(len(got), 2)
        self.assertEqual(len(refused), 10)
        self.assertEqual(len(s.group_of(a)), matching.MAX_SEATS)
        assert_invariants(self, s)


class Hard_RandomUseKeepsEveryRule(unittest.TestCase):
    """Hundreds of random posts, joins from the feed, cancels, blocks, clock
    jumps, check-ins and reports, with every rule checked after each step.
    Anything the feed lists must be joinable by a student with no luggage."""

    STOPS = ["gift_city", "dholakuva_metro", "rakshashakti", "kudasan",
             "sargasan", "gandhinagar_capital", "airport", "sabarmati",
             "ahmedabad_jn", "maninagar"]

    def run_seed(self, seed, steps=220):
        import os
        import random
        if seed > 2 and (os.environ.get("DATABASE_URL") or "").startswith("postgres"):
            self.skipTest("two seeds cover the Postgres layer; all eight run on SQLite")
        rnd = random.Random(seed)
        people = [f"z{i}@iitgn.ac.in" for i in range(16)]
        s = fresh(*people)
        grid = [SLOT + k * HOUR for k in range(6)]
        for step in range(steps):
            who = rnd.choice(people)
            op = rnd.random()
            try:
                if op < 0.30:                                    # post
                    pool = [g for g in grid if g - s.clock() > 20 * MIN] or grid
                    slots = sorted(rnd.sample(pool, min(len(pool), rnd.randint(1, 3))))
                    s.post_request(who, rnd.choice(self.STOPS),
                                   rnd.choice(["from_campus", "to_campus"]),
                                   slots, rnd.randint(0, 1), rnd.randint(0, 1),
                                   rnd.choice([1, 1, 1, 2]),
                                   rnd.choice(["cab"] * 4 + ["auto"]))
                elif op < 0.60:                                  # join from feed
                    feed = s.browse(who)
                    if feed:
                        ride = rnd.choice(feed)
                        s.join_time(who, ride["destination"], ride["direction"],
                                    rnd.choice(ride["times"]), 0, 0, 1,
                                    ride["vehicle"])
                elif op < 0.70:                                  # cancel
                    live = [r for r in s.requests_of(who) if r.is_live]
                    if live:
                        s.cancel(who, rnd.choice(live).id)
                elif op < 0.76:                                  # block
                    s.block(who, rnd.choice([p for p in people if p != who]))
                elif op < 0.88:                                  # time passes
                    s.box["t"] += rnd.choice([10, 30, 50]) * MIN
                    s.regroup_due()
                    s.settle_due()
                else:                                            # after a ride
                    for r in s.requests_of(who):
                        if r.is_grouped and s._after_departure(r.trip_id):
                            if rnd.random() < 0.5:
                                s.confirm_ride(who, r.id)
                            others = [m for m in s._members(r.trip_id)
                                      if m.email != who]
                            if others and rnd.random() < 0.4:
                                s.report_no_show(who, r.id,
                                                 s._handle(rnd.choice(others).email))
            except Error:
                pass                                   # refusals are fine
            # every cab each step; every student's feed every 20 steps
            assert_invariants(self, s, None if step % 20 == 0 else {who})
            # the feed never lies: a fresh student can join what it lists
            if step % 25 == 0:
                fresh_one = f"new{seed}_{step}@iitgn.ac.in"
                s.sign_in("t", lambda t, e=fresh_one: claims(e))
                feed = s.browse(fresh_one)
                if feed:
                    ride = rnd.choice(feed)
                    s.join_time(fresh_one, ride["destination"], ride["direction"],
                                ride["times"][0], 0, 0, 1, ride["vehicle"])
                    assert_invariants(self, s)

    def test_seed_1(self):
        self.run_seed(1)

    def test_seed_2(self):
        self.run_seed(2)

    def test_seed_3(self):
        self.run_seed(3)

    def test_seed_4(self):
        self.run_seed(4)

    def test_seed_8(self):
        self.run_seed(8)

    def test_seed_7(self):
        self.run_seed(7)

    def test_seed_6(self):
        self.run_seed(6)

    def test_seed_5(self):
        self.run_seed(5)



class T17_EnoughReportsAndAFairCap(unittest.TestCase):
    """T17 amended: in a cab of three or more, one report is not enough; a
    reporter's fourth report in 30 days does not count; the page reminds a
    rider who has not confirmed."""

    def ride(self, s, riders, slot):
        ids = [post(s, e, slots=(slot,)) for e in riders]
        s.box["t"] = slot + MIN
        return ids

    def settle(self, s, slot):
        s.box["t"] = slot + 3 * HOUR
        s.settle_due()

    def test_in_a_cab_of_three_one_report_is_not_enough_and_two_are(self):
        s = fresh(A, B, C)
        a, b, c = self.ride(s, (A, B, C), SLOT)
        s.report_no_show(A, a, s._handle(C))
        self.settle(s, SLOT)
        self.assertEqual(s.score(C), credibility.START)
        s2 = fresh(A, B, C)
        a, b, c = self.ride(s2, (A, B, C), SLOT)
        s2.report_no_show(A, a, s2._handle(C))
        s2.report_no_show(B, b, s2._handle(C))
        self.settle(s2, SLOT)
        self.assertEqual(s2.score(C), credibility.START + credibility.NO_SHOW_PENALTY)

    def test_a_reporters_fourth_report_in_thirty_days_does_not_count(self):
        s = fresh(A, B, C, D, E)
        victims = [B, C, D, E]
        for day, v in enumerate(victims):
            slot = SLOT + day * 24 * HOUR
            s.box["t"] = slot - 6 * HOUR
            a, x = self.ride(s, (A, v), slot)
            s.report_no_show(A, a, s._handle(v))
            self.settle(s, slot)
        # the first three lost 20 (a point may have faded back since); the
        # fourth report did not count
        for v in victims[:3]:
            self.assertLessEqual(s.score(v), credibility.START + credibility.NO_SHOW_PENALTY + 2)
        self.assertEqual(s.score(victims[3]), credibility.START)

    def test_the_page_reminds_an_unconfirmed_rider(self):
        page = PAGE.read_text(encoding="utf-8")
        self.assertIn("Did you take your ride to", page)
        s = fresh(A, B)
        a, b = self.ride(s, (A, B), SLOT)
        ride = s.my_trips(A)["past"][0]
        self.assertTrue(ride["departed"] and not ride["rode"] and not ride["settled"])



class Usability_MessagesSayWhatToDo(unittest.TestCase):
    def test_joining_a_time_you_already_hold_says_so(self):
        s = fresh(A, B)
        post(s, A)
        post(s, B, slots=(SLOT,), destination="airport")
        with self.assertRaises(Error) as e:
            s.join_time(B, "kudasan", "from_campus", SLOT)
        self.assertIn("already have a trip at that time", str(e.exception).lower())
        with self.assertRaises(Error) as e:              # your own ride
            s.join_time(A, "kudasan", "from_campus", SLOT)
        self.assertIn("already have a trip at that time", str(e.exception).lower())

    def test_one_suitcase_is_singular(self):
        s = fresh(A)
        with self.assertRaises(Error) as e:
            s.post_request(A, "kudasan", "from_campus", [SLOT], 0, 2, 1, "auto")
        self.assertIn("at most 1 suitcase", str(e.exception))
        self.assertNotIn("1 suitcases", str(e.exception))

    def test_the_page_never_offers_a_time_that_has_passed(self):
        # T34 (Nov 2026): the picker used to start 20 minutes ahead
        page = PAGE.read_text(encoding="utf-8")
        self.assertIn("const SOONEST = 60 * 1000;", page)
        self.assertIn('min="${esc(min)}"', page)
        self.assertNotIn("at least 20 minutes away", page)



class T26_ARideShowsTheStopsItPasses(unittest.TestCase):
    """An airport ride showed only "SVP International Airport", though it
    drives past Dholakuva metro and Rakshashakti: someone going there never
    knew they could join."""

    def test_the_airport_ride_lists_the_stops_on_its_road(self):
        s = fresh(A, B)
        post(s, A, destination="airport")
        ride = s.browse(B)[0]
        self.assertEqual(ride["final"], "airport")
        self.assertEqual(ride["passes"], ["dholakuva_metro", "rakshashakti"])

    def test_coming_back_the_order_is_reversed_and_picked_stops_are_not_repeated(self):
        s = fresh(A, B, C)
        post(s, A, destination="sargasan", direction="to_campus")
        s.join_time(B, "kudasan", "to_campus", SLOT)
        ride = s.browse(C, "to_campus")[0]
        self.assertEqual(ride["passes"], ["rakshashakti", "dholakuva_metro"])
        self.assertNotIn("kudasan", ride["passes"])

    def test_choosing_a_passed_stop_prices_the_ride_for_it(self):
        s = fresh(A, B)
        post(s, A, destination="airport")
        whole = s.browse(B)[0]["fare"]["your_share"]
        part = s.browse(B, "from_campus", to="rakshashakti")[0]
        self.assertEqual(part["final"], "airport")
        self.assertLess(part["fare"]["your_share"], whole)

    def test_the_page_offers_where_you_get_off(self):
        page = PAGE.read_text(encoding="utf-8")
        self.assertIn("Where do you get off?", page)
        self.assertIn("Passes ", page)



class T29_AStudentIsToldWhatHappens(unittest.TestCase):
    def kinds(self, s, email):
        return [x["kind"] for x in s.notifications(email)["notifications"]]

    def test_joining_tells_the_joiner_and_the_riders_already_there(self):
        s = fresh(A, B, C)
        post(s, A)
        post(s, B)                       # a new group: both are told they're in
        self.assertIn("grouped", self.kinds(s, A))
        self.assertIn("grouped", self.kinds(s, B))
        for e in (A, B):                 # ...and nobody "joined" them
            self.assertNotIn("joined", self.kinds(s, e))
        post(s, C)                       # joining it: the two already there hear
        self.assertIn("grouped", self.kinds(s, C))
        self.assertIn("joined", self.kinds(s, A))
        self.assertIn("joined", self.kinds(s, B))

    def test_a_message_tells_the_others_by_handle_never_the_sender(self):
        s = fresh(A, B, C)
        a, b, c = post(s, A), post(s, B), post(s, C)
        s.send_message(A, a, "at the mess gate")
        for e in (B, C):
            msg = [x for x in s.notifications(e)["notifications"] if x["kind"] == "message"]
            self.assertEqual(len(msg), 1)
            self.assertIn("at the mess gate", msg[0]["body"])
            self.assertIn(s._handle(A).split("@")[0], msg[0]["body"])
        self.assertNotIn("message", self.kinds(s, A))

    def test_many_messages_in_one_ride_are_one_notification(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        for i in range(3):
            s.send_message(A, a, f"note {i}")
        msgs = [x for x in s.notifications(B)["notifications"] if x["kind"] == "message"]
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["times"], 3)
        self.assertIn("3 new messages", msgs[0]["title"])
        self.assertIn("note 2", msgs[0]["body"])
        s.read_notifications(B, everything=True)
        s.send_message(A, a, "after reading")          # a fresh one after reading
        msgs = [x for x in s.notifications(B)["notifications"] if x["kind"] == "message"]
        self.assertEqual([m["times"] for m in msgs if not m["read"]], [1])

    def test_a_check_in_and_a_cancel_tell_the_others(self):
        from app import checkin
        s = fresh(A, B, C)
        a, b, c = post(s, A), post(s, B), post(s, C)
        s.cancel(C, c)
        self.assertIn("left", self.kinds(s, A))
        at(s, SLOT, 5)
        s.check_in(A, a, *checkin.campus_point())
        self.assertIn("checked_in", self.kinds(s, B))
        self.assertNotIn("checked_in", self.kinds(s, A))

    def test_each_reminder_once_inside_its_window(self):
        s = fresh(A, B)
        post(s, A)
        post(s, B)
        at(s, SLOT, 50)
        s.notifications(A)
        s.notifications(A)
        self.assertEqual(self.kinds(s, A).count("soon"), 1)
        at(s, SLOT, 12)
        self.assertIn("reveal", self.kinds(s, A))
        at(s, SLOT, 5)
        self.assertIn("checkin_open", self.kinds(s, A))
        at(s, SLOT, -40)
        self.assertEqual(self.kinds(s, A).count("confirm"), 1)
        at(s, SLOT, -100)
        self.assertEqual(self.kinds(s, A).count("confirm"), 2)

    def test_a_quiet_spell_sends_no_stale_reminders(self):
        s = fresh(A, B)
        post(s, A)
        post(s, B)
        at(s, SLOT, -40)            # nobody looked until after departure
        kinds = self.kinds(s, A)
        for stale in ("soon", "reveal", "checkin_open"):
            self.assertNotIn(stale, kinds)
        self.assertIn("confirm", kinds)

    def test_settling_reports_the_score_change(self):
        s = fresh(A, B)
        set_score(s, A, 80)                   # below the 100 cap (T21 amended)
        a, b = post(s, A), post(s, B)
        s.box["t"] = SLOT + MIN
        s.confirm_ride(A, a)
        s.box["t"] = SLOT + 3 * HOUR
        done = [x for x in s.notifications(A)["notifications"] if x["kind"] == "settled"]
        self.assertEqual(len(done), 1)
        self.assertIn(f"+{credibility.RODE_REWARD}", done[0]["body"])

    def test_a_request_nobody_joined(self):
        s = fresh(A)
        post(s, A)
        at(s, SLOT, -10)
        self.assertIn("no_match", self.kinds(s, A))

    def test_switched_off_kinds_are_not_sent_and_read_lowers_unread(self):
        s = fresh(A, B)
        s.set_notify_prefs(A, {"messages": False})
        self.assertFalse(s.notify_prefs(A)["messages"])
        a, b = post(s, A), post(s, B)
        s.send_message(B, b, "hi")
        self.assertNotIn("message", self.kinds(s, A))
        out = s.notifications(A)
        self.assertGreater(out["unread"], 0)
        self.assertEqual(s.read_notifications(A, everything=True), 0)
        with self.assertRaises(Error):
            s.set_notify_prefs(A, {"spam": True})

    def test_nothing_names_anyone(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        s.send_message(B, b, "hello")
        at(s, SLOT, 12)
        text = repr(s.notifications(A))
        import re
        self.assertIsNone(re.search(r"\bbhav\b|@iitgn", text))

    def test_pages_and_the_endpoints_need_a_session(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        for i in range(5):                  # read each, so each is its own
            s.send_message(B, b, f"m{i}")
            s.read_notifications(A, everything=True)
        first = s.notifications(A, limit=2)
        self.assertEqual(len(first["notifications"]), 2)
        self.assertIsNotNone(first["older"])
        rest = s.notifications(A, limit=50, before=first["older"])
        self.assertTrue(all(x["id"] < first["older"] for x in rest["notifications"]))
        app = live(self, s)
        self.assertEqual(app.call("GET", "/notifications")[0], 401)
        sa = app.sign_in(A)
        code, text = app.call("GET", "/notifications?limit=3", session=sa)
        self.assertEqual((code, len(json.loads(text)["notifications"])), (200, 3))
        code, text = app.call("POST", "/notifications/read", {"all": True}, sa)
        self.assertEqual(json.loads(text)["unread"], 0)
        code, text = app.call("POST", "/notifications/settings", {"reminders": False}, sa)
        self.assertFalse(json.loads(text)["settings"]["reminders"])



class T30_RealPricesFromRiders(unittest.TestCase):
    def rate(self, s, place="kudasan", vehicle="cab"):
        from app import fares
        return fares.total(s.route_km(place)[0], vehicle)

    def test_a_quote_sets_the_ride_fare_and_shares_add_up(self):
        s = fresh(A, B, C)
        base = self.rate(s)
        quote = base + 40
        s.post_request(A, "kudasan", "from_campus", [SLOT], 0, 0, quote=quote)
        b = post(s, B)
        c = post(s, C)
        cards = [s.my_trips(e)["trips"][0]["fare"] for e in (A, B, C)]
        self.assertTrue(all(f["total"] == quote for f in cards))
        self.assertEqual(sum(f["your_share"] for f in cards), quote)
        # one stop: A's quote is to the ride's last stop, so it prices the cab
        self.assertEqual(cards[0]["price_source"], "quote_final")
        self.assertEqual(cards[0]["your_quote"], quote)
        self.assertTrue(b and c)

    def test_the_last_stops_quote_prices_the_whole_ride(self):
        """2 riders to the metro, 1 to Rakshashakti, 1 to the airport, all
        quoting: the airport quote is the cab's price (it drives there
        anyway); short trips' quotes, dearer per km, do not skew it."""
        from app import fares
        s = fresh(A, B, C, D)
        air = fares.raw(s.route_km("airport")[0])
        for e, stop, k in ((A, "dholakuva_metro", 1.6), (B, "dholakuva_metro", 1.6),
                           (C, "rakshashakti", 1.4)):
            s.post_request(e, stop, "from_campus", [SLOT], 0, 0,
                           quote=round(fares.raw(s.route_km(stop)[0]) * k))
        s.post_request(D, "airport", "from_campus", [SLOT], 0, 0, quote=round(air * 1.1))
        cards = {e: s.my_trips(e)["trips"][0]["fare"] for e in (A, B, C, D)}
        self.assertEqual(len({f["total"] for f in cards.values()}), 1)        # one cab
        self.assertEqual(cards[D]["total"], round(air * 1.1))
        self.assertEqual(cards[A]["price_source"], "quote_final")
        self.assertEqual(sum(f["your_share"] for f in cards.values()), cards[D]["total"])
        self.assertLess(cards[A]["your_share"], cards[C]["your_share"])
        self.assertLess(cards[C]["your_share"], cards[D]["your_share"])

    def test_without_the_last_stop_the_median_of_the_others(self):
        from app import fares
        s = fresh(A, B, C)
        for e, k in ((A, 1.2), (B, 1.4)):
            s.post_request(e, "dholakuva_metro", "from_campus", [SLOT], 0, 0,
                           quote=round(fares.raw(s.route_km("dholakuva_metro")[0]) * k))
        post(s, C, destination="airport")                    # no quote
        fare = s.my_trips(C)["trips"][0]["fare"]
        self.assertEqual(fare["price_source"], "quote")
        self.assertAlmostEqual(fare["factor"], 1.3, delta=0.02)

    def test_a_waiting_request_shows_its_own_quote(self):
        s = fresh(A)
        rid = post(s, A, destination="airport")
        from app import fares
        quote = fares.total(s.route_km("airport")[0]) + 50
        s.set_quote(A, rid, quote)
        fare = s.my_trips(A)["requests"][0]["fare"]
        self.assertEqual(fare["total"], quote)

    def test_without_a_quote_the_rate_card(self):
        s = fresh(A, B)
        post(s, A)
        post(s, B)
        fare = s.my_trips(A)["trips"][0]["fare"]
        self.assertEqual((fare["total"], fare["price_source"]), (self.rate(s), "rate"))

    def test_three_recent_quotes_teach_everyone_two_do_not(self):
        s = fresh(A, B, C, D, E)
        base_air = self.rate(s, "airport")
        for i, e in enumerate((A, B)):
            s.post_request(e, "airport", "from_campus", [SLOT + i * HOUR], 0, 0,
                           quote=int(base_air * 1.2))
        self.assertEqual(s.fare("kudasan", 1)["price_source"], "rate")
        s.post_request(C, "airport", "from_campus", [SLOT + 5 * HOUR], 0, 0,
                       quote=int(base_air * 1.2))
        learnt = s.fare("kudasan", 1)
        self.assertEqual(learnt["price_source"], "riders")
        self.assertAlmostEqual(learnt["total"], self.rate(s) * 1.2, delta=2)
        # the feed follows too: a ride with no quote of its own is adjusted
        post(s, E, slots=(LATER + 9 * HOUR,))            # Kudasan, no quote
        ride = [r for r in s.browse(D) if r["destination"] == "kudasan"][0]
        self.assertEqual(ride["fare"]["price_source"], "riders")
        # an old quote stops counting
        s.box["t"] += 31 * 24 * HOUR
        self.assertEqual(s.fare("kudasan", 1)["price_source"], "rate")

    def test_one_account_or_cancelled_trips_never_move_other_estimates(self):
        # issue #94: three high quotes from one student, cancelled at once,
        # used to scale every estimate shown to everyone by up to 2.5x
        s = fresh(A, B, C, D)
        rate_air, rate_kud = self.rate(s, "airport"), self.rate(s)
        ids = [s.post_request(A, "airport", "from_campus",
                              [SLOT + i * 2 * HOUR], 0, 0,
                              quote=int(rate_air * 3.9)) for i in range(3)]
        self.assertEqual(s.fare("airport", 1)["price_source"], "rate")
        for rid in ids:
            s.cancel(A, rid)
        for place, rate in (("airport", rate_air), ("kudasan", rate_kud)):
            fare = s.fare(place, 1)
            self.assertEqual((fare["total"], fare["price_source"]),
                             (rate, "rate"), place)
        # two other students' quotes and A's still make only three voices
        for i, e in enumerate((B, C)):
            s.post_request(e, "airport", "from_campus",
                           [LATER + 9 * HOUR + i * 2 * HOUR], 0, 0,
                           quote=int(rate_air * 1.2))
        self.assertEqual(s.fare("kudasan", 1)["price_source"], "rate")
        s.post_request(A, "airport", "from_campus", [LATER + 20 * HOUR], 0, 0,
                       quote=int(rate_air * 1.2))
        self.assertEqual(s.fare("kudasan", 1)["price_source"], "riders")

    def test_one_odd_quote_barely_moves_the_median(self):
        s = fresh(A, B, C, D)
        base = self.rate(s, "airport")
        for i, (e, k) in enumerate(((A, 1.1), (B, 1.1), (C, 1.1), (D, 3.9))):
            s.post_request(e, "airport", "from_campus", [SLOT + i * HOUR], 0, 0,
                           quote=int(base * k))
        self.assertAlmostEqual(s.fare("airport", 1)["total"], base * 1.1, delta=3)

    def test_what_a_quote_may_be(self):
        s = fresh(A, B)
        post(s, A, slots=(SLOT,))                         # blank is fine
        base = self.rate(s)
        for bad in ("cheap", 12.5, 5, base * 10, base // 10):
            with self.assertRaises(Error):
                s.post_request(B, "kudasan", "from_campus", [LATER], 0, 0, quote=bad)
        rid = s.post_request(B, "kudasan", "from_campus", [LATER], 0, 0, quote=str(base))
        self.assertEqual(s._row(rid)["quote"], base)

    def test_a_quote_can_be_added_later_over_http(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        app = live(self, s)
        sa = app.sign_in(A)
        quote = self.rate(s) + 30
        code, _ = app.call("POST", f"/requests/{a}/quote", {"quote": quote}, sa)
        self.assertEqual(code, 200)
        self.assertEqual(s.my_trips(B)["trips"][0]["fare"]["total"], quote)
        code, _ = app.call("POST", f"/requests/{a}/quote", {"quote": 1}, sa)
        self.assertEqual(code, 400)
        sb = app.sign_in(B)
        self.assertEqual(app.call("POST", f"/requests/{a}/quote", {"quote": quote}, sb)[0], 403)



class T31_ChangesReachThePageAsTheyHappen(unittest.TestCase):
    def test_live_updates_are_off_unless_switched_on(self):
        s = fresh(A)
        app = live(self, s)
        sa = app.sign_in(A)
        with mock.patch.dict("os.environ", {}, clear=False):
            __import__("os").environ.pop("LIVE_EVENTS", None)
            code, text = app.call("POST", "/events/ticket", {}, sa)
        self.assertEqual(code, 404)
        self.assertIn("live updates are off", text)

    def test_a_message_wakes_the_co_rider(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        seen = s.changes(B)
        got = []
        waiter = threading.Thread(target=lambda: got.append(s.wait_change(B, seen, 5)))
        waiter.start()
        s.send_message(A, a, "on my way")
        waiter.join(6)
        self.assertTrue(got and got[0][0] > seen[0])

    def test_a_new_ride_elsewhere_changes_the_feed(self):
        s = fresh(A, C)
        seen = s.changes(C)
        post(s, A, destination="airport")
        mine, feed = s.changes(C)
        self.assertEqual(mine, seen[0])
        self.assertGreater(feed, seen[1])

    def test_nothing_is_announced_before_the_write_commits(self):
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        seen = s.changes(B)
        with s.lock:
            s.send_message(A, a, "inside a write")
            self.assertEqual(s.changes(B), seen)      # not yet
        self.assertNotEqual(s.changes(B), seen)        # now

    def test_the_stream_over_http(self):
        import socket
        patcher = mock.patch.dict("os.environ", {"LIVE_EVENTS": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        s = fresh(A, B)
        a, b = post(s, A), post(s, B)
        app = live(self, s)
        self.assertEqual(app.call("POST", "/events/ticket", {})[0], 401)
        self.assertEqual(app.call("GET", "/events?ticket=nope")[0], 401)
        sb = app.sign_in(B)
        ticket = json.loads(app.call("POST", "/events/ticket", {}, sb)[1])["ticket"]
        host, port = app.base.split("//")[1].split(":")
        sock = socket.create_connection((host, int(port)), timeout=5)
        sock.sendall(f"GET /events?ticket={ticket} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        buf = b""
        while b"event: hello" not in buf:
            buf += sock.recv(4096)
        self.assertIn(b"text/event-stream", buf)
        s.send_message(A, a, "here")
        while b"event: change" not in buf:
            buf += sock.recv(4096)
        self.assertIn(b'"mine": true', buf)
        sock.close()
        s._touch([B])           # the closed stream finds out at once and ends
        # a ticket works once (the test server is single-threaded, so ask
        # the store rather than open a second connection)
        from app.auth import AuthError
        with self.assertRaises(AuthError):
            s.use_ticket(ticket)



class Release_ACleanStartOnce(unittest.TestCase):
    """Going live: the test trips and test scores are wiped once; accounts,
    blocks and settings stay; a restart never wipes again."""

    def test_opening_a_store_alone_never_wipes(self):
        s = fresh(A, B)
        post(s, A)
        s.db.execute("DELETE FROM maintenance")
        Store(s.db.url)                                        # not the server
        self.assertEqual(count(s, "requests"), 1)

    def test_wipes_trips_and_scores_once_and_keeps_accounts(self):
        import os
        import os
        import tempfile
        path = "sqlite://" + os.path.join(tempfile.mkdtemp(), "live.db")
        box = {"t": NOW}
        s = Store(path, clock=lambda: box["t"])
        for e in (A, B):
            s.sign_in("t", lambda t, e=e: claims(e))
        s.block(A, C)
        s.set_notify_prefs(A, {"messages": False})
        a, b = s.post_request(A, "kudasan", "from_campus", [SLOT], 0, 0), \
            s.post_request(B, "kudasan", "from_campus", [SLOT], 0, 0)
        s.send_message(A, a, "test message")
        set_score(s, A, 33)
        # pretend this database predates the clean start
        s.db.execute("DELETE FROM maintenance")
        s.db.commit()
        with mock.patch("sys.stderr"):
            live = Store(path, clock=lambda: box["t"])          # the new release
            self.assertTrue(live.clean_start_once())            # the server starts
        for table in Store.TRIP_TABLES:
            self.assertEqual(count(live, table), 0, table)
        self.assertEqual(live.score(A), credibility.START)
        self.assertEqual(count(live, "users"), 2)
        self.assertEqual(live.blocked(A), [C])
        self.assertFalse(live.notify_prefs(A)["messages"])
        # a restart, or the next deploy: nothing is wiped again
        post_again = live.post_request(A, "kudasan", "from_campus", [LATER], 0, 0)
        again = Store(path, clock=lambda: box["t"])
        self.assertFalse(again.clean_start_once())
        self.assertEqual(again.request(post_again).id, post_again)
        self.assertEqual(count(again, "requests"), 1)


class T21_TheScoreShownIsTheFadedOne(unittest.TestCase):
    """T21: /me returned the score read before the fade ran, so the number
    on screen lagged one load behind the account sheet beside it."""

    def test_the_first_read_after_a_month_shows_the_recovered_score(self):
        s = fresh(A)
        set_score(s, A, 45)
        s.db.execute("INSERT INTO score_log(email,reason,change,destination,"
                     "created) VALUES(?,?,?,?,?)",
                     (A, "no_show", -25, "kudasan", NOW - 60 * DAY))
        s.db.commit()
        me = s.profile(A)
        self.assertGreater(me["score"], 45)
        self.assertEqual(me["score"], me["credibility"]["score"])
        self.assertEqual(me["score"], s.score(A))


class T21_UsingTheAppNeverStopsOldMistakesFading(unittest.TestCase):
    """T21: fading was timed from the newest row of the score history, and a
    free cancel writes a 0-point row, so a rider below the start who kept
    posting and cancelling waiting trips restarted the clock every time and
    never recovered, while one who stayed away did."""

    def late_cancel(self, s):
        a, _ = post(s, A), post(s, B)
        at(s, SLOT, 60)
        s.cancel(A, a)                                   # 100 -> 90
        return s.box["t"]

    def test_free_cancels_do_not_restart_the_clock(self):
        s = fresh(A, B)
        t0 = self.late_cancel(s)
        for d in range(3, 91, 3):
            s.box["t"] = t0 + d * DAY
            w = post(s, A, slots=(s.box["t"] + 10 * DAY,))
            s.cancel(A, w)                               # free, 0 points
        idle = fresh(A, B)
        idle.box["t"] = self.late_cancel(idle) + 90 * DAY
        self.assertEqual(s.score(A), idle.score(A))
        self.assertEqual(s.score(A), 98)                 # gap 10 -> 1.25

    def test_reading_the_score_daily_fades_like_not_reading_it(self):
        s = fresh(A, B)
        t0 = self.late_cancel(s)
        for d in range(1, 61):
            s.box["t"] = t0 + d * DAY
            s.score(A)
        self.assertEqual(s.score(A), 97)                 # gap 10 -> 2.5
        total = s.db.one("SELECT SUM(change) AS t FROM score_log "
                         "WHERE email=?", (A,))["t"]
        self.assertEqual(credibility.START + total, s.score(A))

    def test_a_new_mistake_starts_the_fade_again(self):
        s = fresh(A, B)
        t0 = self.late_cancel(s)                         # 60
        s.box["t"] = t0 + 30 * DAY
        self.assertEqual(s.score(A), 95)
        a, _ = (post(s, A, slots=(s.box["t"] + 5 * HOUR,)),
                post(s, B, slots=(s.box["t"] + 5 * HOUR,)))
        s.box["t"] += 4 * HOUR
        s.cancel(A, a)                                   # 95 -> 85
        self.assertEqual(s.score(A), 85)
        s.box["t"] += 30 * DAY
        self.assertEqual(s.score(A), 92)                 # gap 15 -> 7.5


class T21_OldScoresMoveToTheNewStart(unittest.TestCase):
    """T21 amended: scores kept on the old scale (start 70) move once to the
    new one (start 100): +30, at most 100, and the history still adds up."""

    def test_old_scores_move_once_and_still_add_up(self):
        s = fresh(A, B, C)
        old = {A: 70, B: 50, C: 85}               # new, -20 so far, +15 so far
        for e, v in old.items():
            set_score(s, e, v)
            s.db.execute("DELETE FROM score_log WHERE email=?", (e,))
            if v != 70:
                s.db.execute("INSERT INTO score_log(email,reason,change,"
                             "destination,created) VALUES(?,?,?,?,?)",
                             (e, "no_show" if v < 70 else "rode", v - 70,
                              "kudasan", NOW))
        s.db.commit()
        self.assertTrue(s.rescale_once())
        self.assertEqual([s.score(e) for e in (A, B, C)], [100, 80, 100])
        for e in (A, B, C):
            total = s.db.one("SELECT COALESCE(SUM(change),0) AS t FROM "
                             "score_log WHERE email=?", (e,))["t"]
            self.assertEqual(credibility.START + total, s.score(e), e)
        self.assertFalse(s.rescale_once())        # never twice
        self.assertEqual([s.score(e) for e in (A, B, C)], [100, 80, 100])
        page = PAGE.read_text(encoding="utf-8")
        self.assertIn("rescaled:", page)          # the history explains it


class T32_TheAppKeepsAnsweringWhenTheDatabaseIsSlow(unittest.TestCase):
    """T32: one stuck database call used to freeze the whole live app:
    every request queued behind the lock, threads piled up, and even the
    page itself stopped loading until Azure restarted the app."""

    def hold_the_database(self, s):
        """Hold the store's lock from another thread until the test ends."""
        held, done = threading.Event(), threading.Event()

        def holder():
            with s.db.lock:
                held.set()
                done.wait(10)
        threading.Thread(target=holder, daemon=True).start()
        held.wait(5)
        self.addCleanup(done.set)
        return done

    def test_a_request_that_cannot_get_the_database_is_told_to_retry(self):
        import time
        from app import db
        s = fresh()
        app = live(self, s)
        token = app.sign_in(A)
        body = {"destination": "kudasan", "slots": [SLOT],
                "handbags": 0, "suitcases": 0}
        with mock.patch.object(db, "LOCK_WAIT", 0.3):
            release = self.hold_the_database(s)
            started = time.monotonic()
            code, text = app.call("POST", "/requests", body, token)
            self.assertEqual(code, 503, text)
            self.assertLess(time.monotonic() - started, 3)
            self.assertIn("try again", text)
            release.set()
            time.sleep(0.1)
            code, _ = app.call("POST", "/requests", body, token)
        self.assertEqual(code, 201)
        self.assertEqual(count(s, "requests"), 1)

    def test_health_answers_while_the_database_is_held(self):
        s = fresh(A)
        app = live(self, s)
        self.hold_the_database(s)
        code, text = app.call("GET", "/health")       # no session needed
        self.assertEqual(code, 200)
        out = json.loads(text)
        self.assertIsNotNone(out["db_busy_for_s"])
        self.assertEqual(out["engine"], s.db.engine)
        self.assertNotIn("@", text)

    def test_health_says_whether_the_database_survives_a_deploy(self):
        from app.db import Database
        from app.server import default_database
        d = Database("sqlite://:memory:")
        d.url = "sqlite:///home/site/wwwroot/rides.db"   # inside the zip
        self.assertFalse(d.describe()["kept_across_deploys"])
        d.url = "sqlite:///home/data/rides.db"
        self.assertTrue(d.describe()["kept_across_deploys"])
        env = {"WEBSITE_HOSTNAME": "cabsharing.azurewebsites.net"}
        with mock.patch.dict("os.environ", env), \
                mock.patch("os.makedirs"):
            import os
            os.environ.pop("DATABASE_URL", None)
            self.assertEqual(default_database(), "sqlite:///home/data/rides.db")

    def test_one_time_jobs_never_hold_up_a_request(self):
        import time
        s = fresh()
        gate = threading.Event()
        self.addCleanup(gate.set)
        s.clean_start_once = lambda: gate.wait(10)      # a stuck start-up job
        s.start_route_lookup = lambda: None
        app = live(self, s)
        with mock.patch.dict("os.environ", {"WEBSITE_HOSTNAME": "x"}):
            started = time.monotonic()
            code, _ = app.call("GET", "/config")
            self.assertEqual(code, 200)
            self.assertLess(time.monotonic() - started, 3)

    def test_past_max_threads_a_request_is_answered_503_at_once(self):
        import socket
        import time
        from app import server
        with mock.patch.object(server, "REQUEST_TIMEOUT", 5):
            httpd = server.serve(fresh(), 0, max_threads=1)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        port = httpd.server_address[1]
        idle = socket.create_connection(("127.0.0.1", port), timeout=5)
        time.sleep(0.3)                    # the one thread is now taken
        base = f"http://127.0.0.1:{port}"
        started = time.monotonic()
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(base + "/config", timeout=5)
        self.assertEqual(caught.exception.code, 503)
        self.assertLess(time.monotonic() - started, 2)
        idle.close()                       # the thread comes free again
        for _ in range(30):
            try:
                with urllib.request.urlopen(base + "/config", timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    break
            except urllib.error.HTTPError:
                time.sleep(0.1)
        else:
            self.fail("the server did not recover")

    def test_live_streams_are_capped(self):
        from app import server
        app = live(self, fresh())
        token = app.sign_in(A)
        # live updates are off unless LIVE_EVENTS=1 (hotfix #85)
        with mock.patch.dict("os.environ", {"LIVE_EVENTS": "1"}):
            ticket = json.loads(app.call("POST", "/events/ticket", {}, token)[1])["ticket"]
            with mock.patch.object(server, "MAX_LIVE", 0):
                code, _ = app.call("GET", f"/events?ticket={ticket}")
        self.assertEqual(code, 503)
        page = PAGE.read_text(encoding="utf-8")
        self.assertIn("liveRetry", page)            # the page backs off
        self.assertIn("60000", page)

    def test_the_page_is_compressed_and_revalidated(self):
        import gzip
        app = live(self, fresh())
        req = urllib.request.Request(app.base + "/",
                                     headers={"Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.headers["Content-Encoding"], "gzip")
            etag = r.headers["ETag"]
            self.assertIn("script-src", r.headers["Content-Security-Policy"])
            self.assertEqual(gzip.decompress(r.read()), PAGE.read_bytes())
        req = urllib.request.Request(app.base + "/",
                                     headers={"If-None-Match": etag})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(caught.exception.code, 304)
        with urllib.request.urlopen(app.base + "/", timeout=5) as r:
            self.assertIsNone(r.headers["Content-Encoding"])   # not asked for
            self.assertEqual(r.read(), PAGE.read_bytes())

    def test_postgres_connections_time_out_and_notice_a_dead_link(self):
        from app.db import pg_connect_args
        args = pg_connect_args()
        self.assertTrue(args["autocommit"])
        self.assertLessEqual(args["connect_timeout"], 15)
        self.assertEqual(args["keepalives"], 1)
        self.assertLessEqual(args["keepalives_idle"]
                             + args["keepalives_interval"]
                             * args["keepalives_count"], 90)


class T33_FindAPlaceOnTheMap(unittest.TestCase):
    """T33: "Not on the list?" searches OpenStreetMap through Photon, limited
    to Gujarat, cached and spaced out; what students write is logged without
    who wrote it; and the stop map pins every stop with the rides a student
    could join there, counts only."""

    INFOCITY = {"type": "Feature",
                "geometry": {"type": "Point", "coordinates": [72.6366, 23.1919]},
                "properties": {"name": "Infocity", "city": "Gandhinagar"}}
    MUMBAI = {"type": "Feature",
              "geometry": {"type": "Point", "coordinates": [72.8777, 19.0760]},
              "properties": {"name": "Infocity", "city": "Mumbai"}}

    def setUp(self):
        from app import geocode
        geocode.clear_cache()
        self.addCleanup(geocode.clear_cache)

    def answer(self, *features):
        calls = []

        def fetch(q):
            calls.append(q)
            return {"features": list(features)}
        return fetch, calls

    def test_results_are_in_gujarat_with_the_nearest_stop(self):
        from app import geocode
        fetch, _ = self.answer(self.INFOCITY, self.MUMBAI, self.INFOCITY)
        results, source = geocode.search("Infocity", fetch, now=lambda: 100.0)
        self.assertEqual(source, "photon")
        self.assertEqual(len(results), 1)                 # Mumbai and repeat gone
        hit = results[0]
        self.assertEqual(hit["label"], "Infocity, Gandhinagar")
        self.assertIn(hit["nearest"], all_place_ids())
        self.assertNotEqual(hit["nearest"], "iitgn")
        self.assertLess(hit["km_to_nearest"], 5)

    def test_the_same_search_is_answered_from_the_cache(self):
        from app import geocode
        fetch, calls = self.answer(self.INFOCITY)
        geocode.search("Infocity", fetch, now=lambda: 100.0)
        _, source = geocode.search("  infocity ", fetch, now=lambda: 200.0)
        self.assertEqual(source, "cache")
        self.assertEqual(len(calls), 1)

    def test_lookups_are_spaced_out_and_failures_not_cached(self):
        from app import geocode
        fetch, calls = self.answer(self.INFOCITY)
        geocode.search("Infocity", fetch, now=lambda: 100.0)
        results, source = geocode.search("Sector 21", fetch, now=lambda: 100.1)
        self.assertEqual((results, source), ([], "busy"))
        self.assertEqual(len(calls), 1)

        def broken(q):
            raise OSError("down")
        self.assertEqual(geocode.search("Sector 21", broken, now=lambda: 105.0),
                         ([], "unavailable"))
        geocode.search("Sector 21", fetch, now=lambda: 110.0)
        self.assertEqual(len(calls), 2)                   # tried again, not cached

    def test_short_long_and_switched_off_searches(self):
        from app import geocode
        fetch, calls = self.answer(self.INFOCITY)
        for bad in ("ab", "x" * 61, None, 5):
            with self.assertRaises(geocode.SearchError):
                geocode.search(bad, fetch)
        with mock.patch.dict("os.environ", {"GEOCODE": "off"}):
            self.assertEqual(geocode.search("Infocity", fetch), ([], "off"))
        self.assertEqual(calls, [])

    def test_over_http_search_needs_a_session(self):
        from app import geocode
        app = live(self, fresh())
        self.assertEqual(app.call("GET", "/geocode?q=Infocity")[0], 401)
        token = app.sign_in(A)
        fetch, _ = self.answer(self.INFOCITY)
        with mock.patch.object(geocode, "fetch", fetch):
            code, text = app.call("GET", "/geocode?q=Infocity", session=token)
            self.assertEqual(code, 200, text)
            self.assertEqual(json.loads(text)["results"][0]["label"],
                             "Infocity, Gandhinagar")
            self.assertEqual(app.call("GET", "/geocode?q=ab", session=token)[0], 400)

    def test_other_places_are_logged_without_who(self):
        s = fresh(A, B)
        s.post_request(A, "kudasan", "from_campus", [SLOT], 0, 0,
                       place_note="Infocity")
        s.post_request(B, "kudasan", "from_campus", [LATER], 0, 0,
                       place_note="infocity ")
        s.post_request(B, "sargasan", "from_campus", [SLOT + DAY], 0, 0,
                       place_note="Sector 21")
        post(s, A, slots=(SLOT + 2 * DAY,))                # no note: not logged
        self.assertEqual(count(s, "other_places"), 3)
        report = s.other_places_report()
        self.assertEqual(report[0]["times"], 2)
        self.assertEqual(report[0]["nearest_stop"], "kudasan")
        self.assertEqual(report[1]["place"], "Sector 21")
        self.assertNotIn("@", json.dumps(report))
        s.box["t"] = NOW + 8 * DAY                        # last week only
        self.assertEqual(s.other_places_report(days=7), [])

    def test_the_map_pins_rides_you_can_join_and_never_who(self):
        s = fresh(A, B, C)
        post(s, A)                                        # to Kudasan
        m = s.ride_map(B, "from_campus")
        pins = {p["id"]: p for p in m["stops"]}
        self.assertEqual(set(pins), set(all_place_ids()) - {"iitgn"})
        self.assertEqual(pins["kudasan"]["rides"], 1)
        self.assertEqual(pins["kudasan"]["next"], SLOT)
        self.assertEqual(pins["airport"]["rides"], 0)      # another branch
        self.assertEqual(m["campus"]["id"], "iitgn")
        self.assertNotIn("@", json.dumps(m))
        own = {p["id"]: p for p in s.ride_map(A, "from_campus")["stops"]}
        self.assertEqual(own["kudasan"]["rides"], 0)       # own ride left out
        # T25 as amended for #88: a ride with someone who blocked you is left
        # out (your own blocks never change what you see)
        s.block(A, C)
        self.assertEqual({p["id"]: p for p in s.ride_map(C)["stops"]}
                         ["kudasan"]["rides"], 0)
        app = live(self, s)
        self.assertEqual(app.call("GET", "/ride-map")[0], 401)

    def test_the_page_searches_through_our_server_only(self):
        page = PAGE.read_text(encoding="utf-8")
        self.assertIn('id="ride-map"', page)
        self.assertIn('id="place-hits"', page)
        self.assertIn("/geocode?q=", page)
        self.assertIn("OpenStreetMap", page)              # the data's licence
        script = page.split("<script>")[1]
        self.assertNotIn("photon.komoot.io/api", script)
        self.assertNotIn("nominatim", page.lower())
        self.assertNotIn("maps.googleapis", page)


def all_place_ids():
    from app import places
    return list(places.PLACES)


if __name__ == "__main__":
    unittest.main()


class T34_BookUntilItLeaves(unittest.TestCase):
    """A ride can be posted, joined and cancelled until it leaves. Inside the
    last 15 minutes groups stay fixed: a late rider only fills a free seat or
    rides with others still waiting, and cancelling costs credibility."""

    def test_posting_ten_minutes_before_is_accepted(self):
        s = fresh(A)
        at(s, SLOT, 10)
        rid = post(s, A)
        self.assertEqual(s.view(A, rid)["state"], "waiting")

    def test_a_late_rider_takes_a_free_seat(self):
        s = fresh(A, B, C)
        post(s, A), post(s, B)
        at(s, SLOT, 10)
        s.regroup_due()
        c = s.join_time(C, "kudasan", "from_campus", SLOT)
        cab = s._row(c)["cab_id"]
        self.assertIsNotNone(cab)
        self.assertEqual(len(s.trip(cab).members), 3)
        self.assertTrue(s.view(C, c)["group"]["revealed"])   # T9: names now

    def test_two_late_riders_ride_together(self):
        s = fresh(A, B)
        at(s, SLOT, 5)
        a, b = post(s, A), post(s, B)
        self.assertEqual(sorted(s.group_of(a) or []), sorted([a, b]))

    def test_nobody_seated_is_displaced_after_the_freeze(self):
        s = fresh(A, B, C, D, E)
        a = post(s, A)
        for e in (B, C, D):
            post(s, e)
        set_score(s, D, 60)
        cab = s._row(a)["cab_id"]
        at(s, SLOT, 10)
        s.regroup_due()
        before = sorted(m.email for m in s.trip(cab).members)
        e = post(s, E)                               # 100 beats the 60
        self.assertEqual(sorted(m.email for m in s.trip(cab).members), before)
        self.assertEqual(s.view(E, e)["state"], "waiting")

    def test_cancelling_in_the_last_minutes_costs_ten(self):
        s = fresh(A, B, C)
        a, _, _ = post(s, A), post(s, B), post(s, C)
        at(s, SLOT, 2)
        s.cancel(A, a)
        self.assertEqual(s.score(A), credibility.START
                         + credibility.LATE_CANCEL_PENALTY)

    def test_nothing_after_it_leaves(self):
        s = fresh(A, B)
        a = post(s, A)
        s.box["t"] = SLOT
        with self.assertRaises(Error):
            post(s, B)
        with self.assertRaises(Error):
            s.join_time(B, "kudasan", "from_campus", SLOT)


class T35_AdminsSeeEveryUserAndRide(unittest.TestCase):
    """T35: an admin sees every user and every ride and changes who is an
    admin; nobody else can, and the list is never empty."""

    def setUp(self):
        from app.store import FIRST_ADMIN
        self.ADMIN = FIRST_ADMIN

    def test_the_first_admin_is_there_on_a_new_database(self):
        s = fresh()
        self.assertTrue(s.is_admin(self.ADMIN))
        self.assertFalse(s.is_admin(A))
        self.assertEqual(count(s, "admins"), 1)

    def test_nobody_else_can_use_the_admin_routes(self):
        s = fresh()
        app = live(self, s)
        b = app.sign_in(B)
        self.assertFalse(json.loads(app.call("GET", "/me", session=b)[1])["admin"])
        for method, path, body in (("GET", "/admin/users", None),
                                   ("GET", "/admin/rides", None),
                                   ("GET", "/admin/admins", None),
                                   ("POST", "/admin/admins", {"email": B}),
                                   ("POST", "/admin/admins/remove",
                                    {"email": self.ADMIN})):
            self.assertEqual(app.call(method, path, body, b)[0], 403, path)
            self.assertEqual(app.call(method, path, body)[0], 401, path)
        self.assertFalse(s.is_admin(B))
        self.assertTrue(s.is_admin(self.ADMIN))

    def test_an_admin_sees_every_user_and_ride_but_no_phone_or_handle(self):
        s = fresh()
        app = live(self, s, names={A: "Asha Raman", B: "Bhavin Shah"})
        adm, a, b = app.sign_in(self.ADMIN), app.sign_in(A), app.sign_in(B)
        self.assertTrue(json.loads(app.call("GET", "/me", session=adm)[1])["admin"])
        for who in (a, b):
            code, text = app.call("POST", "/requests", {
                "destination": "kudasan", "slots": [SLOT],
                "handbags": 0, "suitcases": 0}, who)
            self.assertEqual(code, 201, text)
        code, users = app.call("GET", "/admin/users", session=adm)
        self.assertEqual(code, 200, users)
        got = {u["email"]: u for u in json.loads(users)["users"]}
        self.assertEqual(set(got), {A, B, self.ADMIN})
        self.assertEqual(got[A]["name"], "Asha Raman")
        self.assertEqual(got[A]["booked"], 1)
        self.assertTrue(got[self.ADMIN]["admin"])
        code, rides = app.call("GET", "/admin/rides", session=adm)
        self.assertEqual(code, 200, rides)
        listed = json.loads(rides)["rides"]
        self.assertEqual(sorted(r["email"] for r in listed), sorted([A, B]))
        self.assertTrue(all(r["state"] == "grouped" and r["departure"] == SLOT
                            for r in listed))
        for text in (users, rides):               # T10 still holds
            self.assertNotIn("phone", text)
            self.assertNotIn("0000000000", text)
            self.assertNotIn("relay-", text)

    def test_admins_add_and_remove_admins_but_never_the_last(self):
        s = fresh()
        app = live(self, s)
        adm, b = app.sign_in(self.ADMIN), app.sign_in(B)
        code, text = app.call("POST", "/admin/admins", {"email": "x@gmail.com"}, adm)
        self.assertEqual(code, 400, text)
        code, text = app.call("POST", "/admin/admins", {"email": " " + B.upper()}, adm)
        self.assertEqual(code, 200, text)
        self.assertTrue(s.is_admin(B))
        self.assertEqual(app.call("GET", "/admin/users", session=b)[0], 200)
        code, text = app.call("POST", "/admin/admins/remove",
                              {"email": self.ADMIN}, b)
        self.assertEqual(code, 200, text)
        self.assertFalse(s.is_admin(self.ADMIN))
        self.assertEqual(app.call("GET", "/admin/users", session=adm)[0], 403)
        code, text = app.call("POST", "/admin/admins/remove", {"email": B}, b)
        self.assertEqual(code, 400, text)             # the last admin stays
        self.assertTrue(s.is_admin(B))

    def test_the_first_admin_is_not_added_back_after_a_restart(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            url = "sqlite://" + os.path.join(d, "rides.db")
            s = Store(url, clock=lambda: NOW)
            s.add_admin(self.ADMIN, B)
            s.remove_admin(B, self.ADMIN)
            s.db.close()
            again = Store(url, clock=lambda: NOW)      # the server restarts
            self.assertFalse(again.is_admin(self.ADMIN))
            self.assertTrue(again.is_admin(B))
            again.db.close()

    def test_lists_come_a_page_at_a_time(self):
        s = fresh(A, B, C)
        s.sign_in("token", lambda t: claims(self.ADMIN))
        for e in (A, B, C):
            post(s, e, slots=(SLOT + HOUR * (ord(e[0]) - 96),))
        page = s.admin_users(self.ADMIN, limit=2)
        self.assertEqual([u["email"] for u in page["users"]], [A, B])
        rest = s.admin_users(self.ADMIN, limit=2, after=page["next"])
        self.assertEqual([u["email"] for u in rest["users"]], [C, self.ADMIN])
        self.assertIsNone(rest["next"])
        first = s.admin_rides(self.ADMIN, limit=2)
        second = s.admin_rides(self.ADMIN, limit=2, before=first["next"])
        self.assertEqual(len(first["rides"]) + len(second["rides"]), 3)
        self.assertEqual(first["total"], 3)

    def test_an_emptied_admin_list_gets_the_first_admin_back(self):
        # as on PostgreSQL, where a test starts by emptying every table
        s = fresh()
        with s.lock:
            s.db.execute("DELETE FROM admins")
            s.db.commit()
        self.assertTrue(s.is_admin(self.ADMIN))
        self.assertEqual(count(s, "admins"), 1)


class T35_AnAdminSeesOneStudentsHistory(unittest.TestCase):
    """T35: clicking a student shows every ride they booked, what happened,
    who else was in that cab, and the credibility each ride changed."""

    def setUp(self):
        from app.store import FIRST_ADMIN
        self.ADMIN = FIRST_ADMIN

    def two_rides(self):
        s = fresh(A, B, C)
        s.sign_in("token", lambda t: claims(self.ADMIN))
        set_score(s, A, 80)
        r1 = post(s, A)                                  # rides with B
        post(s, B)
        r2 = post(s, A, slots=(LATER,), destination="airport")
        post(s, C, slots=(LATER,), destination="airport")
        at(s, LATER, 60)                                 # inside 2 hours
        s.cancel(A, r2)                                  # late: -10
        s.box["t"] = SLOT + 1
        s.confirm_ride(A, r1)
        s.box["t"] = SLOT + s.SETTLE_AFTER + 1
        s.settle_due()                                   # rode: +5
        return s, r1, r2

    def test_rides_partners_and_credibility_per_ride(self):
        s, r1, r2 = self.two_rides()
        h = s.admin_user_history(self.ADMIN, A)
        self.assertEqual(h["user"]["email"], A)
        rides = {r["id"]: r for r in h["rides"]}
        self.assertEqual(list(rides), [r2, r1])          # newest first
        self.assertEqual([p["email"] for p in rides[r1]["partners"]], [B])
        self.assertEqual([(c["reason"], c["change"])
                          for c in rides[r1]["score_changes"]], [("rode", 5)])
        self.assertTrue(rides[r1]["rode"])
        self.assertEqual(rides[r2]["state"], "cancelled")
        self.assertEqual([p["email"] for p in rides[r2]["partners"]], [C])
        self.assertEqual([(c["reason"], c["change"])
                          for c in rides[r2]["score_changes"]],
                         [("late_cancel", -10)])
        self.assertEqual(h["totals"], {"booked": 2, "rode": 1,
                                       "cancelled": 1, "no_shows": 0})
        self.assertNotIn("relay-", repr(h))              # T10
        self.assertNotIn("phone", repr(h))

    def test_only_an_admin_over_http(self):
        import urllib.parse
        s, _, _ = self.two_rides()
        app = live(self, s)
        adm, b = app.sign_in(self.ADMIN), app.sign_in(B)
        path = "/admin/users/" + urllib.parse.quote(A)
        code, text = app.call("GET", path, session=adm)
        self.assertEqual(code, 200, text)
        self.assertEqual(len(json.loads(text)["rides"]), 2)
        self.assertEqual(app.call("GET", path, session=b)[0], 403)
        self.assertEqual(app.call("GET", path)[0], 401)
        self.assertEqual(app.call("GET", "/admin/users/nobody%40iitgn.ac.in",
                                  session=adm)[0], 400)


class T36_EditAWaitingTrip(unittest.TestCase):
    """T36: a trip nobody is riding with yet can be edited until 5 minutes
    before its earliest time; it is then placed again."""

    def edit(self, s, who, rid, **kw):
        f = {"destination": "kudasan", "direction": "from_campus",
             "slots": [SLOT], "handbags": 0, "suitcases": 0}
        f.update(kw)
        return s.edit_request(who, rid, f["destination"], f["direction"],
                              f["slots"], f["handbags"], f["suitcases"],
                              f.get("party", 1), f.get("vehicle", "cab"))

    def test_place_times_and_luggage_change(self):
        s = fresh(A)
        rid = post(s, A)
        self.assertEqual(self.edit(s, A, rid, destination="airport",
                                   slots=[LATER, LATER + HOUR],
                                   suitcases=1), "waiting")
        row = s._row(rid)
        self.assertEqual((row["destination"], row["suitcases"]), ("airport", 1))
        self.assertEqual(s._offered(rid), [LATER, LATER + HOUR])
        self.assertEqual(count(s, "requests"), 1)        # edited, not a new one

    def test_an_edited_trip_can_be_grouped_at_once(self):
        s = fresh(A, B)
        post(s, B, slots=(LATER,), destination="airport")
        rid = post(s, A)
        self.assertEqual(self.edit(s, A, rid, destination="airport",
                                   slots=[LATER]), "grouped")

    def test_not_once_someone_is_riding_with_you(self):
        s = fresh(A, B)
        rid = post(s, A)
        post(s, B)
        with self.assertRaises(Error):
            self.edit(s, A, rid, destination="airport")
        self.assertEqual(s._row(rid)["destination"], "kudasan")

    def test_until_five_minutes_before(self):
        s = fresh(A)
        rid = post(s, A)
        at(s, SLOT, 6)
        self.edit(s, A, rid, slots=[SLOT, LATER])
        at(s, SLOT, 4)
        with self.assertRaises(Error):
            self.edit(s, A, rid, slots=[LATER])
        self.assertEqual(s._offered(rid), [SLOT, LATER])

    def test_never_someone_elses_or_a_cancelled_trip(self):
        s = fresh(A, B)
        rid = post(s, A)
        with self.assertRaises(NotYours):
            self.edit(s, B, rid, destination="airport")
        s.cancel(A, rid)
        with self.assertRaises(Error):
            self.edit(s, A, rid, destination="airport")

    def test_bad_values_change_nothing(self):
        s = fresh(A)
        rid = post(s, A)
        for bad in ({"suitcases": -1}, {"destination": "mars"},
                    {"slots": []}, {"slots": [NOW - 1]}, {"vehicle": "bike"}):
            with self.assertRaises(Error):
                self.edit(s, A, rid, **bad)
        self.assertEqual(s._offered(rid), [SLOT])
        self.assertEqual(s._row(rid)["destination"], "kudasan")

    def test_not_onto_a_time_of_another_trip(self):
        s = fresh(A)
        post(s, A, slots=(LATER,), destination="airport")
        rid = post(s, A)
        with self.assertRaises(Error):
            self.edit(s, A, rid, slots=[LATER])
        self.edit(s, A, rid, slots=[SLOT], suitcases=1)  # its own time is fine

    def test_editing_is_not_a_booking(self):
        s = fresh(A)
        rids = [post(s, A, slots=(SLOT + i * HOUR,)) for i in range(5)]
        self.edit(s, A, rids[0], slots=[SLOT + 20 * HOUR])   # 6th action, fine

    def test_over_http(self):
        s = fresh()
        app = live(self, s)
        a, b = app.sign_in(A), app.sign_in(B)
        code, text = app.call("POST", "/requests", {
            "destination": "kudasan", "slots": [SLOT], "handbags": 0,
            "suitcases": 0}, a)
        self.assertEqual(code, 201, text)
        rid = json.loads(text)["request"]
        body = {"destination": "airport", "slots": [LATER], "handbags": 1,
                "suitcases": 0}
        self.assertEqual(app.call("POST", f"/requests/{rid}/edit", body, b)[0], 403)
        code, text = app.call("POST", f"/requests/{rid}/edit", body, a)
        self.assertEqual(code, 200, text)
        self.assertEqual(s._row(rid)["destination"], "airport")


class Page_RefreshNeverPullsYouAway(unittest.TestCase):
    """A refresh used to send a student back to My trips (on laptops, the
    main page) from Settings, every minute, once any trip had been opened."""

    def test_the_trip_reopens_only_on_the_first_load(self):
        page = (pathlib.Path(__file__).resolve().parent.parent
                / "index.html").read_text(encoding="utf-8")
        body = page[page.index("async function refresh(){"):]
        body = body[:body.index("\n}\n")]
        self.assertIn("const first = !mine.loaded", body)
        self.assertIn("if (first && openKey && tab !== 'trips') showTab('trips')",
                      body)
        self.assertNotRegex(body, r"\n\s*if \(openKey && tab !== 'trips'\)")


class Page_EveryTopLevelNameIsDeclaredOnce(unittest.TestCase):
    """A second top-level `const`/`let`/`function` with a name already used
    stops the whole page script, so nobody can even sign in. The Python tests
    never run the page's JavaScript, so this checks the declarations."""

    def test_no_name_is_declared_twice(self):
        import re
        page = (pathlib.Path(__file__).resolve().parent.parent
                / "index.html").read_text(encoding="utf-8")
        names = re.findall(
            r"^(?:const|let|var|function|async function|class)\s+([A-Za-z_$][\w$]*)",
            page, re.M)
        seen, twice = set(), set()
        for n in names:
            (twice if n in seen else seen).add(n)
        self.assertEqual(twice, set())


class T35_AStudentsHistoryShowsBlocksAndReports(unittest.TestCase):
    """T35: the history also shows whom the student blocked and who blocked
    them, and in each ride whom they reported as a no-show and who
    reported them, by name and email, never by relay handle (T10)."""

    def test_blocks_and_reports(self):
        from app.store import FIRST_ADMIN
        s = fresh(A, B, C, D)
        s.sign_in("token", lambda t: claims(FIRST_ADMIN))
        s.block(A, D)
        s.block(C, A)
        ra, rb = post(s, A), post(s, B)
        cab = s._row(ra)["cab_id"]
        self.assertIsNotNone(cab)
        s.box["t"] = SLOT + MIN                       # after it left
        s.report_no_show(B, rb, s._handle(A, cab))
        s.report_no_show(A, ra, s._handle(B, cab))
        h = s.admin_user_history(FIRST_ADMIN, A)
        self.assertEqual([b["email"] for b in h["blocked"]], [D])
        self.assertEqual([b["email"] for b in h["blocked_by"]], [C])
        ride = h["rides"][0]
        self.assertEqual(ride["reported"], [B])
        self.assertEqual(ride["reported_by"], [B])
        self.assertEqual((h["activity"]["reports_made"],
                          h["activity"]["reports_received"]), (1, 1))
        self.assertNotIn("relay-", repr(h))
        b = s.admin_user_history(FIRST_ADMIN, B)
        self.assertEqual(b["rides"][0]["reported_by"], [A])
        self.assertEqual(b["blocked"], [])
