"""Storage and the life of a request: post, group, accept, reveal, cancel.

Time is owned by the server. Every rule about "15 minutes before" or "2 hours
before" is derived from the server's own clock - never from anything a client
sends. Tests inject a fake `clock` instead, so they stay deterministic.

A raw phone number is stored (we need something to mask) but never leaves this
module un-masked - see `new_handle` and SPEC T10.
"""
import secrets
import time

from app import auth, credibility, matching, places
from app.db import Database, schema

REVEAL_BEFORE = 15 * 60           # seconds; identities may show, group fixed
FREE_CANCEL_BEFORE = 2 * 60 * 60  # seconds; cancelling earlier is free
DIRECTIONS = ("from_campus", "to_campus")


class Error(Exception):
    pass


class NotYours(Error):
    """Acting on someone else's request (SPEC T12)."""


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


class Store:
    def __init__(self, url=None, clock=time.time):
        """`url` picks the engine: a postgres:// URL in deployment, SQLite
        otherwise. See app/db.py - nothing here knows which it is."""
        self.db = Database(url)
        self.lock = self.db.lock
        self.clock = clock
        self.db.script(schema(self.db))
        # columns added after the live database was created (see db.py)
        self.db.add_column_if_missing("users", "handle", "TEXT")
        self.db.add_column_if_missing("requests", "rode",
                                      "INTEGER NOT NULL DEFAULT 0")
        self.db.add_column_if_missing("cabs", "settled",
                                      "INTEGER NOT NULL DEFAULT 0")

    # --- users -------------------------------------------------------
    def sign_in(self, token, verifier=None):
        """Only a verified IITGN Google identity gets in (T1). The name always
        comes from Google, refreshed on every sign-in (T14)."""
        who = auth.verify_token(token, verifier)
        email = who["email"]
        name = who["name"] or email.split("@")[0]
        with self.lock:
            if self.db.one("SELECT 1 FROM users WHERE email=?", (email,)):
                self.db.execute("UPDATE users SET name=? WHERE email=?",
                                (name, email))
            else:
                self.db.execute(
                    "INSERT INTO users(email,name,phone,score,handle) "
                    "VALUES(?,?,?,?,?)",
                    (email, name, "0000000000", credibility.START,
                     new_handle()))
            self.db.commit()
        return email

    def _user(self, email):
        row = self.db.one("SELECT * FROM users WHERE email=?", (email,))
        if row is None:
            raise Error("no session: sign in with a verified IITGN account")
        return row

    def _handle(self, email):
        """This account's relay handle, minting one if the row predates it."""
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
        u = self._user(email)
        return {"email": u["email"], "name": u["name"], "score": u["score"]}

    def score(self, email):
        return self._user(email)["score"]

    # --- posting -----------------------------------------------------
    def post_request(self, email, destination, direction, slots,
                     handbags=None, suitcases=None):
        """A trip with one or more departure slots (T2) and its luggage (T3)."""
        self._user(email)
        if destination == places.CAMPUS or destination not in places.PLACES:
            raise Error(f"unknown destination: {destination}")
        if direction not in DIRECTIONS:
            raise Error(f"unknown direction: {direction}")
        if handbags is None or suitcases is None:
            raise Error("say how many suitcases and handbags you are carrying")
        try:
            handbags, suitcases = int(handbags), int(suitcases)
        except (TypeError, ValueError):
            raise Error("luggage counts must be whole numbers")
        if handbags < 0 or suitcases < 0:
            raise Error("luggage counts cannot be negative")
        try:
            slots = sorted({float(s) for s in (slots or [])})
        except (TypeError, ValueError):
            raise Error("each slot must be a time")
        if not slots:
            raise Error("offer at least one departure slot")
        if any(s <= self.clock() for s in slots):
            raise Error("every slot must be in the future")
        with self.lock:
            rid = self.db.insert_returning_id(
                "INSERT INTO requests(email,destination,direction,handbags,"
                "suitcases,created) VALUES(?,?,?,?,?,?)",
                (email, destination, direction, handbags, suitcases,
                 self.clock()))
            for s in slots:
                self.db.execute(
                    "INSERT INTO request_slots(request_id,departure) VALUES(?,?)",
                    (rid, s))
            self._place(rid)
            self.db.commit()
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
        # once grouped, only the group's slot counts; the others are released (T5)
        slots = ([self._cab(row["cab_id"])["departure"]]
                 if row["state"] == "grouped" else self._offered(row["id"]))
        return matching.Req(row["id"], row["destination"], row["direction"],
                            slots, row["handbags"], row["suitcases"],
                            self.score(row["email"]), row["created"])

    def _member_rows(self, cab_id):
        """(request id, email) for each member. `Req` carries no email, so the
        rules that need to credit or penalise a person read it here."""
        return [(r["id"], r["email"]) for r in self.db.query(
            "SELECT id,email FROM requests WHERE cab_id=? AND state='grouped' "
            "ORDER BY id", (cab_id,))]

    def _member_emails(self, cab_id):
        return [e for _, e in self._member_rows(cab_id)]

    def _members(self, cab_id):
        return [self._as_req(r) for r in self.db.query(
            "SELECT * FROM requests WHERE cab_id=? AND state='grouped' "
            "ORDER BY id", (cab_id,))]

    def _waiting(self, destination, direction):
        return [self._as_req(r) for r in self.db.query(
            "SELECT * FROM requests WHERE state='waiting' AND destination=? "
            "AND direction=? ORDER BY id", (destination, direction))]

    def _fixed(self, departure):
        """From REVEAL_BEFORE onwards a group never changes (T8)."""
        return departure - self.clock() <= REVEAL_BEFORE

    # --- grouping (callers hold the lock) -----------------------------
    def _seat(self, rid, cab_id):
        self.db.execute("UPDATE requests SET state='grouped', cab_id=?, "
                        "accepted=0 WHERE id=?", (cab_id, rid))

    def _unseat(self, rid):
        self.db.execute("UPDATE requests SET state='waiting', cab_id=NULL, "
                        "accepted=0 WHERE id=?", (rid,))

    def _place(self, rid):
        """Put a waiting request into a cab if the rules allow (T4-T8).

        For each offered slot, earliest first: join a cab with room; else take
        the place of a less reliable member, who is then placed again; else
        start a new cab with the most reliable waiting requests that fit."""
        row = self._row(rid)
        if row["state"] != "waiting":
            return False
        me = self._as_req(row)
        for slot in me.slots:
            if self._fixed(slot):
                continue
            cabs = [c["id"] for c in self.db.query(
                "SELECT id FROM cabs WHERE destination=? AND direction=? "
                "AND departure=? ORDER BY id",
                (me.destination, me.direction, slot))]
            for cab_id in cabs:
                members = self._members(cab_id)
                if members and matching.fits(members + [me]):
                    self._seat(rid, cab_id)
                    return True
            for cab_id in cabs:
                members = self._members(cab_id)
                if not members:
                    continue
                out = matching.weakest(members)
                rest = [m for m in members if m is not out]
                if me.score > out.score and matching.fits(rest + [me]):
                    self._unseat(out.id)
                    self._seat(rid, cab_id)
                    self._place(out.id)
                    return True
            others = [r for r in self._waiting(me.destination, me.direction)
                      if r.id != rid and slot in r.slots]
            group = matching.fill(me, others)
            if len(group) >= 2:
                cab_id = self.db.insert_returning_id(
                    "INSERT INTO cabs(destination,direction,departure) "
                    "VALUES(?,?,?)", (me.destination, me.direction, slot))
                for r in group:
                    self._seat(r.id, cab_id)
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
            return
        cab = self._cab(cab_id)
        for cand in matching.by_credibility(
                self._waiting(cab["destination"], cab["direction"])):
            if cab["departure"] in cand.slots and matching.fits(members + [cand]):
                self._seat(cand.id, cab_id)
                members.append(cand)

    # --- after the ride: who turned up (T17) ---------------------------
    SETTLE_AFTER = 2 * 60 * 60        # seconds after departure

    def _after_departure(self, cab_id):
        return self.clock() >= self._cab(cab_id)["departure"]

    def confirm_ride(self, email, rid):
        """Say you took the ride. Only once the cab has left."""
        row = self._own(email, rid)
        if row["state"] != "grouped":
            raise Error("you are not in a group")
        if not self._after_departure(row["cab_id"]):
            raise Error("the cab has not left yet")
        with self.lock:
            self.db.execute("UPDATE requests SET rode=1 WHERE id=?", (rid,))
            self.db.commit()
        return "confirmed"

    def report_no_show(self, email, rid, handle):
        """Report a co-rider, named by their relay handle, as not turning up.

        Reporting is by handle so a reporter never needs to know, or reveal, an
        address. A report alone does nothing: it only counts against someone who
        also never confirmed the ride themselves (see `settle`). That is
        deliberate - one rider should not be able to cost another 25 points on
        their word alone.
        """
        row = self._own(email, rid)
        if row["state"] != "grouped":
            raise Error("you are not in a group")
        if not self._after_departure(row["cab_id"]):
            raise Error("the cab has not left yet")
        members = {self._handle(e): e for e in self._member_emails(row["cab_id"])}
        if handle == self._handle(email):
            raise Error("you cannot report yourself")
        if handle not in members:
            raise Error("that handle is not in your cab")
        with self.lock:
            self.db.execute(
                "INSERT OR IGNORE INTO reports(cab_id,reporter,accused) "
                "VALUES(?,?,?)" if self.db.engine == "sqlite" else
                "INSERT INTO reports(cab_id,reporter,accused) VALUES(?,?,?) "
                "ON CONFLICT DO NOTHING",
                (row["cab_id"], self._handle(email), handle))
            self.db.commit()
        return "reported"

    def settle(self, cab_id):
        """Apply the outcome of one ride, once, two hours after departure.

        A member loses points only when both are true: they never confirmed the
        ride, and at least one other member reported them. Requiring both means
        a lone accusation cannot cost anyone anything, and someone who simply
        forgot to confirm is not punished for forgetfulness alone.

        Everyone who did confirm, and was not reported, earns a little back.
        """
        cab = self._cab(cab_id)
        if cab["settled"]:
            return "already settled"
        if self.clock() < cab["departure"] + self.SETTLE_AFTER:
            raise Error("too early to settle this ride")
        accused = {r["accused"] for r in self.db.query(
            "SELECT accused FROM reports WHERE cab_id=?", (cab_id,))}
        for rid_, email in self._member_rows(cab_id):
            row = self._row(rid_)
            handle = self._handle(email)
            score = self.score(email)
            if not row["rode"] and handle in accused:
                new = credibility.after_no_show(score)
            elif row["rode"] and handle not in accused:
                new = credibility.after_rode(score)
            else:
                continue
            with self.lock:
                self.db.execute("UPDATE users SET score=? WHERE email=?",
                                (new, email))
                self.db.commit()
        with self.lock:
            self.db.execute("UPDATE cabs SET settled=1 WHERE id=?", (cab_id,))
            self.db.commit()
        return "settled"

    def settle_due(self):
        """Settle every ride whose two-hour window has passed."""
        done = 0
        for row in self.db.query("SELECT id FROM cabs WHERE settled=0"):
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
        with self.lock:
            row = self._own(email, rid)
            if row["state"] != "grouped":
                raise Error("there is no group to accept yet")
            self.db.execute("UPDATE requests SET accepted=1 WHERE id=?", (rid,))
            self.db.commit()
        return "accepted"

    def cancel(self, email, rid):
        """Free until 2 h before, -10 until 15 min before, then refused (T11)."""
        with self.lock:
            row = self._own(email, rid)
            if row["state"] == "cancelled":
                raise Error("already cancelled")
            if row["state"] == "waiting":
                self.db.execute(
                    "UPDATE requests SET state='cancelled' WHERE id=?", (rid,))
                self.db.commit()
                return "cancelled"
            cab_id = row["cab_id"]
            left = self._cab(cab_id)["departure"] - self.clock()
            if left <= REVEAL_BEFORE:
                raise Error("too close to departure to cancel in the app")
            self.db.execute("UPDATE requests SET state='cancelled', "
                            "cab_id=NULL, accepted=0 WHERE id=?", (rid,))
            if left <= FREE_CANCEL_BEFORE:
                self.db.execute(
                    "UPDATE users SET score=? WHERE email=?",
                    (credibility.after_late_cancel(self.score(email)), email))
            self._refill(cab_id)
            self.db.commit()
        return "cancelled"

    def view(self, email, rid):
        """A student's view of their own request. Co-riders' names and
        contacts appear only once everyone accepted and the slot is within
        15 minutes (T9); never a phone (T10), never money (T13)."""
        row = self._own(email, rid)
        out = {"request": row["id"], "state": row["state"],
               "destination": row["destination"],
               "direction": row["direction"], "slots": self._offered(rid),
               "handbags": row["handbags"], "suitcases": row["suitcases"],
               "accepted": bool(row["accepted"]), "group": None}
        if row["state"] != "grouped":
            return out
        cab = self._cab(row["cab_id"])
        rows = self.db.query(
            "SELECT * FROM requests WHERE cab_id=? AND state='grouped'",
            (row["cab_id"],))
        everyone = all(r["accepted"] for r in rows)
        soon = self._fixed(cab["departure"])
        group = {"departure": cab["departure"], "riders": len(rows),
                 "handbags": sum(r["handbags"] for r in rows),
                 "suitcases": sum(r["suitcases"] for r in rows),
                 "everyone_accepted": everyone, "fixed": soon,
                 "revealed": everyone and soon, "partners": []}
        if group["revealed"]:
            for r in rows:
                if r["id"] != rid:
                    u = self._user(r["email"])
                    group["partners"].append(
                        {"name": u["name"], "contact": self._handle(r["email"])})
        out["group"] = group
        return out

    def my_requests(self, email):
        # Settle any ride whose window has passed. Issue #19 was exactly this
        # gap: close_attendance and decay_all existed but nothing ever called
        # them, so the penalty never actually applied in a running app. Doing
        # it on the read keeps the app free of a scheduler while still making
        # the rule real.
        self.settle_due()
        self._user(email)
        return [self.view(email, r["id"]) for r in self.db.query(
            "SELECT id FROM requests WHERE email=? ORDER BY id DESC", (email,))]
