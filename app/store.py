"""Storage and the life of a request: post, group, accept, reveal, cancel.

Time is owned by the server. Every rule about "15 minutes before" or "2 hours
before" is derived from the server's own clock - never from anything a client
sends. Tests inject a fake `clock` instead, so they stay deterministic.

A raw phone number is stored (we need something to mask) but never leaves this
module un-masked - see `new_handle` and SPEC T10.
"""
import dataclasses
import hashlib
import hmac
import math
import re
import secrets
import sys
import threading
import time

from app import checkin, fares, geo, auth, credibility, matching, models, places
from app.db import Database, schema

REVEAL_BEFORE = 15 * 60           # seconds; identities may show, group fixed
FREE_CANCEL_BEFORE = 2 * 60 * 60  # seconds; cancelling earlier is free
# T5: how many rides one student may book (post or join), cancelled ones
# included, in any window: (window in seconds, most bookings). This replaced
# the 40-minute gap between one student's trips; only two trips at the same
# time are still refused.
BOOKING_LIMITS = ((10 * 60, 5), (60 * 60, 10))
EDIT_BEFORE = 5 * 60              # T36: a waiting trip is editable until then
MAX_AHEAD = 30 * 24 * 60 * 60     # seconds; no slot further out than this
SESSION_LIFE = 14 * 24 * 60 * 60  # seconds; sign in again after two weeks
MAX_SLOTS = 12                    # times one request may offer (T28)
DIRECTIONS = ("from_campus", "to_campus")
BLOCKABLE = re.compile(r"[a-z0-9._%+-]+@iitgn\.ac\.in")


def whole_number(value, what):
    """A whole number from 2, 2.0 or "2"; never a bool, 2.7, NaN or inf."""
    if isinstance(value, bool):
        raise Error(f"{what} must be a whole number")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise Error(f"{what} must be a whole number")
    if not math.isfinite(number) or number != int(number):
        raise Error(f"{what} must be a whole number")
    return int(number)


def page_size(value, default, most):
    """How many items one page holds (T27): `default` when not asked, never
    more than `most`, and at least one."""
    if value is None or value == "":
        return default
    n = whole_number(value, "the page size")
    if n < 1:
        raise Error("a page holds at least one item")
    return min(n, most)


def trip_shape(party, vehicle):
    """Which vehicle, and how many people travel on this request (T22).

    The poster counts, so a rider with one friend says 2. A party must leave
    at least one seat, or there is nobody to share with."""
    if vehicle not in matching.VEHICLES:
        raise Error(f"unknown vehicle: {vehicle}")
    party = whole_number(party, "the number of people")
    most = matching.VEHICLES[vehicle]["seats"] - 1
    if not 1 <= party <= most:
        raise Error(f"by {vehicle}, 1 to {most} people can travel together, "
                    f"so there is a seat left to share")
    return party, vehicle


NOTE_MAX = 60


def clean_place_note(value):
    """Where exactly a rider is going, when it is not on the list (#56).

    Optional free text, shown to the group. Matching, fares and check-in use
    the listed stop the rider picked as nearest, never this note."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise Error("where exactly must be text")
    if any(ord(c) < 32 for c in value):
        raise Error("where exactly must be one line")
    value = " ".join(value.split())
    if len(value) > NOTE_MAX:
        raise Error(f"where exactly can be at most {NOTE_MAX} characters")
    return value or None


def luggage_counts(handbags, suitcases, vehicle="cab"):
    """Both counts as whole numbers a single vehicle could carry (T3, #22, #23).

    Accepts 2, 2.0 and "2" (query strings arrive as text). Refuses anything
    else - booleans, 2.7, NaN, infinity, and numbers too big for one cab,
    which used to overflow `int()` or the database column and crash the
    request instead of being refused.
    """
    out = []
    cap = matching.VEHICLES.get(vehicle, matching.VEHICLES["cab"])
    for value, limit, what in ((handbags, cap["handbags"], "handbags"),
                               (suitcases, cap["suitcases"], "suitcases")):
        if isinstance(value, bool):
            raise Error("luggage counts must be whole numbers")
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise Error("luggage counts must be whole numbers")
        if not math.isfinite(number) or number != int(number):
            raise Error("luggage counts must be whole numbers")
        number = int(number)
        if number < 0:
            raise Error("luggage counts cannot be negative")
        if number > limit:
            noun = what[:-1] if limit == 1 and what.endswith("s") else what
            raise Error(f"one {vehicle} carries at most {limit} {noun}")
        out.append(number)
    return tuple(out)


class Error(Exception):
    pass


class NotYours(Error):
    """Acting on someone else's request (SPEC T12)."""


class NotAdmin(NotYours):
    """An admin-only action by someone who is not an admin (SPEC T35)."""


# T35: the first admin, added when the admin list is empty (a new database).
# After that the list is changed only by admins, in Settings.
FIRST_ADMIN = "gella.saikrishna@iitgn.ac.in"
ADMIN_PAGE = 100                  # users or rides per admin page (T27)
ADMIN_PAGE_MAX = 500
IITGN_EMAIL = re.compile(r"[a-z0-9._%+-]+@iitgn\.ac\.in")


def new_handle():
    """A fresh relay handle, drawn at random (SPEC T10).

    It must not be derived from the email. A hash of the address looks masked
    but is not: IITGN addresses follow a predictable shape, so an attacker
    hashes guesses until one matches and the partner is named. That is a
    guessing attack against a short, public-format input, and no amount of
    hashing fixes it - so the handle carries no information about the account
    at all and is stored instead of recomputed.
    """
    return f"relay-{secrets.token_hex(5)}@share.iitgn"


def near_busy(busy, departure):
    """Does the student already hold a trip at `departure` (T5)? Only the
    same time clashes; trips a minute apart are allowed (T5 amended)."""
    return departure in busy


def real_type(db):
    return "REAL" if db.engine == "sqlite" else "DOUBLE PRECISION"


class Store:
    def __init__(self, url=None, clock=time.time):
        """`url` picks the engine: a postgres:// URL in deployment, SQLite
        otherwise. See app/db.py - nothing here knows which it is."""
        self.db = Database(url)
        self.lock = self.db.lock
        self.clock = clock
        self.db.script(schema(self.db))
        # columns added after the live database was created (see db.py)
        self.db.add_column_if_missing("requests", "notice", "TEXT")
        self.db.add_column_if_missing("users", "gender", "TEXT")
        self.db.add_column_if_missing("requests", "party",
                                      "INTEGER NOT NULL DEFAULT 1")
        self.db.add_column_if_missing("requests", "vehicle",
                                      "TEXT NOT NULL DEFAULT 'cab'")
        self.db.add_column_if_missing("users", "handle", "TEXT")
        # who reported, by account: a handle is per cab now (issue #89), so
        # the 30-day report cap (T17) cannot count by handle any more
        self.db.add_column_if_missing("reports", "reporter_email", "TEXT")
        self.db.add_column_if_missing("requests", "place_note", "TEXT")
        self.db.add_column_if_missing("requests", "cleared",
                                      "INTEGER NOT NULL DEFAULT 0")
        self.db.add_column_if_missing("requests", "rode",
                                      "INTEGER NOT NULL DEFAULT 0")
        self.db.add_column_if_missing("cabs", "settled",
                                      "INTEGER NOT NULL DEFAULT 0")
        self.db.add_column_if_missing("requests", "checked_in", real_type(self.db))
        # when the rider took their seat in this cab: they read only the
        # messages written since (T16, issue #93)
        self.db.add_column_if_missing("requests", "seated_at", real_type(self.db))
        self.db.add_column_if_missing("reports", "created", real_type(self.db))
        # what Ola or Uber showed the rider for their trip, if they said (T30)
        self.db.add_column_if_missing("requests", "quote", real_type(self.db))
        # T35: which ride a score change was for, and the cab a rider left
        # when they cancelled, so an admin sees the partners of that ride too
        self.db.add_column_if_missing("score_log", "request_id", "INTEGER")
        self.db.add_column_if_missing("requests", "last_cab_id", "INTEGER")
        # how many messages one unread chat notification stands for (T29)
        self.db.add_column_if_missing("notifications", "times",
                                      "INTEGER NOT NULL DEFAULT 1")
        # one reminder of each kind per trip, however often it is checked
        self.db.add_index("notifications_once", "notifications",
                          ["email", "dedupe"], unique=True,
                          where="dedupe IS NOT NULL")
        self.db.add_index("notifications_by_email", "notifications",
                          ["email", "id"])
        # T5 in the database itself: one seat per student per cab, whatever
        # the code above does (Trip.refusal is the rule; this is the backstop)
        self.db.add_index("one_seat_per_student", "requests",
                          ["cab_id", "email"], unique=True,
                          where="state = 'grouped'")
        # the lookups every page load makes
        self.db.add_index("requests_by_email", "requests", ["email"])
        self.db.add_index("requests_by_cab", "requests", ["cab_id"])
        self.db.add_index("requests_waiting", "requests",
                          ["destination", "direction", "state"])
        self.db.add_index("slots_by_time", "request_slots", ["departure"])
        self.db.add_index("messages_by_cab", "messages", ["cab_id"])
        # at scale (docs/scale-review.md): what the feed, settling, the
        # score history, chat pages, blocks and session clean-up look up
        self.db.add_index("cabs_by_time", "cabs", ["departure"])
        self.db.add_index("cabs_by_way", "cabs", ["direction", "departure"])
        self.db.add_index("cabs_unsettled", "cabs", ["settled", "departure"])
        self.db.add_index("requests_by_state", "requests",
                          ["state", "direction", "id"])
        self.db.add_index("messages_by_cab_time", "messages",
                          ["cab_id", "created", "id"])
        self.db.add_index("score_log_by_email", "score_log",
                          ["email", "created"])
        self.db.add_index("sessions_by_expiry", "sessions", ["expires"])
        self.db.add_index("blocks_by_blocked", "blocks", ["blocked"])
        # T35: never an app with nobody able to look after it; one statement,
        # so two servers starting at once add the first admin only once
        self._ensure_an_admin()

    # --- admins (T35) ----------------------------------------------------
    def _ensure_an_admin(self):
        """T35: the admin list is never empty. If it is (a new database, or
        one whose tables were emptied), `FIRST_ADMIN` goes back on it. One
        statement, so two servers doing this at once add it only once; the
        cheap read first, so the usual case writes nothing."""
        if self.db.one("SELECT 1 AS x FROM admins LIMIT 1") is not None:
            return
        with self.lock:
            self.db.execute(
                "INSERT INTO admins(email,added_by,created) SELECT ?,NULL,? "
                "WHERE NOT EXISTS (SELECT 1 FROM admins)",
                (FIRST_ADMIN, self.clock()))
            self.db.commit()

    def is_admin(self, email):
        self._ensure_an_admin()
        return bool(email) and self.db.one(
            "SELECT 1 AS x FROM admins WHERE email=?", (email,)) is not None

    def _need_admin(self, email):
        if not self.is_admin(email):
            raise NotAdmin("only an admin can do that")

    def admins(self, by):
        """Everyone who is an admin, oldest first, with their name if they
        have signed in."""
        self._need_admin(by)
        return [{"email": r["email"], "name": r["name"],
                 "added_by": r["added_by"], "added": r["created"]}
                for r in self.db.query(
                    "SELECT a.email, a.added_by, a.created, u.name FROM admins a "
                    "LEFT JOIN users u ON u.email=a.email "
                    "ORDER BY a.created, a.email")]

    def add_admin(self, by, email):
        """An admin makes another IITGN account an admin; adding one who
        already is changes nothing."""
        self._need_admin(by)
        if not isinstance(email, str) or len(email) > 120:
            raise Error("give an IITGN email address")
        email = email.strip().lower()
        if not IITGN_EMAIL.fullmatch(email):
            raise Error("only an @iitgn.ac.in address can be an admin")
        with self.lock:
            if not self.is_admin(email):
                self.db.execute(
                    "INSERT INTO admins(email,added_by,created) VALUES(?,?,?)",
                    (email, by, self.clock()))
                self.db.commit()
        return self.admins(by)

    def remove_admin(self, by, email):
        """An admin removes an admin, themselves included, but never the
        last one: someone must always be able to add admins back."""
        self._need_admin(by)
        email = (email or "").strip().lower() if isinstance(email, str) else ""
        with self.lock:
            if not self.is_admin(email):
                raise Error("that address is not an admin")
            left = self.db.one("SELECT COUNT(*) AS n FROM admins")["n"]
            if left <= 1:
                raise Error("there must always be at least one admin")
            self.db.execute("DELETE FROM admins WHERE email=?", (email,))
            self.db.commit()
        return self.admins(by) if self.is_admin(by) else []

    def admin_users(self, by, limit=None, after=None):
        """Every account, by email, a page at a time (T27): name, stored
        credibility, whether an admin, and how many rides they booked and
        rode. Never a phone number or relay handle (T10)."""
        self._need_admin(by)
        n = page_size(limit, ADMIN_PAGE, ADMIN_PAGE_MAX)
        after = after if isinstance(after, str) else ""
        rows = self.db.query(
            "SELECT u.email, u.name, u.score, u.gender, "
            "(SELECT COUNT(*) FROM requests q WHERE q.email=u.email) AS booked, "
            "(SELECT COUNT(*) FROM requests q WHERE q.email=u.email "
            " AND q.rode=1) AS rode, "
            "(SELECT COUNT(*) FROM admins a WHERE a.email=u.email) AS admin "
            "FROM users u WHERE u.email>? ORDER BY u.email LIMIT ?",
            (after, n + 1))
        page = rows[:n]
        return {"users": [{"email": r["email"], "name": r["name"],
                           "score": round(r["score"], 1),
                           "gender": r["gender"], "booked": r["booked"],
                           "rode": r["rode"], "admin": bool(r["admin"])}
                          for r in page],
                "next": page[-1]["email"] if len(rows) > n else None,
                "total": self.db.one("SELECT COUNT(*) AS n FROM users")["n"]}

    def admin_rides(self, by, limit=None, before=None):
        """Every ride anyone has booked, newest first, a page at a time
        (T27): who, where, when, its state and its cab."""
        self._need_admin(by)
        n = page_size(limit, ADMIN_PAGE, ADMIN_PAGE_MAX)
        before = whole_number(before, "before") if before not in (None, "") \
            else None
        rows = self.db.query(
            "SELECT q.id, q.email, u.name, q.destination, q.direction, "
            "q.vehicle, q.party, q.state, q.cab_id, q.rode, q.checked_in, "
            "q.created, COALESCE(c.departure, (SELECT MIN(s.departure) FROM "
            "request_slots s WHERE s.request_id=q.id)) AS departure "
            "FROM requests q LEFT JOIN cabs c ON c.id=q.cab_id "
            "LEFT JOIN users u ON u.email=q.email "
            # no bare `? IS NULL`: PostgreSQL cannot tell that parameter's type
            + ("WHERE q.id<? " if before is not None else "")
            + "ORDER BY q.id DESC LIMIT ?",
            ((before,) if before is not None else ()) + (n + 1,))
        page = rows[:n]
        return {"rides": [{"id": r["id"], "email": r["email"],
                           "name": r["name"],
                           "destination": r["destination"],
                           "place": places.PLACES.get(r["destination"],
                                                      r["destination"]),
                           "direction": r["direction"],
                           "vehicle": r["vehicle"], "party": r["party"],
                           "state": r["state"], "cab": r["cab_id"],
                           "rode": bool(r["rode"]),
                           "checked_in": r["checked_in"] is not None,
                           "departure": r["departure"],
                           "booked": r["created"]} for r in page],
                "next": page[-1]["id"] if len(rows) > n else None,
                "total": self.db.one("SELECT COUNT(*) AS n FROM requests")["n"]}

    ADMIN_HISTORY_MAX = 200           # rides and score lines in one history

    def admin_user_history(self, by, email):
        """T35: one student's whole story, for an admin. Every ride they
        booked, newest first: where, when, what happened (rode, checked in,
        cancelled, waiting), who else was in that cab, and the credibility
        changes that ride caused. Then the changes tied to no ride (old
        mistakes fading, or entries from before rides were recorded).
        Never a phone number or relay handle (T10)."""
        self._need_admin(by)
        if not isinstance(email, str):
            raise Error("give an email address")
        u = self.db.one("SELECT email, name, score, gender FROM users "
                        "WHERE email=?", (email.strip().lower(),))
        if u is None:
            raise Error("no such user")
        email = u["email"]
        rows = self.db.query(
            "SELECT q.*, COALESCE(c.departure, (SELECT MIN(s.departure) FROM "
            "request_slots s WHERE s.request_id=q.id)) AS leaves "
            "FROM requests q LEFT JOIN cabs c ON c.id=q.cab_id "
            "WHERE q.email=? ORDER BY q.id DESC LIMIT ?",
            (email, self.ADMIN_HISTORY_MAX))
        log = self.db.query(
            "SELECT reason, change, destination, created, request_id "
            "FROM score_log WHERE email=? ORDER BY created DESC, id DESC "
            "LIMIT ?", (email, self.ADMIN_HISTORY_MAX))
        by_ride = {}
        for r in log:
            by_ride.setdefault(r["request_id"], []).append(
                {"reason": r["reason"], "change": round(r["change"], 1),
                 "at": r["created"]})
        rides = []
        for r in rows:
            cab = r["cab_id"] or r["last_cab_id"]
            partners = [] if cab is None else [
                {"email": p["email"], "name": p["name"], "state": p["state"],
                 "rode": bool(p["rode"]),
                 "checked_in": p["checked_in"] is not None}
                for p in self.db.query(
                    "SELECT q.email, u.name, q.state, q.rode, q.checked_in "
                    "FROM requests q LEFT JOIN users u ON u.email=q.email "
                    "WHERE (q.cab_id=? OR q.last_cab_id=?) AND q.email<>? "
                    "ORDER BY q.id", (cab, cab, email))]
            reported, reported_by = self._reports_in(cab, email, partners)
            rides.append({
                "id": r["id"], "destination": r["destination"],
                "place": places.PLACES.get(r["destination"], r["destination"]),
                "direction": r["direction"], "vehicle": r["vehicle"],
                "party": r["party"], "state": r["state"], "cab": cab,
                "departure": r["leaves"], "booked": r["created"],
                "rode": bool(r["rode"]),
                "checked_in": r["checked_in"] is not None,
                "partners": partners,
                "reported": reported, "reported_by": reported_by,
                "score_changes": by_ride.get(r["id"], [])})
        count = lambda where: self.db.one(          # noqa: E731
            "SELECT COUNT(*) AS n FROM requests WHERE email=? AND " + where,
            (email,))["n"]
        logged = lambda reason: self.db.one(        # noqa: E731
            "SELECT COUNT(*) AS n FROM score_log WHERE email=? AND reason=?",
            (email, reason))["n"]
        blocks = lambda col, other: [               # noqa: E731
            {"email": b["other"], "name": b["name"], "at": b["created"]}
            for b in self.db.query(
                f"SELECT b.{other} AS other, b.created, u.name FROM blocks b "
                f"LEFT JOIN users u ON u.email=b.{other} WHERE b.{col}=? "
                "ORDER BY b.created DESC", (email,))]
        return {
            "user": {"email": email, "name": u["name"],
                     "score": round(u["score"], 1), "gender": u["gender"],
                     "admin": self.is_admin(email)},
            "totals": {"booked": count("1=1"), "rode": count("rode=1"),
                       "cancelled": count("state='cancelled'"),
                       "no_shows": logged("no_show")},
            "activity": {"checked_in": count("checked_in IS NOT NULL"),
                         "late_cancels": logged("late_cancel"),
                         "reports_made": sum(len(x["reported"]) for x in rides),
                         "reports_received": sum(len(x["reported_by"])
                                                 for x in rides)},
            "blocked": blocks("blocker", "blocked"),      # they never ride with
            "blocked_by": blocks("blocked", "blocker"),   # who never rides with them
            "rides": rides,
            "other_changes": by_ride.get(None, [])}

    def _reports_in(self, cab, email, partners):
        """T35: in one cab, whom this student reported as a no-show and who
        reported them, as emails. Reports are kept by relay handle, which
        is per cab (T10, #89), so each member's handle in that cab is worked
        out to name them; the handles themselves are never returned."""
        if cab is None:
            return [], []
        who = {self._handle(m, cab): m
               for m in [email] + [p["email"] for p in partners]}
        mine = self._handle(email, cab)
        reported, reported_by = [], []
        for rep in self.db.query(
                "SELECT reporter, reporter_email, accused FROM reports "
                "WHERE cab_id=?", (cab,)):
            reporter = rep["reporter_email"] or who.get(rep["reporter"])
            if reporter == email and rep["accused"] in who:
                reported.append(who[rep["accused"]])
            elif rep["accused"] == mine and reporter:
                reported_by.append(reporter)
        return reported, reported_by

    # --- users -------------------------------------------------------
    def sign_in(self, token, verifier=None):
        """Only a verified IITGN Google identity gets in (T1). The name always
        comes from Google, refreshed on every sign-in (T14)."""
        who = auth.verify_token(token, verifier)
        email = who["email"]
        name = who["name"] or email.split("@")[0]
        with self.lock:
            # insert-if-missing in one statement: a check then an insert lets
            # two sign-ins at once (two connections, two server instances)
            # both find no row and the second insert fail
            self.db.execute(
                ("INSERT OR IGNORE INTO users(email,name,phone,score,handle) "
                 "VALUES(?,?,?,?,?)") if self.db.engine == "sqlite" else
                ("INSERT INTO users(email,name,phone,score,handle) "
                 "VALUES(?,?,?,?,?) ON CONFLICT (email) DO NOTHING"),
                (email, name, "0000000000", credibility.START, new_handle()))
            self.db.execute("UPDATE users SET name=? WHERE email=?",
                            (name, email))
            self.db.commit()
        return email

    def _user(self, email):
        row = self.db.one("SELECT * FROM users WHERE email=?", (email,))
        if row is None:
            raise Error("no session: sign in with a verified IITGN account")
        return row

    def _handle(self, email, cab_id=None):
        """This rider's relay handle in one cab (T10, issue #89).

        Each cab gets its own handle, worked out from a random secret kept
        on the account (never shown) and the cab's id. One handle for every
        ride meant that once a co-rider had seen your name beside it at a
        reveal, they knew you in every later ride long before its reveal
        (T9). Handles from two cabs cannot be linked without the secret.

        With no `cab_id`, the cab of this student's latest ride; with none
        at all, a handle that belongs to no cab."""
        if cab_id is None:
            row = self.db.one(
                "SELECT cab_id FROM requests WHERE email=? AND cab_id IS NOT "
                "NULL ORDER BY CASE WHEN state='grouped' THEN 0 ELSE 1 END, "
                "id DESC LIMIT 1", (email,))
            cab_id = row["cab_id"] if row else None
        tag = "account" if cab_id is None else f"cab:{cab_id}"
        digest = hmac.new(self._handle_secret(email).encode(), tag.encode(),
                          hashlib.sha256).hexdigest()[:10]
        return f"relay-{digest}@share.iitgn"

    def _handle_secret(self, email):
        """The account's handle secret, minting one if the row predates it.
        Only ever used as a key for `_handle`; never sent anywhere."""
        row = self._user(email)
        handle = row["handle"] if "handle" in row.keys() else None
        if not handle:
            handle = new_handle()
            with self.lock:
                self.db.execute("UPDATE users SET handle=? WHERE email=?",
                                (handle, email))
                self.db.commit()
        return handle

    def profile(self, email):
        # the credibility block first: it lets old mistakes fade (T21), and
        # the score shown beside it must be the one after that, not before
        cred = self.credibility(email)
        u = self._user(email)
        return {"email": u["email"], "name": u["name"], "score": cred["score"],
                "gender": u["gender"], "credibility": cred,
                "admin": self.is_admin(email)}          # T35: shows Admin

    GENDERS = ("woman", "man", "non_binary")

    def set_gender(self, email, gender):
        """Optional, self-described (#55). None removes it. A co-rider sees it
        only alongside the name, after the reveal (T9)."""
        if gender is not None and (not isinstance(gender, str)
                                   or gender not in self.GENDERS):
            raise Error("choose woman, man, non-binary, or prefer not to say")
        self._user(email)
        with self.lock:
            self.db.execute("UPDATE users SET gender=? WHERE email=?",
                            (gender, email))
            self.db.commit()
        return self.profile(email)

    # --- how a score was worked out (#54) -------------------------------
    HISTORY_SHOWN = 20

    def _note(self, email, reason, change, destination, rid=None):
        """One line of a student's score history; `rid` is the ride it was
        for, when there is one (T35's history shows it under that ride)."""
        self.db.execute(
            "INSERT INTO score_log(email,reason,change,destination,created,"
            "request_id) VALUES(?,?,?,?,?,?)",
            (email, reason, change, destination, self.clock(), rid))

    def _set_score(self, email, new, reason, destination, rid=None):
        """The one way a score changes: write it and record why. The change
        recorded is what was applied, so a reward at the maximum shows as 0
        and the start plus every recorded change is always the score."""
        old = self.score(email)
        self.db.execute("UPDATE users SET score=? WHERE email=?", (new, email))
        self._note(email, reason, new - old, destination, rid)

    def credibility(self, email):
        """The rule, the counts and the recent history behind a score.

        Only this student's own events, each with a reason, the change and
        the destination - never anyone else's name, handle or address."""
        score = self.score(email)         # fades first, which may add a row
        # counted by the database and only the shown rows read, since the
        # log only grows (docs/scale-review.md)
        totals = {r["reason"]: (r["n"], r["total"]) for r in self.db.query(
            "SELECT reason, COUNT(*) AS n, SUM(change) AS total FROM score_log "
            "WHERE email=? GROUP BY reason", (email,))}
        rows = self.db.query(
            "SELECT reason, change, destination, created FROM score_log "
            "WHERE email=? ORDER BY created DESC, id DESC LIMIT ?",
            (email, self.HISTORY_SHOWN))
        count = lambda reason: totals.get(reason, (0, 0))[0]   # noqa: E731
        return {
            "score": score,
            "rides": count("rode"),
            "faded": totals.get("fading", (0, 0))[1] or 0,
            "late_cancels": count("late_cancel"),
            "no_shows": count("no_show"),
            "rule": {"start": credibility.START, "min": credibility.LOW,
                     "max": credibility.HIGH,
                     "late_cancel": credibility.LATE_CANCEL_PENALTY,
                     "no_show": credibility.NO_SHOW_PENALTY,
                     "rode": credibility.RODE_REWARD},
            "fade_half_life_days": credibility.FADE_HALF_LIFE_DAYS,
            "history": [{"reason": r["reason"], "change": r["change"],
                         "destination": r["destination"], "at": r["created"]}
                        for r in rows[:self.HISTORY_SHOWN]],
        }

    # --- sessions (#33): in the database, so they survive a restart or a
    # redeploy and work across more than one server instance, and they expire
    def start_session(self, email):
        self._user(email)
        token = secrets.token_urlsafe(24)
        with self.lock:
            self.db.execute("DELETE FROM sessions WHERE expires <= ?",
                            (self.clock(),))
            self.db.execute(
                "INSERT INTO sessions(token,email,expires) VALUES(?,?,?)",
                (token, email, self.clock() + SESSION_LIFE))
        return token

    def session_email(self, token):
        """The signed-in email for this token, or None if unknown or expired."""
        if not token:
            return None
        row = self.db.one("SELECT email, expires FROM sessions WHERE token=?",
                          (token,))
        if row is None or row["expires"] <= self.clock():
            return None
        return row["email"]

    def end_session(self, token):
        with self.lock:
            self.db.execute("DELETE FROM sessions WHERE token=?", (token,))

    def score(self, email):
        self._fade(email)
        return self._user(email)["score"]

    def _fade(self, email):
        """Let old mistakes fade (T21), in whole points, recorded like any
        other change so the history still adds up to the score."""
        now_score = self._user(email)["score"]
        if now_score >= credibility.START:
            return
        # Measured from the last real change, not the last row: a free
        # cancel writes a 0-point row, and fading writes its own rows, so
        # timing from any row restarted the clock - a rider who kept using
        # the app never recovered, while one who stayed away did. The gap
        # halves from the score that change left, minus what has already
        # faded back since, so whole-point rounding is not lost each time.
        last = self.db.one(
            "SELECT MAX(created) AS t FROM score_log WHERE email=? "
            "AND reason<>'fading' AND change<>0", (email,))
        if last is None or last["t"] is None:
            return
        back = self.db.one(
            "SELECT COALESCE(SUM(change), 0) AS n FROM score_log WHERE "
            "email=? AND reason='fading' AND created>=?",
            (email, last["t"]))["n"]
        target = credibility.faded(now_score - back,
                                   self.clock() - last["t"])
        gain = int(target - now_score)
        if credibility.START - target < 1:      # the last part of a point
            gain = credibility.START - now_score
        if gain < 1:
            return
        with self.lock:
            if self._user(email)["score"] != now_score:
                return                       # someone else just changed it
            self.db.execute("UPDATE users SET score=? WHERE email=?",
                            (now_score + gain, email))
            self._note(email, "fading", gain, None)

    # --- posting -----------------------------------------------------
    def post_request(self, email, destination, direction, slots,
                     handbags=None, suitcases=None, party=1, vehicle="cab",
                     quote=None, place_note=None):
        """A trip with one or more departure slots (T2), its luggage (T3), its
        vehicle and how many people travel on it (T22)."""
        self._user(email)
        self.regroup_due()
        (slots, handbags, suitcases, party, vehicle, note,
         quote) = self._checked_trip(destination, direction, slots, handbags,
                                     suitcases, party, vehicle, quote,
                                     place_note)
        with self.lock:
            self._refuse_busy_times(email, slots)
            rid = self._insert_and_place(email, destination, direction,
                                         slots, handbags, suitcases,
                                         party, vehicle)
            if quote is not None:
                self.db.execute("UPDATE requests SET quote=? WHERE id=?",
                                (quote, rid))
            self._set_note(rid, note)
            return rid

    def edit_request(self, email, rid, destination, direction, slots,
                     handbags=None, suitcases=None, party=1, vehicle="cab",
                     quote=None, place_note=None):
        """T36: change a trip while nobody is riding with you yet, until
        `EDIT_BEFORE` (5 minutes) before its earliest time. Every field is
        checked as when posting; editing is not a new booking, so the
        booking limits (T5) do not count it. The edited trip is placed
        again, so it may be grouped at once."""
        self._user(email)
        self.regroup_due()
        (slots, handbags, suitcases, party, vehicle, note,
         quote) = self._checked_trip(destination, direction, slots, handbags,
                                     suitcases, party, vehicle, quote,
                                     place_note)
        with self.lock:
            row = self._own(email, rid)                       # T12
            if row["state"] == "grouped":
                raise Error("someone is already riding with you, so this trip "
                            "can't be edited; cancel it and post a new one")
            if row["state"] != "waiting":
                raise Error("that trip is cancelled")
            offered = self._offered(rid)
            if offered and self.clock() > min(offered) - EDIT_BEFORE:
                raise Error("a trip can be edited until 5 minutes before it "
                            "leaves")
            others = self._busy_times(email) - set(offered)
            if others & set(slots):
                raise Error("you already have a trip at that time; cancel it "
                            "or pick another time")
            self.db.execute(
                "UPDATE requests SET destination=?, direction=?, handbags=?, "
                "suitcases=?, party=?, vehicle=?, quote=?, place_note=NULL "
                "WHERE id=?", (destination, direction, handbags, suitcases,
                               party, vehicle, quote, rid))
            self.db.execute("DELETE FROM request_slots WHERE request_id=?",
                            (rid,))
            for s in slots:
                self.db.execute(
                    "INSERT INTO request_slots(request_id,departure) "
                    "VALUES(?,?)", (rid, s))
            self._set_note(rid, note)
            self._place(rid)
            self.db.commit()
            self._touch([email], feed=True)
            return self._row(rid)["state"]

    def _checked_trip(self, destination, direction, slots, handbags,
                      suitcases, party, vehicle, quote, place_note):
        """Every check a trip's fields get, posting or editing (T2, T3, T22,
        T28, T30, #22); returns them cleaned."""
        if destination == places.CAMPUS or destination not in places.PLACES:
            raise Error(f"unknown destination: {destination}")
        if direction not in DIRECTIONS:
            raise Error(f"unknown direction: {direction}")
        if handbags is None or suitcases is None:
            raise Error("say how many suitcases and handbags you are carrying")
        party, vehicle = trip_shape(party, vehicle)
        handbags, suitcases = luggage_counts(handbags, suitcases, vehicle)
        note = clean_place_note(place_note)
        try:
            slots = sorted({float(s) for s in (slots or [])})
        except (TypeError, ValueError):
            raise Error("each slot must be a time")
        if not slots:
            raise Error("offer at least one departure slot")
        if len(slots) > MAX_SLOTS:          # every slot is a row (T28)
            raise Error(f"offer at most {MAX_SLOTS} times on one trip")
        # NaN and infinity must be refused before the future-check, because
        # every comparison against NaN is False - so `s <= now` would let it
        # through, and the database then rejects it as NULL, which surfaces as
        # a crash rather than a refusal. Infinity would create a trip that can
        # never reach its reveal time (issue #22).
        if any(not math.isfinite(s) for s in slots):
            raise Error("each slot must be a real time")
        if any(s <= self.clock() for s in slots):
            raise Error("every slot must be in the future")
        if any(s > self.clock() + MAX_AHEAD for s in slots):
            raise Error("a slot cannot be more than 30 days ahead")
        quote = self._check_quote(quote, destination, vehicle)
        return slots, handbags, suitcases, party, vehicle, note, quote

    def _set_note(self, rid, note):
        """Store where exactly (#56). Caller holds the lock."""
        if note:
            self.db.execute("UPDATE requests SET place_note=? WHERE id=?",
                            (note, rid))
            # the log of places people want that are not stops yet: the
            # text and the stop picked, never who wrote it (T33)
            self.db.execute(
                "INSERT INTO other_places(note, stop, created) VALUES(?,?,?)",
                (note, self._row(rid)["destination"], self.clock()))
            self.db.commit()

    def ride_map(self, email, direction=None):
        """A pin for every listed stop, with how many rides this student
        could join stop there (T33): the same rides as the feed (T24), so a
        ride with someone who blocked them is not counted (T25), and like the
        feed only counts, never who (T9). Campus comes first, unpinned."""
        rides = self.browse(email, direction)
        pins = {p: {"rides": 0, "seats_free": 0, "next": None}
                for p in places.PLACES if p != places.CAMPUS}
        for r in rides:
            for stop in {s["place"] for s in r["stops"]} | set(r["passes"]):
                pin = pins.get(stop)
                if pin is None:
                    continue
                pin["rides"] += 1
                pin["seats_free"] += r["seats_free"]
                if pin["next"] is None or r["departure"] < pin["next"]:
                    pin["next"] = r["departure"]
        campus = places.COORDS[places.CAMPUS]
        return {"campus": {"id": places.CAMPUS,
                           "name": places.PLACES[places.CAMPUS],
                           "lat": campus[0], "lng": campus[1]},
                "stops": [{"id": p, "name": places.PLACES[p],
                           "parent": places.PARENT.get(p),
                           "lat": places.COORDS[p][0],
                           "lng": places.COORDS[p][1], **pin}
                          for p, pin in pins.items()]}

    def other_places_report(self, days=7, top=20):
        """The places written under "Not on the list?" in the last `days`,
        most asked first: each with how many times, and the stop most often
        picked as nearest. The weekly list of stops to consider adding
        (T33, `tools/other_places.py`). No email is kept, so none is shown."""
        since = self.clock() - days * 24 * 60 * 60
        tally = {}
        for r in self.db.query("SELECT note, stop FROM other_places "
                               "WHERE created >= ?", (since,)):
            key = " ".join(r["note"].lower().replace(",", " ").split())
            entry = tally.setdefault(key, {"place": r["note"], "times": 0,
                                           "stops": {}})
            entry["times"] += 1
            entry["stops"][r["stop"]] = entry["stops"].get(r["stop"], 0) + 1
        out = sorted(tally.values(), key=lambda e: (-e["times"], e["place"]))
        return [{"place": e["place"], "times": e["times"],
                 "nearest_stop": max(e["stops"], key=e["stops"].get)}
                for e in out[:top]]

    def _busy_times(self, email):
        """Departure times this student already holds on a live trip: the cab's
        time once grouped, every offered time while waiting."""
        # two queries, however many trips the student has had; only times
        # still ahead, since only those are ever compared against
        now = self.clock()
        return {r["departure"] for r in self.db.query(
            "SELECT c.departure FROM requests q JOIN cabs c ON c.id=q.cab_id "
            "WHERE q.email=? AND q.state='grouped' AND c.departure>?",
            (email, now))} | {
            r["departure"] for r in self.db.query(
                "SELECT s.departure FROM requests q JOIN request_slots s "
                "ON s.request_id=q.id WHERE q.email=? AND q.state='waiting' "
                "AND s.departure>?", (email, now))}

    def _refuse_busy_times(self, email, slots):
        """T5: one student is never in two groups at once. Two of their trips
        offering the same time could be grouped together - one person in two
        seats, earning the T17 reward twice for one ride - or into two cabs
        leaving at the same moment, so a time they already hold is refused.
        (T5 amended: trips at different times, even a minute apart, are
        allowed; `BOOKING_LIMITS` caps how many a student books instead.)"""
        busy = self._busy_times(email)
        if busy & set(slots):
            raise Error("you already have a trip at that time; cancel it "
                        "or pick another time")
        self._refuse_too_many_bookings(email)

    def _refuse_too_many_bookings(self, email):
        """T5: at most 5 rides booked in any 10 minutes and 10 in any hour.
        Every post or join counts, cancelled ones too, so posting and
        cancelling over and over cannot get round it."""
        now = self.clock()
        for window, most in BOOKING_LIMITS:
            booked = self.db.one(
                "SELECT COUNT(*) AS n FROM requests WHERE email=? AND created>?",
                (email, now - window))["n"]
            if booked >= most:
                span = f"{window // 60} minutes" if window < 3600 else "an hour"
                raise Error(f"you can book at most {most} rides in {span}; "
                            "try again a little later")

    def _insert_and_place(self, email, destination, direction, slots,
                          handbags, suitcases, party=1, vehicle="cab"):
        """Write a validated request and place it. Caller holds the lock."""
        rid = self.db.insert_returning_id(
            "INSERT INTO requests(email,destination,direction,handbags,"
            "suitcases,party,vehicle,created) VALUES(?,?,?,?,?,?,?,?)",
            (email, destination, direction, handbags, suitcases, party,
             vehicle, self.clock()))
        for s in slots:
            self.db.execute(
                "INSERT INTO request_slots(request_id,departure) VALUES(?,?)",
                (rid, s))
        self._place(rid)
        self.db.commit()
        self._touch([email], feed=True)        # a new ride in the feed (T31)
        return rid

    # --- reading the database as matcher objects ---------------------
    def _row(self, rid):
        row = self.db.one("SELECT * FROM requests WHERE id=?", (rid,))
        if row is None:
            raise Error("no such request")
        return row

    def _own(self, email, rid):
        row = self._row(rid)
        if row["email"] != email:
            raise NotYours("not your request")
        return row

    def _cab(self, cab_id):
        return self.db.one("SELECT * FROM cabs WHERE id=?", (cab_id,))

    def _offered(self, rid):
        return [r["departure"] for r in self.db.query(
            "SELECT departure FROM request_slots WHERE request_id=? "
            "ORDER BY departure", (rid,))]

    def _as_req(self, row):
        """A requests row as a `models.Request`."""
        return self._as_reqs([row])[0]

    CHUNK = 500                 # values per IN list; SQLite caps parameters

    def _in(self, sql, values, params=()):
        """Rows of `sql` for each of `values`, where `sql` has one `{}` for
        an IN list, read in chunks."""
        values = list(values)
        out = []
        for i in range(0, len(values), self.CHUNK):
            part = values[i:i + self.CHUNK]
            out.extend(self.db.query(
                sql.format(",".join("?" * len(part))),
                tuple(params) + tuple(part)))
        return out

    def _avoids(self, emails):
        """`_avoid` for many students at once: email -> everyone each must
        never share a cab with (T25), both ways."""
        out = {e: set() for e in emails}
        for r in self._in("SELECT blocker, blocked FROM blocks "
                          "WHERE blocker IN ({})", out):
            out[r["blocker"]].add(r["blocked"])
        for r in self._in("SELECT blocker, blocked FROM blocks "
                          "WHERE blocked IN ({})", out):
            out[r["blocked"]].add(r["blocker"])
        return out

    def _as_reqs(self, rows, scored=True):
        """Many requests rows as `models.Request`s, in a fixed number of
        queries rather than several per row (docs/scale-review.md).

        `scored=False` takes each owner's stored score without letting it
        fade first (T21): for reads that never look at the score, like the
        open times, so browsing writes nothing."""
        rows = list(rows)
        if not rows:
            return []
        # once grouped, only the group's slot counts; the others are released (T5)
        departs = {r["id"]: r["departure"] for r in self._in(
            "SELECT id, departure FROM cabs WHERE id IN ({})",
            {r["cab_id"] for r in rows if r["state"] == "grouped"})}
        offered = {}
        for r in self._in(
                "SELECT request_id, departure FROM request_slots "
                "WHERE request_id IN ({}) ORDER BY request_id, departure",
                [r["id"] for r in rows if r["state"] != "grouped"]):
            offered.setdefault(r["request_id"], []).append(r["departure"])
        emails = {r["email"] for r in rows}
        scores = {r["email"]: r["score"] for r in self._in(
            "SELECT email, score FROM users WHERE email IN ({})", emails)}
        if scored:
            for e, sc in scores.items():
                if sc < credibility.START:     # only these can fade (T21)
                    scores[e] = self.score(e)
        avoid = self._avoids(emails)
        return [models.Request(
            id=row["id"], email=row["email"], destination=row["destination"],
            direction=row["direction"],
            slots=tuple([departs[row["cab_id"]]] if row["state"] == "grouped"
                        else offered.get(row["id"], [])),
            handbags=row["handbags"], suitcases=row["suitcases"],
            state=row["state"], trip_id=row["cab_id"],
            accepted=bool(row["accepted"]), rode=bool(row["rode"]),
            notice=row["notice"], created=row["created"],
            avoid=frozenset(avoid[row["email"]]),
            score=scores[row["email"]],
            party=row["party"], vehicle=row["vehicle"]) for row in rows]

    # --- loading the domain objects -----------------------------------
    def student(self, email):
        row = self._user(email)
        return models.Student(email=row["email"], name=row["name"],
                              score=row["score"], handle=self._handle(email))

    def request(self, rid):
        return self._as_req(self._row(rid))

    def trip(self, trip_id):
        """A trip with its riders. `cabs` is the table's name; the domain
        calls it a trip."""
        row = self._cab(trip_id)
        if row is None:
            raise Error("no such trip")
        return models.Trip(id=row["id"], destination=row["destination"],
                           direction=row["direction"],
                           departure=row["departure"],
                           settled=bool(row["settled"]),
                           members=self._members(trip_id))

    def requests_of(self, email):
        return self._as_reqs(self.db.query(
            "SELECT * FROM requests WHERE email=? ORDER BY id DESC", (email,)))

    def _member_rows(self, cab_id):
        """(request id, email) for each member. `Req` carries no email, so the
        rules that need to credit or penalise a person read it here."""
        return [(r["id"], r["email"]) for r in self.db.query(
            "SELECT id,email FROM requests WHERE cab_id=? AND state='grouped' "
            "ORDER BY id", (cab_id,))]

    def _member_emails(self, cab_id):
        return [e for _, e in self._member_rows(cab_id)]

    def _members(self, cab_id, scored=True):
        return self._as_reqs(self.db.query(
            "SELECT * FROM requests WHERE cab_id=? AND state='grouped' "
            "ORDER BY id", (cab_id,)), scored)

    def _waiting(self, destination, direction, at=None, scored=True,
                 between=None):
        """Waiting requests in `direction`; to one place, or with `None` to
        any, since riders to stops on one route can share (T26).

        Only those that can still be matched: offering `at`, or without it
        any time still ahead (inside [lo, hi) with `between`). A request
        whose every time has passed can never be grouped again, and over a
        term there are thousands of them (docs/scale-review.md)."""
        where, params = ["state='waiting'", "direction=?"], [direction]
        if destination is not None:
            where.append("destination=?")
            params.append(destination)
        if at is not None:
            where.append("id IN (SELECT request_id FROM request_slots "
                         "WHERE departure=?)")
            params.append(at)
        else:
            when, more = self._ahead("departure", between)
            where.append("id IN (SELECT request_id FROM request_slots "
                         f"WHERE {when})")
            params += more
        return self._as_reqs(self.db.query(
            "SELECT * FROM requests WHERE " + " AND ".join(where)
            + " ORDER BY id", params), scored)

    def _ahead(self, column, between=None):
        """SQL for "`column` is still ahead", and inside [lo, hi) when
        `between` is given; with its parameters."""
        sql, params = f"{column}>?", [self.clock()]
        if between is not None:
            sql += f" AND {column}>=? AND {column}<?"
            params += list(between)
        return sql, params

    def _fixed(self, departure):
        """From REVEAL_BEFORE onwards a group never changes (T8)."""
        return departure - self.clock() <= REVEAL_BEFORE

    # --- grouping (callers hold the lock) -----------------------------
    def _seat(self, rid, cab_id, announce=True):
        # posting or joining a time already says "I am going then", so a
        # seat is accepted from the start (T9 amended: no Accept step)
        self.db.execute("UPDATE requests SET state='grouped', cab_id=?, "
                        "accepted=1, seated_at=? WHERE id=?",
                        (cab_id, self.clock(), rid))
        self._touch_cab(cab_id, feed=True)
        # T29: you have a ride; the others hear someone joined (never who)
        cab = self._cab(cab_id)
        where, at = self._where(cab_id), self._when(cab["departure"])
        mine = self._row(rid)["email"]
        self._notify(mine, "grouped", f"You’re in a ride to {where}",
                     f"Leaving at {at}. Say hello in the group chat.",
                     cab_id, rid, f"grouped:{rid}:{cab_id}")
        for other_rid, email in self._member_rows(cab_id) if announce else ():
            if email != mine:
                self._notify(email, "joined", f"Someone joined your {at} ride",
                             f"{self._member_count(cab_id)} going to {where} now.",
                             cab_id, other_rid, f"joined:{cab_id}:{rid}")

    def _member_count(self, cab_id):
        return sum(1 for _ in self._member_rows(cab_id))

    def _unseat(self, rid):
        """Back to waiting, offering again only the times the student has not
        since taken on another trip (T5). Once seated, a request's other
        times were released and the student may have posted another trip at
        one of them; offering it again would hold one time twice. The time
        it was seated at is always kept."""
        row = self._row(rid)
        self._touch_cab(row["cab_id"], feed=True)
        self._touch([row["email"]])
        seated = self._cab(row["cab_id"])["departure"] if row["cab_id"] else None
        # last_cab_id remembers the cab left, for an admin's history (T35)
        self.db.execute("UPDATE requests SET state='waiting', cab_id=NULL, "
                        "last_cab_id=COALESCE(cab_id, last_cab_id), "
                        "accepted=0 WHERE id=?", (rid,))
        taken = set()
        for r in self.db.query(
                "SELECT id, state, cab_id FROM requests WHERE email=? AND id<>? "
                "AND state IN ('waiting','grouped')", (row["email"], rid)):
            taken.update([self._cab(r["cab_id"])["departure"]]
                         if r["state"] == "grouped" else self._offered(r["id"]))
        for d in self._offered(rid):
            if d in taken and d != seated:
                self.db.execute("DELETE FROM request_slots WHERE request_id=? "
                                "AND departure=?", (rid, d))

    def _reroute(self, cab_id):
        """A cab goes as far as its farthest rider: keep its destination the
        members' final stop as riders join and leave (T26)."""
        stops = [r["destination"] for r in self.db.query(
            "SELECT destination FROM requests WHERE cab_id=? AND "
            "state='grouped'", (cab_id,))]
        if stops:
            self.db.execute("UPDATE cabs SET destination=? WHERE id=?",
                            (places.farthest(stops), cab_id))

    def _tell(self, rid, why):
        """Leave a notice on a rider whose group changed under them.

        `why` is what happened; if they were placed again straight away the
        notice says their group moved instead, since that is what they need
        to know. Shown on their trip until they dismiss it."""
        row = self._row(rid)
        if row["state"] == "grouped":
            why = "moved"
        self.db.execute("UPDATE requests SET notice=? WHERE id=?", (why, rid))
        text = {"moved": ("Your ride changed", "Check your new group and time."),
                "partner_left": ("You’re back to waiting",
                                 "Your co-rider cancelled. We’ll group you again."),
                "displaced": ("You’re back to waiting",
                              "We’ll group you again at one of your times."),
                # nobody cancelled: the final groups had no seat (#95, T20)
                "regrouped_out": ("Final groups are set",
                                  "The final groups at 15 minutes to go had no "
                                  "seat for you, so your trip is back to waiting.")}
        title, body = text.get(why, ("Your ride changed", "Open it to see what changed."))
        self._notify(row["email"], "changed", title, body,
                     row["cab_id"], rid, f"changed:{rid}:{why}:{row['cab_id']}")

    def dismiss_notice(self, email, rid):
        with self.lock:
            self._own(email, rid)
            self.db.execute("UPDATE requests SET notice=NULL WHERE id=?", (rid,))
            self.db.commit()

    def _joinable(self, email, direction, handbags, suitcases, party,
                  vehicle, destination=None, loaded=None):
        """Rides in `direction` this student could join right now (T4, T24,
        T26): each cab with room and each student waiting alone, until it
        leaves (T34), not this student's own, where this request fits beside
        them - people, luggage, vehicle and route (`matching.fits`).

        Returns (departure, members, stop) for each, cabs first; `stop` is
        `destination`, or with none the ride's own final stop. `loaded` is
        what `_candidates` read, so the feed reads it once, not per vehicle;
        its cabs and waiting riders are already in departure and id order."""
        now = self.clock()
        # Only a block made *against* this student closes a ride to them
        # here. Their own blocks never change what they see (issue #88):
        # otherwise blocking and unblocking someone and comparing the feed
        # shows exactly which ride is theirs. The seating rule still keeps
        # the two apart if they join (`_place`, T25).
        against = self._blocked_by(email)
        mine = self._blocked_set(email) - against
        cabs, waiting = loaded or self._candidates(direction)
        rides = []
        for d, members in cabs:
            if d > now and members \
                    and not any(m.email == email for m in members):
                rides.append((d, members))
        for r in waiting:
            if r.email != email:
                rides.extend((d, [r]) for d in r.slots
                             if d > now)
        out = []
        for d, members in rides:
            stop = destination or places.farthest(
                [m.destination for m in members])
            me = matching.Req(0, stop, direction, (), handbags, suitcases,
                              party=party, vehicle=vehicle, email=email,
                              avoid=against)      # never with a block (T25)
            seen = [dataclasses.replace(m, avoid=m.avoid - {email})
                    if m.email in mine else m for m in members]
            if matching.fits(seen + [me]):
                out.append((d, members, stop))
        return out

    def _candidates(self, direction, between=None):
        """Every cab still ahead in `direction`, with its members, and every
        rider waiting that way with a time still ahead, in a fixed number of
        queries: forty `open_slots` calls used to read every cab and waiting
        request each (docs/scale-review.md).

        With `between` = (lo, hi): the riders with a time in [lo, hi), and,
        at every time those riders offer, the cabs and the other riders
        too. Which ride a time belongs to depends only on who is going at
        that time, so each listed ride comes out exactly as with everything
        loaded (T27)."""
        now = self.clock()
        waiting = self._waiting(None, direction, scored=False,
                                between=between)
        where, params = self._ahead("departure", between)
        cabs = {c["id"]: c for c in self.db.query(
            f"SELECT id, departure FROM cabs WHERE {where} AND direction=?",
            params + [direction])}
        if between is not None:
            times = sorted({d for r in waiting for d in r.slots if d > now})
            for c in self._in("SELECT id, departure FROM cabs WHERE "
                              "direction=? AND departure IN ({})", times,
                              (direction,)):
                cabs[c["id"]] = c
            have = {r.id for r in waiting}
            more = {r["id"]: r for r in self._in(
                "SELECT * FROM requests WHERE state='waiting' AND "
                "direction=? AND id IN (SELECT request_id FROM request_slots "
                "WHERE departure IN ({}))", times, (direction,))
                if r["id"] not in have}
            waiting = sorted(waiting + self._as_reqs(more.values(),
                                                     scored=False),
                             key=lambda r: r.id)
        cabs = sorted(cabs.values(), key=lambda c: (c["departure"], c["id"]))
        members = {}
        # the score plays no part in who may join, so it is not faded here
        for m in self._as_reqs(self._in(
                "SELECT * FROM requests WHERE state='grouped' AND cab_id "
                "IN ({}) ORDER BY id", [c["id"] for c in cabs]), scored=False):
            members.setdefault(m.trip_id, []).append(m)
        return ([(c["departure"], members.get(c["id"], [])) for c in cabs],
                waiting)

    def open_slots(self, email, destination, direction,
                   handbags=0, suitcases=0, party=1, vehicle="cab"):
        """Departure times this student could join right now (T4).

        A time is open when someone else is already going that way at that
        time, to a stop on one route with this student's (T26) - either a cab
        with room, or a student still waiting for company - it is more than
        15 minutes away, and this student's luggage would still fit.

        Only counts are returned, and the ride's stops: never a name, handle
        or address, so browsing tells nobody who they would ride with (T9).
        Joining is just posting a request with that one time; the usual
        placing rules then seat them, so credibility ordering still applies
        (T7, T8).
        """
        self.regroup_due()
        self._user(email)
        if destination not in places.PLACES or destination == places.CAMPUS:
            raise Error(f"unknown destination: {destination}")
        if direction not in DIRECTIONS:
            raise Error(f"unknown direction: {direction}")
        party, vehicle = trip_shape(party, vehicle)
        handbags, suitcases = luggage_counts(handbags, suitcases, vehicle)
        cap = matching.VEHICLES[vehicle]
        found, cabs = {}, set()
        for d, members, _ in self._joinable(email, direction, handbags,
                                            suitcases, party, vehicle,
                                            destination):
            if len(members) > 1 or members[0].is_grouped:     # a cab
                cabs.add(d)
                found[d] = max(found.get(d, []), members, key=len)
            elif d not in cabs and d not in found:      # someone waiting alone
                found[d] = members
        out = []
        for d, members in sorted(found.items()):
            me = matching.Req(0, destination, direction, (), handbags,
                              suitcases, party=party, vehicle=vehicle)
            out.append({
                "departure": d,
                "riders": matching.people(members),      # people, not requests
                "vehicle": vehicle,
                "seats_left": cap["seats"] - matching.people(members) - party,
                "suitcases_left": cap["suitcases"]
                    - sum(m.suitcases for m in members) - suitcases,
                "handbags_left": cap["handbags"]
                    - sum(m.handbags for m in members) - handbags,
                # where the ride stops once you are in it, and your share
                "stops": self._stops(members + [me], direction, destination),
                "fare": self.trip_fare(members, me, direction)})
        return out

    def browse(self, email, direction=None, to=None):
        """Every ride this student could join right now, everywhere (T24).

        The front page's feed: each ride once, for each direction and
        vehicle, found by the same rules as `open_slots`, for one person
        with no luggage, soonest first. With `to`, only the rides that can
        take this student to that place: going there, passing it on the way,
        or going on from where the ride ends now (T26). `destination` is
        where the student would get off (or, coming back, get on): the
        ride's final stop, or `to`. Each ride carries its stops in order,
        its final stop and the share one more person would pay (T19). Like
        `open_slots`, only counts: how many are going and the room left,
        never who (T9). Times the student already holds on a live trip are
        left out, since joining them would be refused (T5).
        """
        self._feed_checks(email, direction, to)
        return self._feed(email, direction, to)

    def _feed_checks(self, email, direction, to):
        self.regroup_due()
        self._user(email)
        if direction is not None and direction not in DIRECTIONS:
            raise Error(f"unknown direction: {direction}")
        if to is not None and (to not in places.PLACES
                               or to == places.CAMPUS):
            raise Error(f"unknown destination: {to}")

    def _feed(self, email, direction, to, between=None):
        """`browse`'s rides; with `between` = (lo, hi), those leaving in
        [lo, hi)."""
        busy = self._busy_times(email)
        rides = []
        for way in ([direction] if direction else DIRECTIONS):
            loaded = self._candidates(way, between)
            for vehicle in matching.VEHICLES:
                found = {}
                for d, members, stop in self._joinable(email, way, 0, 0, 1,
                                                       vehicle, to, loaded):
                    final = places.farthest(
                        [m.destination for m in members] + [stop])
                    if not near_busy(busy, d) and (d, final) not in found:
                        found[(d, final)] = (members, stop)   # cabs first
                # one student waiting alone with several times is one ride
                # offering those times, not several rides (T24); a cab has
                # one time
                flexible = {}
                for (d, final), (members, stop) in sorted(found.items()):
                    waiting = len(members) == 1 and members[0].is_waiting
                    key = ((members[0].id, stop) if waiting
                           else ("cab", d, final))
                    if key in flexible:
                        flexible[key][1].append(d)
                    else:
                        flexible[key] = ((members, stop), [d])
                for (members, stop), times in flexible.values():
                    if between and not between[0] <= times[0] < between[1]:
                        continue          # another window's ride (T27)
                    ride = self._ride(way, vehicle, times[0], stop, members)
                    ride["times"] = times
                    rides.append(ride)
        rides.sort(key=self._ride_key)
        return rides

    FEED_PAGE = 50              # rides per page of the feed (T27)
    FEED_PAGE_MAX = 200
    FEED_WINDOW = 6 * 60 * 60   # seconds of departures a page first looks at

    @staticmethod
    def _ride_key(r):
        """Soonest first, then by place; direction, vehicle and final stop
        in the order the feed always listed them, so each ride has one place
        in the feed and a page can say where it stopped (T27)."""
        return (r["departure"], r["destination"],
                DIRECTIONS.index(r["direction"]),
                list(matching.VEHICLES).index(r["vehicle"]), r["final"])

    def browse_page(self, email, direction=None, to=None, limit=None,
                    after=None):
        """One page of `browse` (T27): at most `limit` rides (FEED_PAGE
        unless asked, never more than FEED_PAGE_MAX) after the cursor
        `after`, and `next`, the cursor for the following page, or None
        when this is the last.

        The cursor names the last ride shown, not a position, so a ride
        filling up or going between two pages never makes the feed skip or
        repeat one.

        Only as far ahead as the page needs is worked out: a window of
        departures from the cursor on, widened until it holds more than a
        page or reaches the last departure anyone holds. A ride's times
        depend only on the riders and cabs at those times, so the page is
        the same as cutting it from the whole feed."""
        limit = page_size(limit, self.FEED_PAGE, self.FEED_PAGE_MAX)
        mark = self._ride_mark(after) if after else None
        self._feed_checks(email, direction, to)
        last = max([r["t"] or 0 for r in self.db.query(
            "SELECT MAX(departure) AS t FROM cabs UNION ALL "
            "SELECT MAX(departure) AS t FROM request_slots")] + [0])
        lo = max(self.clock(), mark[0] if mark else 0)
        span = self.FEED_WINDOW
        while True:
            hi = lo + span
            rides = self._feed(email, direction, to, (lo, hi))
            if mark is not None:
                rides = [r for r in rides if self._ride_key(r) > mark]
            if len(rides) > limit or hi > last:
                break
            span *= 4
        page = rides[:limit]
        end = page[-1] if len(rides) > limit else None
        return {"rides": page,
                "next": (f"{end['departure']!r}~{end['destination']}"
                         f"~{end['direction']}~{end['vehicle']}~{end['final']}"
                         if end else None)}

    @classmethod
    def _ride_mark(cls, cursor):
        try:
            departure, place, way, vehicle, final = str(cursor).split("~")
            departure = float(departure)
            if not math.isfinite(departure):
                raise ValueError
            return cls._ride_key({"departure": departure, "destination": place,
                                  "direction": way, "vehicle": vehicle,
                                  "final": final})
        except ValueError:
            raise Error("that is not a page of the feed")

    def _passes(self, reqs, way):
        """Stops on the ride's road from campus to its final stop that no
        rider has picked, in the order the vehicle reaches them."""
        taken = {r.destination for r in reqs}
        final = places.farthest(list(taken))
        road = [p for p in places.path_from_campus(final)[1:-1] if p not in taken]
        return list(reversed(road)) if way == "to_campus" else road

    def _ride(self, way, vehicle, departure, stop, members):
        """One feed entry for joining `members` to `stop`: counts, the stops
        in order and your share, never who (T9, T24, T26)."""
        going = matching.people(members)
        cap = matching.VEHICLES[vehicle]
        me = matching.Req(0, stop, way, (), 0, 0, vehicle=vehicle)
        return {"destination": stop, "direction": way, "vehicle": vehicle,
                "departure": departure, "going": going,
                "seats": cap["seats"], "seats_free": cap["seats"] - going,
                "suitcases_free": cap["suitcases"]
                    - sum(m.suitcases for m in members),
                "handbags_free": cap["handbags"]
                    - sum(m.handbags for m in members),
                "final": places.farthest(
                    [m.destination for m in members] + [stop]),
                "stops": self._stops(members + [me], way, stop),
                # places on the road it drives that nobody has picked yet:
                # a student can join to get off (or on) at any of them (T26)
                "passes": self._passes(members + [me], way),
                # what you would pay joining alone: the last seat
                "fare": self.trip_fare(members, me, way)}

    def join_time(self, email, destination, direction, departure,
                  handbags=0, suitcases=0, party=1, vehicle="cab",
                  quote=None, place_note=None):
        """Join a time from `open_slots`, but only if it is still open.

        The list a student sees can be stale: between loading it and pressing
        Join, the person they would have joined may be grouped at another of
        their times. Posting anyway would leave them alone at that time while
        the page said they had joined someone. Checking and writing under one
        lock means the answer is either "you're in" or "that ride just filled".
        """
        self.regroup_due()
        try:
            departure = float(departure)
        except (TypeError, ValueError):
            raise Error("that is not a time")
        party, vehicle = trip_shape(party, vehicle)
        handbags, suitcases = luggage_counts(handbags, suitcases, vehicle)
        note = clean_place_note(place_note)
        with self.lock:
            still_open = {o["departure"] for o in self.open_slots(
                email, destination, direction, handbags, suitcases,
                party, vehicle)}
            if departure not in still_open:
                raise Error(self._why_not_open(email, destination, direction,
                                               departure, handbags,
                                               suitcases, party, vehicle))
            self._refuse_busy_times(email, [departure])
            quote = self._check_quote(quote, destination, vehicle)
            rid = self._insert_and_place(email, destination, direction,
                                         [departure], handbags, suitcases,
                                         party, vehicle)
            if quote is not None:
                self.db.execute("UPDATE requests SET quote=? WHERE id=?",
                                (quote, rid))
            self._set_note(rid, note)
            return rid

    def _why_not_open(self, email, destination, direction, departure,
                      handbags, suitcases, party, vehicle):
        """Why a time cannot be joined, in words that never say who (T9,
        T25): gone, too close to leaving, not on your route, or no room.
        A ride closed to you only by a block gets the same answer as one
        that is gone, so a refusal never hints where a blocked student is."""
        busy = self._busy_times(email)
        if departure in busy:
            return ("You already have a trip at that time. Open it in My trips, "
                    "or cancel it to join this one.")
        if departure <= self.clock():
            return "That ride has already left. Pick another time."
        others = [m for c in self.db.query(
                      "SELECT id FROM cabs WHERE direction=? AND departure=? "
                      "AND settled=0", (direction, departure))
                  for m in [self._members(c["id"])] if m
                  and not any(x.email == email for x in m)]
        others += [[w] for w in self._waiting(None, direction)
                   if w.email != email and departure in w.slots]
        against = self._blocked_by(email)     # never this student's own (#88)
        others = [m for m in others if not any(x.email in against for x in m)]
        if not others:
            return "Nobody is going at that time any more. Pick another time."
        me = matching.Req(0, destination, direction, (), handbags, suitcases,
                          party=party, vehicle=vehicle, email=email)
        on_route = [m for m in others if matching.on_one_route(m + [me])]
        if not on_route:
            return ("No ride at that time goes your way: it splits off before "
                    "your stop. Pick another time or post your own.")
        if not any(all(x.vehicle == vehicle for x in m) for m in on_route):
            return f"The ride at that time is not a {vehicle}."
        return ("Not enough room at that time for you"
                + (f" and {party - 1} more" if party > 1 else "")
                + (" with your luggage" if handbags or suitcases else "")
                + ". Pick another time.")

    def _place(self, rid):
        """Put a waiting request into a cab if the rules allow (T4-T8).

        For each offered slot, earliest first: join a cab with room; else take
        the place of a less reliable member, who is then placed again; else
        start a new cab with the most reliable waiting requests that fit.

        A time inside its last 15 minutes can still be booked until it
        leaves (T34), but its groups are fixed (T8, T20): a late rider takes
        only a free seat or rides with others still waiting, and nobody
        already seated is ever moved for them."""
        row = self._row(rid)
        if row["state"] != "waiting":
            return False
        me = self._as_req(row)
        mine = row["email"]
        for slot in me.slots:
            if slot <= self.clock():
                continue                      # already left
            frozen = self._fixed(slot)
            # never a trip this student is already in (T5); the posting check
            # stops this, but a displaced request is placed again from here.
            # Any cab that way at that time may pass this stop (T26); one
            # already going at least this far comes first, so a ride is
            # extended only when nothing else has room.
            trips = [self.trip(c["id"]) for c in self.db.query(
                "SELECT id FROM cabs WHERE direction=? AND departure=? "
                "ORDER BY id", (me.direction, slot))]
            trips = [t for t in trips if not t.has_student(mine)]
            trips.sort(key=lambda t: not places.on_route(me.destination,
                                                         t.destination))
            cabs = [t.id for t in trips]
            for trip in trips:
                if trip.members and trip.can_take(me):
                    self._seat(rid, trip.id)
                    self._reroute(trip.id)
                    return True
            for cab_id in [] if frozen else cabs:   # no swaps once fixed
                members = self._members(cab_id)
                if not members:
                    continue
                out = matching.weakest(members)
                rest = [m for m in members if m is not out]
                if me.score > out.score and matching.fits(rest + [me]):
                    self._unseat(out.id)
                    self._seat(rid, cab_id)
                    self._reroute(cab_id)
                    self._place(out.id)
                    self._tell(out.id, "displaced")
                    return True
            others, seen = [], {mine}
            for r in matching.by_credibility(
                    self._waiting(None, me.direction, slot)):
                email = self._row(r.id)["email"]
                if r.id != rid and slot in r.slots and email not in seen:
                    others.append(r)
                    seen.add(email)
            group = matching.fill(me, others)
            if len(group) >= 2:
                cab_id = self.db.insert_returning_id(
                    "INSERT INTO cabs(destination,direction,departure) "
                    "VALUES(?,?,?)", (places.farthest(
                        [r.destination for r in group]), me.direction, slot))
                for r in group:
                    # a new group: everyone is told they're in, not that
                    # someone joined them
                    self._seat(r.id, cab_id, announce=False)
                return True
        return False

    def _refill(self, cab_id):
        """A place came free: fill it from waiting requests, most reliable
        first (T11). A cab left with one rider is dissolved."""
        members = self._members(cab_id)
        if len(members) <= 1:
            for m in members:
                self._unseat(m.id)
            self.db.execute("DELETE FROM cabs WHERE id=?", (cab_id,))
            for m in members:
                self._place(m.id)
                self._tell(m.id, "partner_left")
            return
        self._reroute(cab_id)                 # the farthest rider may have left
        trip = self.trip(cab_id)
        for cand in matching.by_credibility(
                self._waiting(None, trip.direction, trip.departure)):
            if trip.can_take(cand):           # the one seating rule, on Trip
                self._seat(cand.id, cab_id)
                trip.members.append(cand)
                trip.destination = places.farthest(
                    [trip.destination, cand.destination])
        self._reroute(cab_id)

    # --- messages between the members of one cab (T16) ----------------
    MESSAGE_MAX = 500

    def send_message(self, email, rid, body):
        """Post a message to this rider's group.

        Senders appear as their relay handle, never their address. Because the
        handle carries no information about the account, members can coordinate
        a pickup before the reveal without learning who anyone is - which is
        what makes this safe to allow from the moment a group forms rather than
        only at T-15 (T9, T10, T16).
        """
        self._own(email, rid)
        if not isinstance(body, str) or not body.strip():
            raise Error("a message cannot be empty")
        body = body.strip()
        if len(body) > self.MESSAGE_MAX:
            raise Error(f"a message cannot be longer than {self.MESSAGE_MAX} characters")
        with self.lock:
            # read the seat under the lock: a cancel or regroup between a
            # check outside it and the insert sent the message to the cab
            # the rider had just left (#95)
            row = self._own(email, rid)
            if row["state"] != "grouped":
                raise Error("you are not in a group yet")
            self.db.execute(
                "INSERT INTO messages(cab_id,sender,body,created) VALUES(?,?,?,?)",
                (row["cab_id"], self._handle(email, row["cab_id"]), body, self.clock()))
            self._touch_cab(row["cab_id"])          # the chat, live (T31)
            # T29: the others hear it, by handle only, like the chat (T16)
            self._notify_cab(row["cab_id"], "message",
                             f"New message · {self._where(row['cab_id'])} ride",
                             f"{self._handle(email, row['cab_id']).split('@')[0]}: {body[:120]}",
                             but=email)
            self.db.commit()
        return "sent"

    def messages(self, email, rid):
        """Every message in this rider's group, oldest first.

        Only a member of the cab can read them (T12). Each message says whether
        the reader sent it, so the page can show it as theirs without the
        server ever naming an address.
        """
        return self.messages_page(email, rid, limit=None)["messages"]

    CHAT_PAGE = 50              # latest messages per page over HTTP (T27)
    CHAT_PAGE_MAX = 200

    def messages_page(self, email, rid, limit=CHAT_PAGE, before=None):
        """The latest `limit` messages of this rider's group (all of them
        with limit=None), oldest first, before the cursor `before`; `older`
        is the cursor for the page before these, or None (T27). Same rules
        as `messages`."""
        row = self._own(email, rid)
        if row["state"] != "grouped":
            return {"messages": [], "older": None}
        if limit is not None:
            limit = page_size(limit, self.CHAT_PAGE, self.CHAT_PAGE_MAX)
        where, params = "cab_id=?", [row["cab_id"]]
        if row["seated_at"] is not None:
            # only what was written while this rider was in the cab: a
            # newcomer, or a rider the final regroup moved into a reused
            # cab, never reads what was said to the riders before (#93)
            where += " AND created>=?"
            params.append(row["seated_at"])
        if before:
            try:
                at, mid = str(before).split("~")
                at, mid = float(at), int(mid)
                if not math.isfinite(at):
                    raise ValueError
            except ValueError:
                raise Error("that is not a page of this chat")
            where += " AND (created<? OR (created=? AND id<?))"
            params += [at, at, mid]
        sql = (f"SELECT id,sender,body,created FROM messages WHERE {where} "
               "ORDER BY created DESC, id DESC")
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit + 1)        # one more says there are older
        rows = self.db.query(sql, params)
        more = limit is not None and len(rows) > limit
        rows = list(reversed(rows[:limit] if more else rows))
        mine = self._handle(email, row["cab_id"])
        return {"messages": [{"id": m["id"], "from": m["sender"],
                              "mine": m["sender"] == mine,
                              "body": m["body"], "at": m["created"]}
                             for m in rows],
                "older": (f"{rows[0]['created']!r}~{rows[0]['id']}"
                          if more else None),
                "trip": row["cab_id"]}
    # --- after the ride: who turned up (T17) ---------------------------
    SETTLE_AFTER = 2 * 60 * 60        # seconds after departure

    def _after_departure(self, cab_id):
        return self.clock() >= self._cab(cab_id)["departure"]

    def _refuse_once_settled(self, cab_id):
        """Confirming and reporting end when the ride settles, two hours
        after departure (T17). Answering "confirmed" or "reported" after
        that, while changing nothing, misled the rider (#95). Caller holds
        the lock, so a settle cannot slip in between."""
        cab = self._cab(cab_id)
        if cab["settled"] or self.clock() >= cab["departure"] + self.SETTLE_AFTER:
            raise Error("this ride has been settled; it can no longer change")

    def confirm_ride(self, email, rid):
        """Say you took the ride. Only once the cab has left."""
        row = self._own(email, rid)
        if row["state"] != "grouped":
            raise Error("you are not in a group")
        if not self._after_departure(row["cab_id"]):
            raise Error("the cab has not left yet")
        with self.lock:
            self._refuse_once_settled(row["cab_id"])
            self.db.execute("UPDATE requests SET rode=1 WHERE id=?", (rid,))
            self.db.commit()
        return "confirmed"

    def check_in(self, email, rid, lat, lng):
        """GPS check-in at the pickup point (T18).

        Inside the window and within the radius, the rider is recorded as
        having turned up: it counts as confirming the ride (T17), and nobody
        can report them as a no-show afterwards.
        """
        row = self._own(email, rid)
        if row["state"] != "grouped":
            raise Error("you are not in a group")
        where = checkin.position(lat, lng)
        if where is None:
            raise Error("we could not read your location")
        cab = self._cab(row["cab_id"])
        now = self.clock()
        if now < cab["departure"] - checkin.OPENS_BEFORE:
            raise Error("check-in opens 10 minutes before departure")
        if now > cab["departure"] + checkin.CLOSES_AFTER:
            raise Error("check-in has closed for this ride")
        point = checkin.pickup(row["destination"], row["direction"])
        away = checkin.metres_from(point, *where)
        if away > checkin.radius_m():
            raise Error(f"you are {round(away)} m from the pickup point; "
                        f"check in within {round(checkin.radius_m())} m")
        with self.lock:
            if not self._row(rid)["checked_in"]:
                self.db.execute("UPDATE requests SET checked_in=?, rode=1 "
                                "WHERE id=?", (now, rid))
                done = sum(1 for r_, _ in self._member_rows(row["cab_id"])
                           if self._row(r_)["checked_in"])
                self._notify_cab(row["cab_id"], "checked_in",
                                 "A rider is at the pickup",
                                 f"{done} of {self._member_count(row['cab_id'])} "
                                 "checked in.", but=email,
                                 dedupe=f"checked_in:{rid}")
        return "checked in"

    def _checkin_card(self, row, cab):
        point = checkin.pickup(row["destination"], row["direction"])
        now = self.clock()
        return {"done": bool(row["checked_in"]),
                "opens": cab["departure"] - checkin.OPENS_BEFORE,
                "closes": cab["departure"] + checkin.CLOSES_AFTER,
                "open": (cab["departure"] - checkin.OPENS_BEFORE <= now
                         <= cab["departure"] + checkin.CLOSES_AFTER),
                "point": list(point), "radius_m": checkin.radius_m()}

    def report_no_show(self, email, rid, handle):
        """Report a co-rider, named by their relay handle, as not turning up.

        Reporting is by handle so a reporter never needs to know, or reveal, an
        address. A report alone does nothing: it only counts against someone who
        also never confirmed the ride themselves (see `settle`). That is
        deliberate - one rider should not be able to cost another points on
        their word alone.
        """
        row = self._own(email, rid)
        if row["state"] != "grouped":
            raise Error("you are not in a group")
        if not self._after_departure(row["cab_id"]):
            raise Error("the cab has not left yet")
        members = {self._handle(e, row["cab_id"]): e for e in self._member_emails(row["cab_id"])}
        if handle == self._handle(email, row["cab_id"]):
            raise Error("you cannot report yourself")
        if handle not in members:
            raise Error("that handle is not in your cab")
        theirs = self.db.one(
            "SELECT checked_in FROM requests WHERE cab_id=? AND email=? "
            "AND state='grouped'", (row["cab_id"], members[handle]))
        if theirs and theirs["checked_in"]:
            raise Error("they checked in at the pickup point")
        with self.lock:
            self._refuse_once_settled(row["cab_id"])
            self.db.execute(
                "INSERT OR IGNORE INTO reports(cab_id,reporter,accused,created,"
                "reporter_email) VALUES(?,?,?,?,?)" if self.db.engine == "sqlite"
                else "INSERT INTO reports(cab_id,reporter,accused,created,"
                "reporter_email) VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING",
                (row["cab_id"], self._handle(email, row["cab_id"]), handle,
                 self.clock(), email))
            self.db.commit()
        return "reported"

    def settle(self, cab_id):
        """Apply the outcome of one ride, once, two hours after departure (T17).

        A member loses points when they did not check in by GPS (T18) and
        enough co-riders reported them: two different reporters, or the one
        other rider in a cab of two. Tapping "I took this ride" no longer
        cancels reports - it cost nothing to tap, so a no-show who always
        tapped it could never lose points. Each reporter's reports count at
        most `REPORT_CAP` times in `REPORT_WINDOW`, so one student cannot
        drag down everyone they ride with. A member who confirmed or checked
        in, and was not penalised, earns `RODE_REWARD`.
        """
        # One transaction for the check and every write. The server is
        # threaded and every read of /requests settles due rides, so two
        # reads at once both found the ride unsettled and both applied it.
        with self.lock:
            cab = self._cab(cab_id)
            if cab["settled"]:
                return "already settled"
            if self.clock() < cab["departure"] + self.SETTLE_AFTER:
                raise Error("too early to settle this ride")
            members = self._member_rows(cab_id)
            need = min(credibility.REPORTS_NEEDED, len(members) - 1)
            reporters = {}                    # accused -> reporters that count
            for r in self.db.query(
                    "SELECT reporter, reporter_email, accused, created "
                    "FROM reports WHERE cab_id=?", (cab_id,)):
                if self._report_counts(r["reporter_email"] or r["reporter"],
                                       r["created"]):
                    reporters.setdefault(r["accused"], set()).add(r["reporter"])
            for rid_, email in members:
                row = self._row(rid_)
                handle = self._handle(email, cab_id)
                score = self.score(email)
                penalised = (not row["checked_in"] and need > 0
                             and len(reporters.get(handle, ())) >= need)
                if penalised:
                    new, why = credibility.after_no_show(score), "no_show"
                elif row["rode"] or row["checked_in"]:
                    new, why = credibility.after_rode(score), "rode"
                else:
                    continue
                self._set_score(email, new, why, row["destination"], rid_)
                change = round(new - score)
                self._notify(email, "settled", "Your ride is settled",
                             (f"{'+' if change >= 0 else ''}{change} credibility: "
                              + ("you were reported as not turning up." if why == "no_show"
                                 else "thanks for riding.")),
                             cab_id, rid_, f"settled:{rid_}")
            self.db.execute("UPDATE cabs SET settled=1 WHERE id=?", (cab_id,))
            self.db.commit()
            return "settled"

    # --- the final regroup at the freeze (T20) ---------------------------
    def regroup_due(self):
        """Regroup every departure that has reached its freeze, once.

        Called at the start of every read and write that shows or changes
        groups, like `settle_due`, so no scheduler is needed: the first
        request after a departure's freeze moment finds it due and runs it.
        """
        now = self.clock()
        due = set()
        for r in self.db.query(
                "SELECT direction, departure FROM cabs "
                "WHERE settled=0 AND departure > ? AND departure <= ?",
                (now, now + REVEAL_BEFORE)):
            due.add((r["direction"], r["departure"]))
        for r in self.db.query(
                "SELECT q.direction, s.departure "
                "FROM requests q JOIN request_slots s ON s.request_id = q.id "
                "WHERE q.state='waiting' AND s.departure > ? "
                "AND s.departure <= ?", (now, now + REVEAL_BEFORE)):
            due.add((r["direction"], r["departure"]))
        done = 0
        for key in sorted(due, key=lambda k: k[1]):
            done += self._regroup(*key)
        return done

    # every destination at one time and direction regroups together, since
    # riders to stops on one route can share (T26); the regroups table keeps
    # its destination column and records this marker in it
    EVERY_STOP = "*"

    def _regroup(self, direction, departure):
        destination = self.EVERY_STOP
        with self.lock:
            if self.db.one(
                    "SELECT 1 AS x FROM regroups WHERE destination=? AND "
                    "direction=? AND departure=?",
                    (destination, direction, departure)):
                return 0
            self.db.execute(
                "INSERT INTO regroups(destination, direction, departure) "
                "VALUES (?, ?, ?)", (destination, direction, departure))
            cab_ids = [r["id"] for r in self.db.query(
                "SELECT id FROM cabs WHERE direction=? "
                "AND departure=? ORDER BY id", (direction, departure))]
            seated = [m for c in cab_ids for m in self._members(c)]
            waiting = [w for w in self._waiting(None, direction, departure)
                       if departure in w.slots]
            # one student holds at most one seat at a time (T5)
            riders, seen = [], set()
            for r in seated + waiting:
                if r.email not in seen:
                    seen.add(r.email)
                    riders.append(r)
            # the cabs as they stand are a floor: the regroup never seats
            # fewer people than are seated already (issue #90)
            groups, unmatched = matching.regroup(
                riders, [[r for r in riders if r.trip_id == c and r.is_grouped]
                         for c in cab_ids])
            before = {m.id: c for c in cab_ids for m in self._members(c)}
            mates_before = {rid: {x for x, c in before.items() if c == cab}
                            for rid, cab in before.items()}
            # keep each cab (and its message thread) with the group that
            # shares most of its riders; new cabs only for new groups
            free = list(cab_ids)
            placed = {}
            for g in sorted(groups, key=len, reverse=True):
                ids = {r.id for r in g}
                best = max(free, key=lambda c: sum(before.get(i) == c
                                                   for i in ids),
                           default=None)
                if best is not None and any(before.get(i) == best for i in ids):
                    free.remove(best)
                    cab = best
                else:
                    cab = self.db.insert_returning_id(
                        "INSERT INTO cabs(destination,direction,departure) "
                        "VALUES(?,?,?)", (places.farthest(
                            [r.destination for r in g]), direction, departure))
                for i in ids:
                    placed[i] = cab
            for r in riders:
                cab = placed.get(r.id)
                if cab is None:
                    if r.id in before:
                        self._unseat(r.id)
                        self._tell(r.id, "regrouped_out")
                    continue
                if r.id in before:
                    # still riding at this time: acceptance carries over,
                    # it was for the time, never for the people (T4)
                    if cab != before[r.id]:
                        # a different cab, even one reusing an old id: its
                        # earlier messages were written to other people (#93)
                        self.db.execute("UPDATE requests SET cab_id=?, "
                                        "seated_at=? WHERE id=?",
                                        (cab, self.clock(), r.id))
                    mates = {i for i, c in placed.items() if c == cab}
                    if mates != mates_before[r.id]:
                        self.db.execute("UPDATE requests SET notice="
                                        "'regrouped' WHERE id=?", (r.id,))
                        self._notify(r.email, "changed", "Final groups are set",
                                     "Your co-riders changed at 15 minutes to go.",
                                     cab, r.id, f"regrouped:{r.id}:{cab}")
                else:
                    self._seat(r.id, cab)
            for cab in set(placed.values()):
                self._reroute(cab)
            return 1

    def _report_counts(self, reporter, created):
        """A report counts unless its reporter already made `REPORT_CAP`
        reports in the `REPORT_WINDOW` before it (T17). `reporter` is the
        reporter's email (their handle for reports made before #89)."""
        if created is None:                       # made before reports had times
            return True
        earlier = self.db.one(
            "SELECT COUNT(*) AS n FROM reports "
            "WHERE COALESCE(reporter_email, reporter)=? AND created<? "
            "AND created>=?", (reporter, created,
                               created - credibility.REPORT_WINDOW))["n"]
        return earlier < credibility.REPORT_CAP

    # --- one-time jobs ---------------------------------------------------
    # The team's go-live (12 Nov 2026): everything until now was testing, so
    # the live database starts clean. Runs once per database, recorded in
    # `maintenance`, so a restart or a later deploy never wipes again.
    CLEAN_START = "clean-start-2026-11-12"
    TRIP_TABLES = ("request_slots", "requests", "cabs", "messages", "reports",
                   "regroups", "notifications", "score_log")

    def clean_start_once(self):
        """Called by the running server only (main(), or the first request on
        Azure), never merely by opening a store, so tests and tools that
        open an old database keep its data."""
        if getattr(self, "_clean_checked", False):
            return False
        self._clean_checked = True
        return self._one_time(self.CLEAN_START, self._clean_start)

    def _one_time(self, name, job):
        with self.lock:
            if self.db.one("SELECT 1 AS x FROM maintenance WHERE name=?", (name,)):
                return False
            job()
            self.db.execute("INSERT INTO maintenance(name, done) VALUES (?, ?)",
                            (name, self.clock()))
        return True

    RESCALE = "credibility-start-100"

    def rescale_once(self):
        """Move every score to the new start of 100 (T21 amended), once per
        database: each score rises by the difference between the starts, at
        most to 100, so a student keeps the same distance below the start.
        Where the cap cut a score, the cut is recorded as "rescaled", so the
        start plus every recorded change is still the score."""
        return self._one_time(self.RESCALE, self._rescale)

    def _rescale(self):
        shift = credibility.START - credibility.PREVIOUS_START
        for u in self.db.query("SELECT email, score FROM users"):
            new = credibility.clamp(u["score"] + shift)
            logged = self.db.one(
                "SELECT COALESCE(SUM(change), 0) AS n FROM score_log "
                "WHERE email=?", (u["email"],))["n"]
            self.db.execute("UPDATE users SET score=? WHERE email=?",
                            (new, u["email"]))
            cut = new - (credibility.START + logged)
            if cut:
                self._note(u["email"], "rescaled", cut, None)

    def _clean_start(self):
        """Delete every trip, request, chat, report, notification and score
        change, and put every score back to the start; keep accounts,
        sessions, block lists, profile and notification settings, and the
        cached road distances."""
        counts = {t: self.db.one(f"SELECT COUNT(*) AS n FROM {t}")["n"]
                  for t in self.TRIP_TABLES}
        for table in self.TRIP_TABLES:
            self.db.execute(f"DELETE FROM {table}")
        self.db.execute("UPDATE users SET score=?", (credibility.START,))
        if any(counts.values()):
            print("clean start: removed " + ", ".join(
                f"{n} {t}" for t, n in counts.items() if n), file=sys.stderr, flush=True)

    # --- live updates (T31) --------------------------------------------
    # A change counter per student and one for the feed. A write bumps the
    # counters of everyone it affects once it has committed; the live
    # connection (GET /events) waits on them and tells the page what to
    # reload. In memory: one server process, as deployed; the page still
    # polls slowly in case its connection drops.
    def _bus(self):
        if not hasattr(self, "_bus_cv"):
            self._bus_cv = threading.Condition()
            self._bus_ver, self._bus_feed = {}, 0
        return self._bus_cv

    def _touch(self, emails=(), feed=False):
        emails = [e for e in emails if e]

        def bump():
            with self._bus():
                for e in emails:
                    self._bus_ver[e] = self._bus_ver.get(e, 0) + 1
                if feed:
                    self._bus_feed += 1
                self._bus_cv.notify_all()
        self.lock.after_commit(bump)

    def _touch_cab(self, cab_id, feed=False):
        if cab_id:
            self._touch(self._member_emails(cab_id), feed)

    def changes(self, email):
        with self._bus():
            return (self._bus_ver.get(email, 0), self._bus_feed)

    def wait_change(self, email, seen, timeout):
        """Block until `email`'s trips or the feed change from `seen`, or
        `timeout` seconds pass; returns the new (mine, feed) counters."""
        with self._bus():
            self._bus_cv.wait_for(lambda: self.changes(email) != seen, timeout)
            return self.changes(email)

    LIVE_TICKET_LIFE = 60

    def live_ticket(self, email):
        """A one-time ticket to open the live connection: an EventSource
        cannot send the session header, and the session must not appear in
        a URL, so the page swaps it for this short-lived ticket."""
        self._user(email)
        with self._bus():
            tickets = getattr(self, "_tickets", {})
            now = self.clock()
            tickets = {k: v for k, v in tickets.items() if v[1] > now}
            ticket = secrets.token_urlsafe(18)
            tickets[ticket] = (email, now + self.LIVE_TICKET_LIFE)
            self._tickets = tickets
        return ticket

    def use_ticket(self, ticket):
        with self._bus():
            tickets = getattr(self, "_tickets", {})
            email, expires = tickets.pop(ticket, (None, 0))
        if not email or expires <= self.clock():
            raise auth.AuthError("that live-updates ticket is not valid")
        return email

    # --- notifications (T29) -------------------------------------------
    # every kind belongs to a category a student can switch off in Settings
    NOTIFY_CATEGORY = {
        "grouped": "group", "joined": "group", "left": "group",
        "changed": "group", "no_match": "group",
        "message": "messages", "checked_in": "checkins",
        "soon": "reminders", "reveal": "reminders", "checkin_open": "reminders",
        "confirm": "reminders", "settled": "score",
    }
    NOTIFY_CATEGORIES = ("group", "messages", "checkins", "reminders", "score")
    NOTIFY_PAGE, NOTIFY_PAGE_MAX = 30, 100

    def notify_prefs(self, email):
        self._user(email)
        prefs = {c: True for c in self.NOTIFY_CATEGORIES}
        for r in self.db.query("SELECT category, enabled FROM notification_prefs "
                               "WHERE email=?", (email,)):
            if r["category"] in prefs:
                prefs[r["category"]] = bool(r["enabled"])
        return prefs

    def set_notify_prefs(self, email, changes):
        self._user(email)
        if not isinstance(changes, dict):
            raise Error("send which kinds of notification to turn on or off")
        for category, on in changes.items():
            if category not in self.NOTIFY_CATEGORIES or not isinstance(on, bool):
                raise Error(f"unknown notification setting: {category}")
        with self.lock:
            for category, on in changes.items():
                self.db.execute("DELETE FROM notification_prefs WHERE email=? "
                                "AND category=?", (email, category))
                self.db.execute("INSERT INTO notification_prefs(email, category, "
                                "enabled) VALUES (?, ?, ?)",
                                (email, category, 1 if on else 0))
            self.db.commit()
        return self.notify_prefs(email)

    def _notify(self, email, kind, title, body, trip=None, request=None,
                dedupe=None):
        """Tell one student something, unless they switched that kind off.
        With `dedupe`, at most once per student, however often it is tried.
        Never a name or address before the reveal: callers say "a rider"."""
        self._touch([email])                   # their trips changed (T31)
        category = self.NOTIFY_CATEGORY[kind]
        row = self.db.one("SELECT enabled FROM notification_prefs WHERE email=? "
                          "AND category=?", (email, category))
        if row is not None and not row["enabled"]:
            return False
        with self.lock:
            if dedupe and self.db.one(
                    "SELECT 1 AS x FROM notifications WHERE email=? AND dedupe=?",
                    (email, dedupe)):
                return False
            if kind == "message" and trip:
                # many messages in one ride are one notification, not many
                old = self.db.one(
                    "SELECT id, times, request FROM notifications WHERE "
                    "email=? AND kind='message' AND trip=? AND read=0",
                    (email, trip))
                if old:
                    # a new row, not an update: pages are cut by id, so an
                    # old id with a new time showed twice across pages and
                    # pushed the newest down (#95)
                    n = old["times"] + 1
                    self.db.execute("DELETE FROM notifications WHERE id=?",
                                    (old["id"],))
                    self.db.execute(
                        "INSERT INTO notifications(email, kind, title, body, "
                        "trip, request, created, dedupe, times) "
                        "VALUES (?, 'message', ?, ?, ?, ?, ?, NULL, ?)",
                        (email, f"{n} new messages · {self._where(trip)} ride"[:120],
                         body[:300], trip, old["request"], self.clock(), n))
                    return True
            self.db.execute(
                "INSERT INTO notifications(email, kind, title, body, trip, "
                "request, created, dedupe) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (email, kind, title[:120], body[:300], trip, request,
                 self.clock(), dedupe))
        return True

    def _notify_cab(self, cab_id, kind, title, body, but=None, dedupe=None):
        """The same notification to everyone in a cab, except `but`."""
        for rid_, email in self._member_rows(cab_id):
            if email != but:
                self._notify(email, kind, title, body, trip=cab_id, request=rid_,
                             dedupe=f"{dedupe}:{cab_id}" if dedupe else None)

    def _where(self, cab_id):
        cab = self._cab(cab_id)
        return places.PLACES.get(cab["destination"], cab["destination"])

    def _when(self, departure):
        return time.strftime("%H:%M", time.localtime(departure))

    def notify_due(self):
        """Reminders that depend only on the clock, each sent once (T29):
        leaving in about an hour; names are in at 15 minutes; check-in is
        open at 10; after the ride, confirm or check in (twice before it
        settles); and a request whose every time passed with nobody. Run on
        reads, like `regroup_due`, so no scheduler is needed; a reminder is
        only sent inside its own window, so a quiet spell never floods
        anyone with stale ones."""
        now = self.clock()
        rows = self.db.query(
            "SELECT id, departure FROM cabs WHERE settled=0 AND departure > ? "
            "AND departure < ?", (now - 2 * 3600, now + 65 * 60))
        for c in rows:
            d, cab = c["departure"], c["id"]
            where, at = self._where(cab), self._when(d)
            for rid_, email in self._member_rows(cab):
                row = self._row(rid_)
                if d - 60 * 60 <= now < d - REVEAL_BEFORE:
                    self._notify(email, "soon", f"Leaving at {at} for {where}",
                                 "About an hour to go. Check the pickup and your group chat.",
                                 cab, rid_, f"soon:{cab}")
                elif d - REVEAL_BEFORE <= now < d - checkin.OPENS_BEFORE:
                    self._notify(email, "reveal", "See who you’re riding with",
                                 f"Names and contacts for your {at} ride to {where} are in.",
                                 cab, rid_, f"reveal:{cab}")
                elif (d - checkin.OPENS_BEFORE <= now < d + checkin.CLOSES_AFTER
                      and not row["checked_in"]):
                    self._notify(email, "checkin_open", "Check in at the pickup",
                                 f"Your {at} ride to {where}: tap to check in when you’re there.",
                                 cab, rid_, f"checkin_open:{cab}")
                if row["rode"] or row["checked_in"]:
                    continue
                for n, start, end in ((1, 30, 90), (2, 90, 120)):
                    if d + start * 60 <= now < d + end * 60:
                        self._notify(email, "confirm", "Did you take your ride?",
                                     f"Tap “I took this ride” for your {at} ride to {where} "
                                     "before it settles.", cab, rid_, f"confirm{n}:{cab}")
        for r in self.db.query(
                "SELECT q.id, q.email, q.destination, MAX(s.departure) AS last "
                "FROM requests q JOIN request_slots s ON s.request_id=q.id "
                "WHERE q.state='waiting' GROUP BY q.id, q.email, q.destination "
                "HAVING MAX(s.departure) <= ? AND MAX(s.departure) > ?",
                (now, now - 24 * 3600)):
            self._notify(r["email"], "no_match", "Nobody joined your ride",
                         f"No one was going to {places.PLACES.get(r['destination'], r['destination'])} "
                         "at your times. Try posting more times.",
                         None, r["id"], f"no_match:{r['id']}")

    def notifications(self, email, limit=None, before=None):
        """This student's notifications, newest first, in pages (T27, T29),
        with how many are unread."""
        self.regroup_due()
        self.settle_due()
        self.notify_due()
        self._user(email)
        limit = self._notify_limit(limit)
        sql = "SELECT * FROM notifications WHERE email=?"
        args = [email]
        if before is not None:
            try:
                before = int(before)
            except (TypeError, ValueError):
                raise Error("before must be a notification id")
            sql += " AND id < ?"
            args.append(before)
        # newest first by id, the same order the `before` cursor cuts by
        rows = self.db.query(sql + " ORDER BY id DESC LIMIT ?", args + [limit + 1])
        more = len(rows) > limit
        rows = rows[:limit]
        unread = self.db.one("SELECT COUNT(*) AS n FROM notifications WHERE "
                             "email=? AND read=0", (email,))["n"]
        return {"notifications": [
                    {"id": r["id"], "kind": r["kind"],
                     "category": self.NOTIFY_CATEGORY.get(r["kind"], "group"),
                     "title": r["title"], "body": r["body"], "trip": r["trip"],
                     "request": r["request"], "at": r["created"],
                     "read": bool(r["read"]), "times": r["times"]} for r in rows],
                "unread": unread,
                "older": rows[-1]["id"] if more and rows else None}

    def _notify_limit(self, limit):
        if limit is None:
            return self.NOTIFY_PAGE
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            raise Error("limit must be a whole number")
        if limit < 1:
            raise Error("a page holds at least one item")
        return min(limit, self.NOTIFY_PAGE_MAX)

    def read_notifications(self, email, ids=None, everything=False):
        self._user(email)
        with self.lock:
            if everything:
                self.db.execute("UPDATE notifications SET read=1 WHERE email=?",
                                (email,))
            else:
                if not isinstance(ids, list) or not all(
                        isinstance(i, int) and not isinstance(i, bool) for i in ids):
                    raise Error("send the ids of the notifications you read")
                for i in ids[:self.NOTIFY_PAGE_MAX]:
                    self.db.execute("UPDATE notifications SET read=1 WHERE "
                                    "email=? AND id=?", (email, i))
            self.db.commit()
        return self.db.one("SELECT COUNT(*) AS n FROM notifications WHERE "
                           "email=? AND read=0", (email,))["n"]

    def settle_due(self):
        """Settle every ride whose two-hour window has passed."""
        done = 0
        # only rides that could be due: every unsettled cab still ahead used
        # to be tried, and refused, on every read (docs/scale-review.md).
        # The margin keeps the database's rounding from hiding one that is
        # due; `settle` itself still decides.
        for row in self.db.query(
                "SELECT id FROM cabs WHERE settled=0 AND departure<=? "
                "ORDER BY id", (self.clock() - self.SETTLE_AFTER + 1,)):
            try:
                if self.settle(row["id"]) == "settled":
                    done += 1
            except Error:
                pass          # not due yet
        return done

    def group_of(self, rid):
        """Request ids sharing this request's cab, or None while waiting."""
        row = self._row(rid)
        if row["state"] != "grouped":
            return None
        return [m.id for m in self._members(row["cab_id"])]

    def groups(self):
        return [[m.id for m in self._members(c["id"])]
                for c in self.db.query("SELECT id FROM cabs ORDER BY id")]

    # --- what a student may do with their own request -----------------
    def accept(self, email, rid):
        """Kept so older clients still work; a seat is accepted from the
        moment it is taken (T9), so this changes nothing."""
        with self.lock:
            row = self._own(email, rid)
            if row["state"] != "grouped":
                raise Error("there is no group to accept yet")
            self.db.execute("UPDATE requests SET accepted=1 WHERE id=?", (rid,))
            self.db.commit()
        return "accepted"

    def cancel(self, email, rid):
        """Free until 2 h before, then -10 until it leaves (T11, T34)."""
        self.regroup_due()          # the freeze comes first, then the cancel
        with self.lock:
            row = self._own(email, rid)
            if row["state"] == "cancelled":
                raise Error("already cancelled")
            if row["state"] == "waiting":
                self.db.execute(
                    "UPDATE requests SET state='cancelled' WHERE id=?", (rid,))
                # free: nobody was depending on this trip yet (T11)
                self._note(email, "cancel_waiting", 0, row["destination"], rid)
                self.db.commit()
                return "cancelled"
            cab_id = row["cab_id"]
            left = self._cab(cab_id)["departure"] - self.clock()
            if left <= 0:
                raise Error("that ride has already left")
            self.db.execute("UPDATE requests SET state='cancelled', "
                            "cab_id=NULL, last_cab_id=?, accepted=0 "
                            "WHERE id=?", (cab_id, rid))
            if left <= FREE_CANCEL_BEFORE:
                self._set_score(
                    email, credibility.after_late_cancel(self.score(email)),
                    "late_cancel", row["destination"], rid)
            else:
                self._note(email, "cancel_early", 0, row["destination"], rid)
            self._refill(cab_id)
            self._touch_cab(cab_id, feed=True)
            self._touch([email])
            if self._cab(cab_id) and self._member_count(cab_id) >= 2:
                self._notify_cab(cab_id, "left", "A rider left your ride",
                                 "Their seat is open again; someone may join.",
                                 dedupe=f"left:{rid}")
            self.db.commit()
        return "cancelled"

    def view(self, email, rid):
        """A student's view of their own request. Co-riders' names and
        contacts appear only once everyone accepted and the slot is within
        15 minutes (T9); never a phone (T10), never payment (T13)."""
        self.regroup_due()
        row = self._own(email, rid)
        out = {"request": row["id"], "state": row["state"],
               "destination": row["destination"],
               "direction": row["direction"], "slots": self._offered(rid),
               "handbags": row["handbags"], "suitcases": row["suitcases"],
               "accepted": bool(row["accepted"]), "group": None,
               "party": row["party"], "vehicle": row["vehicle"],
               "place_note": row["place_note"],
               "notice": row["notice"]}
        # history rather than an upcoming trip: cancelled, or every offered
        # time has passed (the page must not call it "your trip" any more)
        out["over"] = (row["state"] == "cancelled" or
                       all(s <= self.clock() for s in out["slots"]))
        if row["state"] != "grouped":
            return out
        cab = self._cab(row["cab_id"])
        out["over"] = self.clock() >= cab["departure"]
        rows = self.db.query(
            "SELECT * FROM requests WHERE cab_id=? AND state='grouped'",
            (row["cab_id"],))
        everyone = all(r["accepted"] for r in rows)
        soon = self._fixed(cab["departure"])
        group = {"departure": cab["departure"],
                 "riders": sum(r["party"] for r in rows),   # people (T22)
                 "vehicle": row["vehicle"],
                 "handbags": sum(r["handbags"] for r in rows),
                 "suitcases": sum(r["suitcases"] for r in rows),
                 "everyone_accepted": everyone, "fixed": soon,
                 "revealed": soon, "partners": [],
                 # where the cab stops, with counts only (T9, T26)
                 "stops": self._stops(self._members(row["cab_id"]),
                                      row["direction"], row["destination"]),
                 # after the ride (T17): what the page needs to offer
                 # "I took this ride" and "Didn't turn up"
                 "departed": self.clock() >= cab["departure"],
                 "rode": bool(row["rode"]), "settled": bool(cab["settled"]),
                 "co_riders": []}
        if group["departed"]:
            mine = self._handle(email, row["cab_id"])
            reported = {r["accused"] for r in self.db.query(
                "SELECT accused FROM reports WHERE cab_id=? AND reporter=?",
                (row["cab_id"], mine))}
            # handles only: they carry nothing about the account (T9, T10)
            for r in rows:
                if r["id"] != rid:
                    handle = self._handle(r["email"], row["cab_id"])
                    group["co_riders"].append(
                        {"contact": handle, "reported": handle in reported})
        if group["revealed"]:
            for r in rows:
                if r["id"] != rid:
                    u = self._user(r["email"])
                    group["partners"].append(
                        {"name": u["name"],
                         "contact": self._handle(r["email"], row["cab_id"]),
                         # revealed with the name, and only if given (#55)
                         **({"gender": u["gender"]} if u["gender"] else {})})
        out["group"] = group
        return out

    # --- distance and fare estimates (T19) -----------------------------
    def route_km(self, place):
        """(road km between campus and `place`, where the number came from).

        The maps service's answer once `warm_routes` has fetched it; until
        then, or if it never answers, a straight-line estimate. A request is
        never kept waiting on the network.

        Every feed row and trip card needs several, so the tables are kept
        in memory for ROUTES_FRESH seconds rather than read each time; this
        process's `warm_routes` and `warm_legs` drop the copy at once,
        another instance's show within that time (docs/scale-review.md).
        """
        row = self._distances()[0].get(place)
        if row:
            return row
        return geo.estimate_km(places.coords(places.CAMPUS),
                               places.coords(place)), "estimate"

    ROUTES_FRESH = 60.0         # seconds a read of the distance tables is kept
    _kept = None

    def _distances(self):
        """({place: (km, source)}, {(start, stop): (km, source)}), from the
        routes and route_legs tables, read at most every ROUTES_FRESH s."""
        kept = self._kept
        if kept is None or time.monotonic() - kept[0] > self.ROUTES_FRESH:
            kept = self._kept = (time.monotonic(), (
                {r["place"]: (r["km"], r["source"]) for r in self.db.query(
                    "SELECT place, km, source FROM routes")},
                {(r["start"], r["stop"]): (r["km"], r["source"])
                 for r in self.db.query(
                     "SELECT start, stop, km, source FROM route_legs")}))
        return kept[1]

    def warm_routes(self, lookup=geo.road_km, pause=0.0, only_missing=False):
        """Ask the maps service for each stop's road distance and keep it.
        Returns how many stops still have no answer. `pause` spaces the
        requests out: the public OSRM server allows about one a second."""
        campus = places.coords(places.CAMPUS)
        have = {r["place"] for r in self.db.query("SELECT place FROM routes")}
        missing = 0
        for place in places.PLACES:
            if place == places.CAMPUS or (only_missing and place in have):
                continue
            if pause:
                time.sleep(pause)
            km = lookup(campus, places.coords(place))
            if km is None:
                missing += 1
                continue
            with self.lock:
                self.db.execute("DELETE FROM routes WHERE place=?", (place,))
                self.db.execute("INSERT INTO routes(place, km, source) "
                                "VALUES (?, ?, 'maps')", (place, km))
                self._kept = None
        return missing

    def leg_km(self, start, stop):
        """(road km from `start` to `stop`, where it came from): one leg of a
        shared ride (T26). From campus it is `route_km`, the same number a
        rider alone is charged for; between two stops it is the maps
        service's answer once `warm_legs` has it, else a straight-line
        estimate. A stop-to-stop leg is looked up rather than worked out as
        the difference of two campus distances, because the maps service's
        shortest road to the farther stop need not pass the nearer one, and
        the difference can then come out short or even negative."""
        if start == places.CAMPUS:
            return self.route_km(stop)
        row = self._distances()[1].get((start, stop))
        if row:
            return row
        return geo.estimate_km(places.coords(start),
                               places.coords(stop)), "estimate"

    def warm_legs(self, lookup=geo.road_km, pause=0.0, only_missing=False):
        """Ask the maps service for the road distance between every two stops
        on one route (`places.ancestor_pairs`) and keep it, like
        `warm_routes`. Returns how many still have no answer."""
        have = {(r["start"], r["stop"]) for r in self.db.query(
            "SELECT start, stop FROM route_legs")}
        missing = 0
        for a, b in places.ancestor_pairs():
            if only_missing and (a, b) in have:
                continue
            if pause:
                time.sleep(pause)
            km = lookup(places.coords(a), places.coords(b))
            if km is None:
                missing += 1
                continue
            with self.lock:
                self.db.execute("DELETE FROM route_legs WHERE start=? AND "
                                "stop=?", (a, b))
                self.db.execute("INSERT INTO route_legs(start, stop, km, "
                                "source) VALUES (?, ?, ?, 'maps')", (a, b, km))
                self._kept = None
        return missing

    def keep_legs_warm(self, tries=12, every=600, sleep=time.sleep):
        """Start-up job after `keep_routes_warm`: the stop-to-stop legs."""
        missing = self.warm_legs(pause=1.1)
        for _ in range(tries):
            if not missing:
                return 0
            sleep(every)
            missing = self.warm_legs(pause=1.1, only_missing=True)
        return missing

    _lookup_lock = threading.Lock()

    def start_route_lookup(self):
        """Start `keep_routes_warm` in the background, once per store."""
        with self._lookup_lock:
            if getattr(self, "_lookup_thread", None):
                return False
            # campus distances first, then the stop-to-stop legs (T26)
            self._lookup_thread = threading.Thread(
                target=lambda: (self.keep_routes_warm(), self.keep_legs_warm()),
                daemon=True)
        self._lookup_thread.start()
        return True

    def keep_routes_warm(self, tries=12, every=600, sleep=time.sleep):
        """Start-up job: fetch every road distance, then retry whichever
        stops the maps service did not answer, every `every` seconds."""
        geo.STATUS["started"] = True
        missing = self.warm_routes(pause=1.1)
        for _ in range(tries):
            if not missing:
                return 0
            sleep(every)
            missing = self.warm_routes(pause=1.1, only_missing=True)
        return missing

    def routing_status(self):
        """How many stops have a road distance, and the last lookup error:
        public, so a deployment can be checked from outside."""
        have = self.db.one("SELECT COUNT(*) AS n FROM routes")["n"]
        legs = self.db.one("SELECT COUNT(*) AS n FROM route_legs")["n"]
        return {"road_distances": have,
                "road_legs": legs, "legs": len(places.ancestor_pairs()),
                "stops": len([p for p in places.PLACES if p != places.CAMPUS]),
                "lookup_started": geo.STATUS["started"],
                "server": geo.STATUS["server"],
                "last_error": geo.STATUS["last_error"]}

    def fare(self, place, riders, seat=0, people=1, vehicle="cab", reqs=()):
        km, source = self.route_km(place)
        factor, price, n = self._price_factor(list(reqs), vehicle)
        out = fares.estimate(km, riders, source, seat, people, vehicle, factor)
        out.update(price_source=price, quotes=n)
        return out

    # --- real prices from riders (T30) ------------------------------------
    QUOTE_WINDOW = 30 * 24 * 3600     # quotes older than this teach nothing
    QUOTES_TO_LEARN = 3               # how many make a trustworthy adjustment
    FACTOR_RANGE = (0.5, 2.5)

    def _check_quote(self, quote, destination, vehicle):
        """A rider's Ola/Uber price for their own trip, or None. Whole rupees,
        and not wildly off the rate card (0.3x to 4x), which is a typo."""
        if quote in (None, ""):
            return None
        try:
            quote = float(quote)
        except (TypeError, ValueError):
            raise Error("enter the Ola or Uber price in rupees, or leave it empty")
        if not math.isfinite(quote) or quote != int(quote) or quote < 20:
            raise Error("enter the Ola or Uber price in whole rupees")
        base = fares.total(self.route_km(destination)[0], vehicle)
        if not 0.3 * base <= quote <= 4 * base:
            raise Error(f"₹{int(quote)} looks far off for this trip (we estimate "
                        f"about ₹{base}); check the price and try again")
        return int(quote)

    def set_quote(self, email, rid, quote):
        """Add or change the Ola/Uber price on your own request (T30)."""
        row = self._own(email, rid)
        if row["state"] == "cancelled":
            raise Error("that trip is cancelled")
        quote = self._check_quote(quote, row["destination"], row["vehicle"])
        with self.lock:
            self.db.execute("UPDATE requests SET quote=? WHERE id=?", (quote, rid))
            self._touch_cab(row["cab_id"], feed=True)      # their fares move
            self._touch([email], feed=True)
            self.db.commit()
        return quote

    def _price_factor(self, reqs, vehicle, ride_km=None):
        """How far real prices are from the rate card, as a factor (T30):
        - the quotes riders in this ride entered, if any ("quote");
        - else the recent quotes from everyone for this vehicle, once there
          are a few ("riders");
        - else 1, the rate card ("rate").
        Each quote is compared with the rate card for the same trip, so a
        quote to the airport and one to Kudasan teach the same thing. The
        median, so one odd quote moves nothing much."""
        def factor_of(rows, km=None):
            # each quote against the rate card for the trip it was for; a
            # quote to the last stop is for the whole route the cab drives
            fs = sorted(r["quote"] / max(1.0, fares.raw(
                km if km is not None else self.route_km(r["destination"])[0], vehicle))
                        for r in rows)
            if not fs:
                return None
            mid = len(fs) // 2
            f = fs[mid] if len(fs) % 2 else (fs[mid - 1] + fs[mid]) / 2
            lo, hi = self.FACTOR_RANGE
            return min(hi, max(lo, f))
        ids = [r.id for r in reqs if getattr(r, "id", 0)]
        if ids:
            rows = self.db.query(
                "SELECT quote, destination FROM requests WHERE quote IS NOT NULL "
                f"AND id IN ({','.join('?' * len(ids))})", ids)
            # a quote to the ride's last stop prices the whole vehicle, since
            # it drives there anyway; quotes to earlier stops are only a guide
            # (short trips cost more per km on Ola/Uber, so they skew high)
            final = places.farthest([r.destination for r in reqs])
            whole = [r for r in rows if r["destination"] == final]
            f = factor_of(whole, ride_km) if whole else factor_of(rows)
            if f is not None:
                return f, ("quote_final" if whole else "quote"), len(whole or rows)
        # One voice per student, and never a cancelled trip (issue #94): one
        # account posting three trips with a high quote and cancelling them
        # used to move every estimate shown to everyone.
        rows, voices = [], set()
        for r in self.db.query(
                "SELECT email, quote, destination FROM requests "
                "WHERE quote IS NOT NULL AND state<>'cancelled' "
                "AND vehicle=? AND created>=? ORDER BY id DESC LIMIT 200",
                (vehicle, self.clock() - self.QUOTE_WINDOW)):
            if r["email"] not in voices:          # their latest quote only
                voices.add(r["email"])
                rows.append(r)
        if len(rows) >= self.QUOTES_TO_LEARN:
            return factor_of(rows), "riders", len(rows)
        return 1.0, "rate", 0

    def trip_fare(self, members, mine, direction="from_campus"):
        """What `mine` pays riding with `members`, split leg by leg (T19,
        T26): the vehicle drives campus -> nearest stop -> ... -> final stop
        (or the reverse coming back), each leg's cost is shared by the people
        aboard it, and `mine` is compared with taking a vehicle alone to its
        own stop. `mine` sits where its id puts it among the members, or
        last when it is not one of them yet (a seat someone would join)."""
        riders = sorted(members, key=lambda m: m.id)
        if not any(m.id == mine.id for m in riders):
            riders.append(mine)
        stops = places.order_for_drop([r.destination for r in riders])
        chain = [places.CAMPUS] + stops
        legs = [self.leg_km(a, b) for a, b in zip(chain, chain[1:])]
        kms = [km for km, _ in legs]
        last = [stops.index(r.destination) for r in riders]
        vehicle = mine.vehicle or "cab"           # one vehicle per ride (T22)
        factor, price, n = self._price_factor(riders, vehicle, sum(kms))   # T30
        fare, shares, costs = fares.by_legs(
            kms, [(leg, r.party) for leg, r in zip(last, riders)], vehicle, factor)
        me = next(i for i, r in enumerate(riders) if r.id == mine.id)
        mine_last = last[me]
        alone_km, _ = self.route_km(mine.destination)
        alone = fares.total(alone_km, vehicle, factor)
        out_legs = []
        for j, ((cost, aboard), km) in enumerate(zip(costs, kms)):
            a, b = chain[j], chain[j + 1]
            if direction == "to_campus":
                a, b = b, a
            out_legs.append({
                "from": a, "to": b, "km": km, "cost": round(cost),
                "people": aboard, "you": j <= mine_last,
                "your_part": round(cost * riders[me].party / aboard)
                             if j <= mine_last else 0})
        if direction == "to_campus":
            out_legs.reverse()                  # in the order they are driven
        return {"km": round(sum(kms), 1),
                "source": ("maps" if all(src == "maps" for _, src in legs)
                           else "estimate"),
                "total": fare, "riders": matching.people(riders),
                "your_share": shares[me], "alone": alone,
                "you_save": alone - shares[me],
                "stop": mine.destination, "legs": out_legs,
                "vehicle": vehicle, "base": fares.RATES[vehicle]["minimum"],
                "included_km": fares.RATES[vehicle]["included_km"],
                "per_km": fares.RATES[vehicle]["per_km"],
                # where the price came from (T30)
                "price_source": price, "quotes": n, "factor": round(factor, 3),
                "final_stop": stops[-1],
                "your_quote": self._row(mine.id)["quote"] if getattr(mine, "id", 0) else None}

    def _stops(self, reqs, direction, mine=None):
        """A ride's stops in the order the vehicle reaches them - out from
        campus nearest first, coming back farthest first - each with how
        many people get off (or on) there. Counts, never who (T9, T26)."""
        order = places.order_for_drop([r.destination for r in reqs])
        if direction == "to_campus":
            order.reverse()
        return [{"place": p, "you": p == mine,
                 "people": sum(r.party for r in reqs if r.destination == p)}
                for p in order]

    # --- people a student never rides with (T25) -------------------------
    BLOCK_MAX = 100

    def _avoid(self, email):
        """Everyone this student must never share a cab with: whoever they
        blocked, and whoever blocked them. Both ways, so a block also keeps
        the blocked student away without telling them anything."""
        return {r["other"] for r in self.db.query(
            "SELECT blocked AS other FROM blocks WHERE blocker=? "
            "UNION SELECT blocker AS other FROM blocks WHERE blocked=?",
            (email, email))}

    def _blocked_set(self, email):
        """Whoever this student blocked."""
        return {r["blocked"] for r in self.db.query(
            "SELECT blocked FROM blocks WHERE blocker=?", (email,))}

    def _blocked_by(self, email):
        """Whoever blocked this student. They never learn who (T25)."""
        return {r["blocker"] for r in self.db.query(
            "SELECT blocker FROM blocks WHERE blocked=?", (email,))}

    def blocked(self, email):
        """The emails this student blocked, newest first. Never who blocked
        them."""
        self._user(email)
        return [r["blocked"] for r in self.db.query(
            "SELECT blocked FROM blocks WHERE blocker=? "
            "ORDER BY created DESC, blocked", (email,))]

    def block(self, email, other):
        """Never share a cab with `other` again (T25).

        Only an IITGN address, never your own, and it need not have signed
        up yet. If the two are already in the same cab and it is not fixed
        (T8), the student who blocked is moved out and placed again, free;
        the other student is told nothing."""
        self._user(email)
        other = str(other or "").strip().lower()
        if not BLOCKABLE.fullmatch(other):
            raise Error("enter an IITGN email address, like name@iitgn.ac.in")
        if other == email:
            raise Error("you cannot block yourself")
        with self.lock:
            if self.db.one("SELECT 1 AS x FROM blocks WHERE blocker=? "
                           "AND blocked=?", (email, other)):
                return "already blocked"
            if len(self.blocked(email)) >= self.BLOCK_MAX:
                raise Error(f"you can block at most {self.BLOCK_MAX} people")
            self.db.execute("INSERT INTO blocks(blocker, blocked, created) "
                            "VALUES (?, ?, ?)", (email, other, self.clock()))
            for row in self.db.query(
                    "SELECT id, cab_id FROM requests WHERE email=? "
                    "AND state='grouped'", (email,)):
                cab = self._cab(row["cab_id"])
                if (other in self._member_emails(row["cab_id"])
                        and not self._fixed(cab["departure"])):
                    self._unseat(row["id"])
                    self._refill(row["cab_id"])
                    self._place(row["id"])
            self.db.commit()
        return "blocked"

    def unblock(self, email, other):
        self._user(email)
        other = str(other or "").strip().lower()
        with self.lock:
            self.db.execute("DELETE FROM blocks WHERE blocker=? AND blocked=?",
                            (email, other))
            self.db.commit()
        return "unblocked"

    # --- my trips, as objects -----------------------------------------
    def my_trips(self, email, past_limit=None, past_before=None):
        """Everything one student has going on, shaped like the domain:

        - `trips`: upcoming cabs they hold a seat in, each with its riders
        - `requests`: requests still waiting to be grouped
        - `past`: cabs that have left, with what T17 needs after the ride

        Each rider is an object. Who they are follows the same rules as
        `view`: a name only after the reveal (T9), a relay handle only after
        the reveal or once the cab has left (T10), never a phone, never money
        (T13). Before that a co-rider is "Rider 2", with their luggage.

        `past` comes in pages (T27): with `past_limit`, at most that many,
        newest first, after the cursor `past_before`; `past_next` is the
        cursor for the older ones, or None. Without it, every past trip.
        """
        self.regroup_due()
        self.settle_due()
        self._user(email)
        now = self.clock()
        # When each live, uncleared request leaves (T23 hides the cleared):
        # its cab's time once grouped, its last offered time while waiting.
        # Read as bare numbers first, so only the cards shown are built: the
        # past only grows, and building every card read the whole history.
        rows = self.db.query(
            "SELECT * FROM requests WHERE email=? AND cleared=0 "
            "AND state IN ('waiting','grouped') ORDER BY id DESC", (email,))
        when = {r["id"]: r["departure"] for r in self.db.query(
            "SELECT q.id, c.departure FROM requests q JOIN cabs c "
            "ON c.id=q.cab_id WHERE q.email=? AND q.state='grouped'",
            (email,))}
        when.update({r["id"]: r["last"] for r in self.db.query(
            "SELECT q.id, MAX(s.departure) AS last FROM requests q "
            "JOIN request_slots s ON s.request_id=q.id WHERE q.email=? "
            "AND q.state='waiting' GROUP BY q.id", (email,))})
        # a waiting request whose every time passed is history, not a trip
        # (#65); a grouped one once its cab has left
        is_past = lambda r: (now >= when.get(r["id"], 0)   # noqa: E731
                             if r["state"] == "grouped"
                             else when.get(r["id"], 0) <= now)
        live = [r for r in rows if not is_past(r)]
        old = sorted((r for r in rows if is_past(r)),
                     key=lambda r: (-when.get(r["id"], 0), -r["id"]))
        if past_before:
            mark = self._past_mark(past_before)
            old = [r for r in old if (-when.get(r["id"], 0), -r["id"]) > mark]
        if past_limit is not None:
            past_limit = page_size(past_limit, self.PAST_PAGE,
                                   self.PAST_PAGE_MAX)
        shown = old if past_limit is None else old[:past_limit]
        more = past_limit is not None and len(old) > past_limit
        trips, waiting, past = [], [], []
        history = {r["id"] for r in shown}
        context = self._card_context(
            email, {r["cab_id"] for r in live + shown if r["cab_id"]})
        for req in self._as_reqs(live + shown):
            card = (self._request_card(req) if req.is_waiting
                    else self._trip_card(email, req, context[req.trip_id]))
            if req.id in history:
                past.append(card)
            else:
                (waiting if req.is_waiting else trips).append(card)
        trips.sort(key=lambda t: t["departure"])
        past.sort(key=lambda t: (-t.get("departure", max(t.get("slots") or [0])),
                                 -t["request"]))
        last = shown[-1] if more else None
        return {"trips": trips, "requests": waiting, "past": past,
                # the cursor for older past trips, or None (T27)
                "past_next": (f"{when.get(last['id'], 0)!r}~{last['id']}"
                              if last else None)}

    PAST_PAGE = 20              # past trips per page over HTTP (T27)
    PAST_PAGE_MAX = 100

    @staticmethod
    def _past_mark(cursor):
        try:
            at, rid = str(cursor).split("~")
            at, rid = float(at), int(rid)
            if not math.isfinite(at):
                raise ValueError
            return (-at, -rid)
        except ValueError:
            raise Error("that is not a page of your past trips")

    def clear_history(self, email):
        """Hide this student's finished trips from My trips (T23).

        Finished means: a request whose every time passed with nobody to
        share, or a ride whose cab has left and been settled. A ride that has
        left but not settled stays, because the rider may still need to
        confirm it or report a no-show (T17). Upcoming and waiting trips are
        never touched, nor the score or its history: only the list is tidied.
        Returns how many were cleared."""
        self._user(email)
        now = self.clock()
        with self.lock:
            done = []
            for req in self.requests_of(email):
                if self._row(req.id)["cleared"]:
                    continue
                if req.is_waiting and all(s <= now for s in req.slots):
                    done.append(req.id)
                elif req.is_grouped:
                    cab = self._cab(req.trip_id)
                    if now >= cab["departure"] and cab["settled"]:
                        done.append(req.id)
            for rid in done:
                self.db.execute("UPDATE requests SET cleared=1 WHERE id=?",
                                (rid,))
            self.db.commit()
        return len(done)

    def _request_card(self, req):
        alone = self.fare(req.destination, 1, vehicle=req.vehicle, reqs=[req])
        return {"request": req.id, "destination": req.destination,
                "fare": {**alone, "full_cab_share": fares.split(
                    alone["total"],
                    matching.VEHICLES[req.vehicle]["seats"])[-1]},
                "direction": req.direction, "slots": list(req.slots),
                "over": all(s <= self.clock() for s in req.slots),
                "handbags": req.handbags, "suitcases": req.suitcases,
                "place_note": self._row(req.id)["place_note"],
                "party": req.party, "vehicle": req.vehicle,
                "notice": req.notice}

    def _card_context(self, email, cab_ids):
        """What the trip cards of these cabs need, read for all of them at
        once rather than a dozen queries per card (docs/scale-review.md):
        each cab as a Trip with its members, who checked in, each member's
        handle, and whom this student reported."""
        if not cab_ids:
            return {}
        rows = self._in("SELECT * FROM requests WHERE state='grouped' "
                        "AND cab_id IN ({}) ORDER BY id", cab_ids)
        members = {}
        # the score plays no part in a card, so it is not faded here
        for m in self._as_reqs(rows, scored=False):
            members.setdefault(m.trip_id, []).append(m)
        secrets_ = {r["email"]: r["handle"] for r in self._in(
            "SELECT email, handle FROM users WHERE email IN ({})",
            {r["email"] for r in rows} | {email}) if r["handle"]}

        def handle(e, cab_id):
            """`_handle`, from the secrets read above (issue #89)."""
            if e not in secrets_:
                return self._handle(e, cab_id)
            return "relay-" + hmac.new(
                secrets_[e].encode(), f"cab:{cab_id}".encode(),
                hashlib.sha256).hexdigest()[:10] + "@share.iitgn"
        reported = {}
        for r in self._in("SELECT cab_id, accused, reporter FROM reports "
                          "WHERE cab_id IN ({})", cab_ids):
            if r["reporter"] == handle(email, r["cab_id"]):
                reported.setdefault(r["cab_id"], set()).add(r["accused"])
        checked = {r["id"]: r["checked_in"] for r in rows}
        out = {}
        for c in self._in("SELECT * FROM cabs WHERE id IN ({})", cab_ids):
            out[c["id"]] = {
                "trip": models.Trip(
                    id=c["id"], destination=c["destination"],
                    direction=c["direction"], departure=c["departure"],
                    settled=bool(c["settled"]),
                    members=members.get(c["id"], [])),
                "handle": handle, "checked": checked,
                "reported": reported.get(c["id"], set())}
        return out

    def _trip_card(self, email, mine, context):
        trip = context["trip"]
        departed = self.clock() >= trip.departure
        fixed = self._fixed(trip.departure)
        revealed = fixed          # from 15 minutes before, for everyone (T9)
        handle, checked = context["handle"], context["checked"]
        reported = context["reported"] if departed else set()
        riders, n = [], 1
        for m in sorted(trip.members, key=lambda m: (m.email != email, m.id)):
            you = m.email == email
            if not you:
                n += 1
            rider = {"you": you, "label": "You" if you else f"Rider {n}",
                     "handbags": m.handbags, "suitcases": m.suitcases,
                     "party": m.party, "accepted": m.accepted}
            if not you and (revealed or departed):
                rider["contact"] = handle(m.email, trip.id)
            if not you and revealed:
                rider["name"] = self.student(m.email).name
                gender = self._user(m.email)["gender"]
                if gender:                        # with the name only (#55)
                    rider["gender"] = gender
            if not you and departed:
                rider["reported"] = rider["contact"] in reported
            rider["checked_in"] = bool(checked.get(m.id))
            # where exactly (#56): a place, never a person, so the group sees it
            rider["place_note"] = self._row(m.id)["place_note"]
            riders.append(rider)
        return {"trip": trip.id, "request": mine.id,
                "fare": self.trip_fare(trip.members, mine, trip.direction),
                # the cab's stops in order, and its final one (T26)
                "stops": self._stops(trip.members, trip.direction,
                                     mine.destination),
                "final": trip.destination,
                "checkin": self._checkin_card(
                    {"checked_in": checked.get(mine.id),
                     "destination": mine.destination,
                     "direction": trip.direction},
                    {"departure": trip.departure}),
                "destination": mine.destination, "direction": trip.direction,
                "departure": trip.departure, "riders": riders,
                "vehicle": trip.vehicle, "people": trip.riders,   # T22
                "seats_left": trip.seats_left, "handbags": trip.handbags,
                "suitcases": trip.suitcases, "accepted": mine.accepted,
                "everyone_accepted": trip.everyone_accepted, "fixed": fixed,
                "revealed": revealed, "departed": departed,
                "rode": mine.rode, "settled": trip.settled,
                "notice": mine.notice}

    def my_requests(self, email, limit=None, before=None):
        # Settle any ride whose window has passed. Issue #19 was exactly this
        # gap: close_attendance and decay_all existed but nothing ever called
        # them, so the penalty never actually applied in a running app. Doing
        # it on the read keeps the app free of a scheduler while still making
        # the rule real.
        #
        # A page at a time (T27): at most `limit` (every one with None),
        # newest first, with ids below `before`.
        self.regroup_due()
        self.settle_due()
        self._user(email)
        sql, params = "SELECT id FROM requests WHERE email=?", [email]
        if before:
            try:
                before = int(before)
            except (TypeError, ValueError):
                raise Error("that is not a page of your requests")
            sql += " AND id<?"
            params.append(before)
        sql += " ORDER BY id DESC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(whole_number(limit, "the page size"))
        return [self.view(email, r["id"]) for r in self.db.query(sql, params)]
