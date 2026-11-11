"""Storage and the life of a request: post, group, accept, reveal, cancel.

Time is owned by the server. Every rule about "15 minutes before" or "2 hours
before" is derived from the server's own clock - never from anything a client
sends. Tests inject a fake `clock` instead, so they stay deterministic.

A raw phone number is stored (we need something to mask) but never leaves this
module un-masked - see `new_handle` and SPEC T10.
"""
import math
import secrets
import time

from app import checkin, fares, geo, auth, credibility, matching, models, places
from app.db import Database, schema

REVEAL_BEFORE = 15 * 60           # seconds; identities may show, group fixed
FREE_CANCEL_BEFORE = 2 * 60 * 60  # seconds; cancelling earlier is free
MAX_AHEAD = 30 * 24 * 60 * 60     # seconds; no slot further out than this
SESSION_LIFE = 14 * 24 * 60 * 60  # seconds; sign in again after two weeks
MAX_SLOTS = 12                    # times one request may offer (T27)
DIRECTIONS = ("from_campus", "to_campus")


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
    """How many items one page holds (T26): `default` when not asked, never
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
            raise Error(f"one {vehicle} carries at most {limit} {what}")
        out.append(number)
    return tuple(out)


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
        self.db.add_column_if_missing("requests", "party",
                                      "INTEGER NOT NULL DEFAULT 1")
        self.db.add_column_if_missing("requests", "vehicle",
                                      "TEXT NOT NULL DEFAULT 'cab'")
        self.db.add_column_if_missing("users", "handle", "TEXT")
        self.db.add_column_if_missing("requests", "cleared",
                                      "INTEGER NOT NULL DEFAULT 0")
        self.db.add_column_if_missing("requests", "rode",
                                      "INTEGER NOT NULL DEFAULT 0")
        self.db.add_column_if_missing("cabs", "settled",
                                      "INTEGER NOT NULL DEFAULT 0")
        self.db.add_column_if_missing("requests", "checked_in", real_type(self.db))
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
        # score history, chat pages and session clean-up look up
        self.db.add_index("cabs_by_time", "cabs", ["departure"])
        self.db.add_index("cabs_by_place", "cabs",
                          ["destination", "direction", "departure"])
        self.db.add_index("cabs_unsettled", "cabs", ["settled", "departure"])
        self.db.add_index("requests_by_state", "requests", ["state", "id"])
        self.db.add_index("messages_by_cab_time", "messages",
                          ["cab_id", "created", "id"])
        self.db.add_index("score_log_by_email", "score_log",
                          ["email", "created"])
        self.db.add_index("sessions_by_expiry", "sessions", ["expires"])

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
        return {"email": u["email"], "name": u["name"], "score": u["score"],
                "credibility": self.credibility(email)}

    # --- how a score was worked out (#54) -------------------------------
    HISTORY_SHOWN = 20

    def _note(self, email, reason, change, destination):
        self.db.execute(
            "INSERT INTO score_log(email,reason,change,destination,created) "
            "VALUES(?,?,?,?,?)", (email, reason, change, destination,
                                  self.clock()))

    def _set_score(self, email, new, reason, destination):
        """The one way a score changes: write it and record why. The change
        recorded is what was applied, so a reward at the maximum shows as 0
        and the start plus every recorded change is always the score."""
        old = self.score(email)
        self.db.execute("UPDATE users SET score=? WHERE email=?", (new, email))
        self._note(email, reason, new - old, destination)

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
        count = lambda reason: totals.get(reason, (0, 0))[0]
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
        last = self.db.one("SELECT MAX(created) AS t FROM score_log "
                           "WHERE email=?", (email,))
        if last is None or last["t"] is None:
            return
        target = credibility.faded(now_score, self.clock() - last["t"])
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
                     handbags=None, suitcases=None, party=1, vehicle="cab"):
        """A trip with one or more departure slots (T2), its luggage (T3), its
        vehicle and how many people travel on it (T22)."""
        self._user(email)
        self.regroup_due()
        if destination == places.CAMPUS or destination not in places.PLACES:
            raise Error(f"unknown destination: {destination}")
        if direction not in DIRECTIONS:
            raise Error(f"unknown direction: {direction}")
        if handbags is None or suitcases is None:
            raise Error("say how many suitcases and handbags you are carrying")
        party, vehicle = trip_shape(party, vehicle)
        handbags, suitcases = luggage_counts(handbags, suitcases, vehicle)
        try:
            slots = sorted({float(s) for s in (slots or [])})
        except (TypeError, ValueError):
            raise Error("each slot must be a time")
        if not slots:
            raise Error("offer at least one departure slot")
        if len(slots) > MAX_SLOTS:          # every slot is a row (T27)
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
        with self.lock:
            self._refuse_busy_times(email, slots)
            return self._insert_and_place(email, destination, direction,
                                          slots, handbags, suitcases,
                                          party, vehicle)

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
        leaving at the same moment. A cab has one departure time, so trips
        with no time in common can never meet."""
        clash = self._busy_times(email) & set(slots)
        if clash:
            raise Error("you already have a trip at that time; cancel it "
                        "or pick another time")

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

    def _in(self, sql, values, params=()):
        """Rows of `sql` for each of `values`, where `sql` has one `{}` for
        an IN list. Chunked, since SQLite caps the number of parameters."""
        values = list(values)
        out = []
        for i in range(0, len(values), self.CHUNK):
            part = values[i:i + self.CHUNK]
            out.extend(self.db.query(
                sql.format(",".join("?" * len(part))), tuple(params) + tuple(part)))
        return out

    CHUNK = 500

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
        scores = {r["email"]: r["score"] for r in self._in(
            "SELECT email, score FROM users WHERE email IN ({})",
            {r["email"] for r in rows})}
        if scored:
            for e, sc in scores.items():
                if sc < credibility.START:     # only these can fade (T21)
                    scores[e] = self.score(e)
        return [models.Request(
            id=row["id"], email=row["email"], destination=row["destination"],
            direction=row["direction"],
            slots=tuple([departs[row["cab_id"]]] if row["state"] == "grouped"
                        else offered.get(row["id"], [])),
            handbags=row["handbags"], suitcases=row["suitcases"],
            state=row["state"], trip_id=row["cab_id"],
            accepted=bool(row["accepted"]), rode=bool(row["rode"]),
            notice=row["notice"], created=row["created"],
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

    def _waiting(self, destination=None, direction=None, at=None,
                 scored=True, between=None):
        """Waiting requests that can still be matched: those offering `at`,
        or, without `at`, any time still ahead (and in [lo, hi) if
        `between` says so). A request whose every time has passed can never
        be grouped again, and over a term there are thousands of them, so
        they are left out here (docs/scale-review.md). Without a
        destination, every place and direction."""
        where, params = ["state='waiting'"], []
        if destination is not None:
            where.append("destination=? AND direction=?")
            params += [destination, direction]
        if at is not None:
            where.append("id IN (SELECT request_id FROM request_slots "
                         "WHERE departure=?)")
            params.append(at)
        else:
            when, params_ = self._ahead("departure", between)
            where.append("id IN (SELECT request_id FROM request_slots "
                         f"WHERE {when})")
            params += params_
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
    def _seat(self, rid, cab_id):
        self.db.execute("UPDATE requests SET state='grouped', cab_id=?, "
                        "accepted=0 WHERE id=?", (cab_id, rid))

    def _unseat(self, rid):
        self.db.execute("UPDATE requests SET state='waiting', cab_id=NULL, "
                        "accepted=0 WHERE id=?", (rid,))

    def _tell(self, rid, why):
        """Leave a notice on a rider whose group changed under them.

        `why` is what happened; if they were placed again straight away the
        notice says their group moved instead, since that is what they need
        to know. Shown on their trip until they dismiss it."""
        if self._row(rid)["state"] == "grouped":
            why = "moved"
        self.db.execute("UPDATE requests SET notice=? WHERE id=?", (why, rid))

    def dismiss_notice(self, email, rid):
        with self.lock:
            self._own(email, rid)
            self.db.execute("UPDATE requests SET notice=NULL WHERE id=?", (rid,))
            self.db.commit()

    def open_slots(self, email, destination, direction,
                   handbags=0, suitcases=0, party=1, vehicle="cab"):
        """Departure times this student could join right now (T4).

        A time is open when someone else is already going there at that time -
        either a cab with room, or a student still waiting for company - it is
        more than 15 minutes away, and this student's luggage would still fit.

        Only counts are returned. Never a name, handle or address, so browsing
        tells nobody who they would ride with (T9). Joining is just posting a
        request with that one time; the usual placing rules then seat them, so
        credibility ordering still applies (T7, T8).
        """
        self.regroup_due()
        self._user(email)
        if destination not in places.PLACES or destination == places.CAMPUS:
            raise Error(f"unknown destination: {destination}")
        if direction not in DIRECTIONS:
            raise Error(f"unknown direction: {direction}")
        party, vehicle = trip_shape(party, vehicle)
        handbags, suitcases = luggage_counts(handbags, suitcases, vehicle)
        me = matching.Req(0, destination, direction, (), handbags, suitcases,
                          party=party, vehicle=vehicle)
        cabs, waiting = self._open_candidates(destination, direction)
        return self._open_times(email, me,
                                cabs.get((destination, direction), []),
                                waiting.get((destination, direction), []))

    def _open_candidates(self, destination=None, direction=None,
                         between=None):
        """Everything someone could join, in a fixed number of queries: cabs
        still ahead with their members, and waiting requests with a time
        still ahead, each keyed by (destination, direction), in id order.
        Without a destination, every place and direction (T24); with
        `between` = (lo, hi), only departures in [lo, hi) (T26)."""
        where, params = self._ahead("departure", between)
        if destination is not None:
            where += " AND destination=? AND direction=?"
            params += [destination, direction]
        cabs = self.db.query(
            "SELECT id, destination, direction, departure FROM cabs "
            f"WHERE {where} ORDER BY id", params)
        members = {}
        for m in self._as_reqs(self.db.query(
                "SELECT * FROM requests WHERE state='grouped' AND cab_id IN "
                f"(SELECT id FROM cabs WHERE {where}) ORDER BY id", params),
                scored=False):              # the score plays no part here
            members.setdefault(m.trip_id, []).append(m)
        by_place = {}
        for c in cabs:
            by_place.setdefault((c["destination"], c["direction"]), []).append(
                (c["departure"], members.get(c["id"], [])))
        waiting = {}
        for r in self._waiting(destination, direction, scored=False,
                               between=between):
            waiting.setdefault((r.destination, r.direction), []).append(r)
        return by_place, waiting

    def _open_times(self, email, me, cabs, waiting, between=None):
        """The open times for `me` at one destination and direction, from
        what `_open_candidates` loaded: the rule `open_slots` describes.
        A time depends only on the cabs and waiting riders at that time, so
        a window of times (`between`) is worked out exactly on its own."""
        cap = matching.VEHICLES[me.vehicle]
        found = {}
        # cabs with a seat left
        for d, members in cabs:
            if self._fixed(d) or d <= self.clock():
                continue
            if any(m.email == email for m in members):
                continue
            if members and matching.fits(members + [me]):
                found[d] = max(found.get(d, []), members, key=len)
        # students waiting alone who offered this time
        for r in waiting:
            if r.email == email:
                continue
            for d in r.slots:
                if self._fixed(d) or d <= self.clock() or d in found:
                    continue
                if between and not between[0] <= d < between[1]:
                    continue
                if matching.fits([r, me]):
                    found[d] = [r]
        out = []
        for d, members in sorted(found.items()):
            out.append({
                "departure": d,
                "riders": matching.people(members),      # people, not requests
                "vehicle": me.vehicle,
                "seats_left": cap["seats"] - matching.people(members) - me.party,
                "suitcases_left": cap["suitcases"]
                    - sum(m.suitcases for m in members) - me.suitcases,
                "handbags_left": cap["handbags"]
                    - sum(m.handbags for m in members) - me.handbags})
        return out

    FEED_PAGE = 50              # rides per page of the feed (T26)
    FEED_PAGE_MAX = 200
    FEED_WINDOW = 6 * 60 * 60   # seconds of departures a page first looks at

    def browse(self, email, direction=None):
        """Every ride this student could join right now, everywhere (T24).

        The front page's feed: for each destination, direction and vehicle,
        the open times by the rule of `open_slots`, for one person with no
        luggage. Like `open_slots`, only counts:
        how many are going and the room left, never who (T9). Times the
        student already holds on a live trip are left out, since joining
        them would be refused (T5). Each ride carries the fare share one more
        person would pay (T19). Soonest first.

        Every place is loaded in one go: asking `open_slots` forty times read
        every cab and waiting request forty times (docs/scale-review.md).
        """
        self.regroup_due()
        self._user(email)
        if direction is not None and direction not in DIRECTIONS:
            raise Error(f"unknown direction: {direction}")
        return self._feed(email, direction)

    def _feed(self, email, direction, between=None):
        """`browse`'s rides, only those leaving in [lo, hi) with `between`."""
        busy = self._busy_times(email)
        cabs, waiting = self._open_candidates(between=between)
        km = {}
        rides = []
        for way in ([direction] if direction else DIRECTIONS):
            for place in places.PLACES:
                if place == places.CAMPUS:
                    continue
                for vehicle in matching.VEHICLES:
                    me = matching.Req(0, place, way, (), 0, 0, party=1,
                                      vehicle=vehicle)
                    for s in self._open_times(email, me,
                                              cabs.get((place, way), []),
                                              waiting.get((place, way), []),
                                              between):
                        if s["departure"] in busy:
                            continue
                        going = s["riders"]
                        if place not in km:
                            km[place] = self.route_km(place)
                        rides.append({
                            "destination": place, "direction": way,
                            "vehicle": vehicle, "departure": s["departure"],
                            "going": going,
                            "seats": matching.VEHICLES[vehicle]["seats"],
                            "seats_free": s["seats_left"] + 1,
                            "suitcases_free": s["suitcases_left"],
                            "handbags_free": s["handbags_left"],
                            # what you would pay joining alone: the last seat
                            "fare": fares.estimate(km[place][0], going + 1,
                                                   km[place][1], going, 1)})
        rides.sort(key=self._ride_key)
        return rides

    @staticmethod
    def _ride_key(r):
        """Soonest first, then by place; direction and vehicle in the order
        the feed always listed them, so each ride has one place in the feed
        and a page can say where it stopped (T26)."""
        return (r["departure"], r["destination"],
                DIRECTIONS.index(r["direction"]),
                list(matching.VEHICLES).index(r["vehicle"]))

    def browse_page(self, email, direction=None, limit=None, after=None):
        """One page of `browse` (T26): at most `limit` rides (FEED_PAGE
        unless asked, never more than FEED_PAGE_MAX) after the cursor
        `after`, and `next`, the cursor for the following page, or None
        when this is the last.

        The cursor names the last ride shown, not a position, so a ride
        filling up or appearing between two pages never makes the feed skip
        or repeat one.

        Only as far ahead as the page needs is worked out: a window of
        departures from the cursor on, widened until it holds more than a
        page or reaches the last departure anyone holds. The rides at one
        time never depend on other times, so the page is the same as
        cutting it from the whole feed."""
        limit = page_size(limit, self.FEED_PAGE, self.FEED_PAGE_MAX)
        mark = self._ride_mark(after) if after else None
        self.regroup_due()
        self._user(email)
        if direction is not None and direction not in DIRECTIONS:
            raise Error(f"unknown direction: {direction}")
        last = max([r["t"] or 0 for r in self.db.query(
            "SELECT MAX(departure) AS t FROM cabs UNION ALL "
            "SELECT MAX(departure) AS t FROM request_slots")] + [0])
        lo = max(self.clock(), mark[0] if mark else 0)
        span = self.FEED_WINDOW
        while True:
            hi = lo + span
            rides = self._feed(email, direction, (lo, hi))
            if mark is not None:
                rides = [r for r in rides if self._ride_key(r) > mark]
            if len(rides) > limit or hi > last:
                break
            span *= 4
        page = rides[:limit]
        return {"rides": page,
                "next": (f"{page[-1]['departure']!r}~{page[-1]['destination']}"
                         f"~{page[-1]['direction']}~{page[-1]['vehicle']}"
                         if len(rides) > limit else None)}

    @classmethod
    def _ride_mark(cls, cursor):
        try:
            departure, place, way, vehicle = str(cursor).split("~")
            departure = float(departure)
            if not math.isfinite(departure):
                raise ValueError
            return cls._ride_key({"departure": departure, "destination": place,
                                  "direction": way, "vehicle": vehicle})
        except ValueError:
            raise Error("that is not a page of the feed")

    def join_time(self, email, destination, direction, departure,
                  handbags=0, suitcases=0, party=1, vehicle="cab"):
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
        with self.lock:
            still_open = {o["departure"] for o in self.open_slots(
                email, destination, direction, handbags, suitcases,
                party, vehicle)}
            if departure not in still_open:
                raise Error("That ride just filled. Pick another time.")
            self._refuse_busy_times(email, [departure])
            return self._insert_and_place(email, destination, direction,
                                          [departure], handbags, suitcases,
                                          party, vehicle)

    def _place(self, rid):
        """Put a waiting request into a cab if the rules allow (T4-T8).

        For each offered slot, earliest first: join a cab with room; else take
        the place of a less reliable member, who is then placed again; else
        start a new cab with the most reliable waiting requests that fit."""
        row = self._row(rid)
        if row["state"] != "waiting":
            return False
        me = self._as_req(row)
        mine = row["email"]
        for slot in me.slots:
            if self._fixed(slot):
                continue
            # never a trip this student is already in (T5); the posting check
            # stops this, but a displaced request is placed again from here
            trips = [self.trip(c["id"]) for c in self.db.query(
                "SELECT id FROM cabs WHERE destination=? AND direction=? "
                "AND departure=? ORDER BY id",
                (me.destination, me.direction, slot))]
            trips = [t for t in trips if not t.has_student(mine)]
            cabs = [t.id for t in trips]
            for trip in trips:
                if trip.members and trip.can_take(me):
                    self._seat(rid, trip.id)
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
                    self._tell(out.id, "displaced")
                    return True
            others, seen = [], {mine}
            for r in matching.by_credibility(
                    self._waiting(me.destination, me.direction, slot)):
                email = self._row(r.id)["email"]
                if r.id != rid and slot in r.slots and email not in seen:
                    others.append(r)
                    seen.add(email)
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
                self._tell(m.id, "partner_left")
            return
        trip = self.trip(cab_id)
        for cand in matching.by_credibility(
                self._waiting(trip.destination, trip.direction,
                               trip.departure)):
            if trip.can_take(cand):           # the one seating rule, on Trip
                self._seat(cand.id, cab_id)
                trip.members.append(cand)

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
        row = self._own(email, rid)
        if row["state"] != "grouped":
            raise Error("you are not in a group yet")
        if not isinstance(body, str) or not body.strip():
            raise Error("a message cannot be empty")
        body = body.strip()
        if len(body) > self.MESSAGE_MAX:
            raise Error(f"a message cannot be longer than {self.MESSAGE_MAX} characters")
        with self.lock:
            self.db.execute(
                "INSERT INTO messages(cab_id,sender,body,created) VALUES(?,?,?,?)",
                (row["cab_id"], self._handle(email), body, self.clock()))
            self.db.commit()
        return "sent"

    def messages(self, email, rid):
        """Every message in this rider's group, oldest first.

        Only a member of the cab can read them (T12). Each message says whether
        the reader sent it, so the page can show it as theirs without the
        server ever naming an address.
        """
        return self.messages_page(email, rid, limit=None)["messages"]

    CHAT_PAGE = 50              # latest messages per page over HTTP (T26)
    CHAT_PAGE_MAX = 200

    def messages_page(self, email, rid, limit=CHAT_PAGE, before=None):
        """The latest `limit` messages of this rider's group (all of them
        with limit=None), oldest first, before the cursor `before`; `older`
        is the cursor for the page before these, or None (T26). Same rules
        as `messages`."""
        row = self._own(email, rid)
        if row["state"] != "grouped":
            return {"messages": [], "older": None}
        if limit is not None:
            limit = page_size(limit, self.CHAT_PAGE, self.CHAT_PAGE_MAX)
        where, params = "cab_id=?", [row["cab_id"]]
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
        mine = self._handle(email)
        return {"messages": [{"id": m["id"], "from": m["sender"],
                              "mine": m["sender"] == mine,
                              "body": m["body"], "at": m["created"]}
                             for m in rows],
                "older": (f"{rows[0]['created']!r}~{rows[0]['id']}"
                          if more else None)}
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
        members = {self._handle(e): e for e in self._member_emails(row["cab_id"])}
        if handle == self._handle(email):
            raise Error("you cannot report yourself")
        if handle not in members:
            raise Error("that handle is not in your cab")
        theirs = self.db.one(
            "SELECT checked_in FROM requests WHERE cab_id=? AND email=? "
            "AND state='grouped'", (row["cab_id"], members[handle]))
        if theirs and theirs["checked_in"]:
            raise Error("they checked in at the pickup point")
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
        # One transaction for the check and every write. The server is
        # threaded and every read of /requests settles due rides, so two
        # reads at once both found the ride unsettled and both applied it.
        with self.lock:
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
                if row["checked_in"]:
                    accused.discard(handle)    # GPS beats a report (T18)
                if not row["rode"] and handle in accused:
                    new, why = credibility.after_no_show(score), "no_show"
                elif row["rode"] and handle not in accused:
                    new, why = credibility.after_rode(score), "rode"
                else:
                    continue
                self._set_score(email, new, why, row["destination"])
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
                "SELECT destination, direction, departure FROM cabs "
                "WHERE settled=0 AND departure > ? AND departure <= ?",
                (now, now + REVEAL_BEFORE)):
            due.add((r["destination"], r["direction"], r["departure"]))
        for r in self.db.query(
                "SELECT q.destination, q.direction, s.departure "
                "FROM requests q JOIN request_slots s ON s.request_id = q.id "
                "WHERE q.state='waiting' AND s.departure > ? "
                "AND s.departure <= ?", (now, now + REVEAL_BEFORE)):
            due.add((r["destination"], r["direction"], r["departure"]))
        done = 0
        for key in sorted(due, key=lambda k: k[2]):
            done += self._regroup(*key)
        return done

    def _regroup(self, destination, direction, departure):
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
                "SELECT id FROM cabs WHERE destination=? AND direction=? "
                "AND departure=? ORDER BY id",
                (destination, direction, departure))]
            seated = [m for c in cab_ids for m in self._members(c)]
            waiting = [w for w in self._waiting(destination, direction,
                                                departure)
                       if departure in w.slots]
            # one student holds at most one seat at a time (T5)
            riders, seen = [], set()
            for r in seated + waiting:
                if r.email not in seen:
                    seen.add(r.email)
                    riders.append(r)
            groups, unmatched = matching.regroup(riders)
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
                        "VALUES(?,?,?)", (destination, direction, departure))
                for i in ids:
                    placed[i] = cab
            for r in riders:
                cab = placed.get(r.id)
                if cab is None:
                    if r.id in before:
                        self._unseat(r.id)
                        self._tell(r.id, "partner_left")
                    continue
                if r.id in before:
                    # still riding at this time: acceptance carries over,
                    # it was for the time, never for the people (T4)
                    self.db.execute("UPDATE requests SET cab_id=? WHERE id=?",
                                    (cab, r.id))
                    mates = {i for i, c in placed.items() if c == cab}
                    if mates != mates_before[r.id]:
                        self.db.execute("UPDATE requests SET notice="
                                        "'regrouped' WHERE id=?", (r.id,))
                else:
                    self._seat(r.id, cab)
            return 1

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
                # free: nobody was depending on this trip yet (T11)
                self._note(email, "cancel_waiting", 0, row["destination"])
                self.db.commit()
                return "cancelled"
            cab_id = row["cab_id"]
            left = self._cab(cab_id)["departure"] - self.clock()
            if left <= REVEAL_BEFORE:
                raise Error("too close to departure to cancel in the app")
            self.db.execute("UPDATE requests SET state='cancelled', "
                            "cab_id=NULL, accepted=0 WHERE id=?", (rid,))
            if left <= FREE_CANCEL_BEFORE:
                self._set_score(
                    email, credibility.after_late_cancel(self.score(email)),
                    "late_cancel", row["destination"])
            else:
                self._note(email, "cancel_early", 0, row["destination"])
            self._refill(cab_id)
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
                 "revealed": everyone and soon, "partners": [],
                 # after the ride (T17): what the page needs to offer
                 # "I took this ride" and "Didn't turn up"
                 "departed": self.clock() >= cab["departure"],
                 "rode": bool(row["rode"]), "settled": bool(cab["settled"]),
                 "co_riders": []}
        if group["departed"]:
            mine = self._handle(email)
            reported = {r["accused"] for r in self.db.query(
                "SELECT accused FROM reports WHERE cab_id=? AND reporter=?",
                (row["cab_id"], mine))}
            # handles only: they carry nothing about the account (T9, T10)
            for r in rows:
                if r["id"] != rid:
                    handle = self._handle(r["email"])
                    group["co_riders"].append(
                        {"contact": handle, "reported": handle in reported})
        if group["revealed"]:
            for r in rows:
                if r["id"] != rid:
                    u = self._user(r["email"])
                    group["partners"].append(
                        {"name": u["name"], "contact": self._handle(r["email"])})
        out["group"] = group
        return out

    # --- distance and fare estimates (T19) -----------------------------
    def route_km(self, place):
        """(road km between campus and `place`, where the number came from).

        The maps service's answer once `warm_routes` has fetched it; until
        then, or if it never answers, a straight-line estimate. A request is
        never kept waiting on the network.

        Every feed row and trip card needs one, so the dozen rows are kept
        in memory for ROUTES_FRESH seconds rather than read each time; this
        process's `warm_routes` drops the copy at once, another instance's
        shows within that time (docs/scale-review.md).
        """
        kept = self._routes
        if kept is None or time.monotonic() - kept[0] > self.ROUTES_FRESH:
            kept = self._routes = (time.monotonic(), {
                r["place"]: (r["km"], r["source"])
                for r in self.db.query("SELECT place, km, source FROM routes")})
        if place in kept[1]:
            return kept[1][place]
        return geo.estimate_km(places.coords(places.CAMPUS),
                               places.coords(place)), "estimate"

    ROUTES_FRESH = 60.0         # seconds a read of the routes table is kept
    _routes = None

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
                self._routes = None
        return missing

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
        return {"road_distances": have,
                "stops": len([p for p in places.PLACES if p != places.CAMPUS]),
                "lookup_started": geo.STATUS["started"],
                "server": geo.STATUS["server"],
                "last_error": geo.STATUS["last_error"]}

    def fare(self, place, riders, seat=0, people=1):
        km, source = self.route_km(place)
        return fares.estimate(km, riders, source, seat, people)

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

        `past` comes in pages (T26): with `past_limit`, at most that many,
        newest first, after the cursor `past_before`; `past_next` is the
        cursor for the older ones, or None. Without it, every past trip.
        """
        self.regroup_due()
        self.settle_due()
        self._user(email)
        now = self.clock()
        # When each live, uncleared request leaves: its cab's time once
        # grouped, its last offered time while waiting. Read as bare numbers
        # first, so only the cards actually shown are built: the past only
        # grows, and building every card read the whole history (T26).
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
        is_past = lambda r: (now >= when.get(r["id"], 0)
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
                # the cursor for older past trips, or None (T26)
                "past_next": (f"{when.get(last['id'], 0)!r}~{last['id']}"
                              if last else None)}

    PAST_PAGE = 20              # past trips per page over HTTP (T26)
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
        alone = self.fare(req.destination, 1)
        return {"request": req.id, "destination": req.destination,
                "fare": {**alone, "full_cab_share": fares.split(
                    alone["total"],
                    matching.VEHICLES[req.vehicle]["seats"])[-1]},
                "direction": req.direction, "slots": list(req.slots),
                "over": all(s <= self.clock() for s in req.slots),
                "handbags": req.handbags, "suitcases": req.suitcases,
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
        handles = {r["email"]: r["handle"] for r in self._in(
            "SELECT email, handle FROM users WHERE email IN ({})",
            {r["email"] for r in rows} | {email}) if r["handle"]}
        handle = lambda e: handles.get(e) or self._handle(e)   # noqa: E731
        reported = {}
        for r in self._in("SELECT cab_id, accused FROM reports WHERE "
                          "reporter=? AND cab_id IN ({})", cab_ids,
                          (handle(email),)):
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
        revealed = trip.everyone_accepted and fixed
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
                rider["contact"] = handle(m.email)
            if not you and revealed:
                rider["name"] = self.student(m.email).name
            if not you and departed:
                rider["reported"] = rider["contact"] in reported
            rider["checked_in"] = bool(checked.get(m.id))
            riders.append(rider)
        # seats are people (T22): mine start after everyone posted before me
        seat = sum(m.party for m in trip.members if m.id < mine.id)
        return {"trip": trip.id, "request": mine.id,
                "fare": self.fare(trip.destination, trip.riders, seat,
                                  mine.party),
                "checkin": self._checkin_card(
                    {"checked_in": checked.get(mine.id),
                     "destination": trip.destination,
                     "direction": trip.direction},
                    {"departure": trip.departure}),
                "destination": trip.destination, "direction": trip.direction,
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
        # A page at a time (T26): at most `limit` (every one with None),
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
