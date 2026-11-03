"""Storage and the slot lifecycle.

Times are passed in as `minutes_to_departure` rather than read from the clock,
so every rule about T-15 or the check-in window is testable without waiting.

A raw phone number is stored (we need something to mask) but never leaves this
module un-masked - see `mask_contact` and SPEC S14.
"""
import hashlib
import math
import sqlite3
import threading
from app import auth, credibility, fares, matching, places

FREEZE_MIN = 15           # grouping freezes and identities reveal here
CHECKIN_OPEN = 10         # T-10
CHECKIN_CLOSE = -10       # T+10 (negative = after departure)

# UNVERIFIED placeholder - the real Jaiswal mess coordinates must be measured
# on site before this is trusted (SPEC, Pickup point).
PICKUP = (23.2156, 72.6369)
PICKUP_RADIUS_M = 100.0


class Error(Exception):
    pass


def mask_contact(email):
    """A per-app relay handle. Never the real number (SPEC S14)."""
    digest = hashlib.sha256(email.encode()).hexdigest()
    return f"relay-{digest[:8]}@share.iitgn"


def metres_between(a, b):
    """Great-circle metres between two (lat, lon) points."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * 6371000.0 * math.asin(math.sqrt(h))


class Store:
    def __init__(self, path=":memory:"):
        # the HTTP server answers on worker threads, so the connection
        # must be usable off the creating thread; writes take the lock
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            email TEXT PRIMARY KEY, name TEXT NOT NULL,
            phone TEXT NOT NULL, score REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS slots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            direction TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
            frozen INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS members (
            slot_id INTEGER NOT NULL, email TEXT NOT NULL,
            destination TEXT NOT NULL, vehicle_pref TEXT NOT NULL,
            handbags INTEGER NOT NULL, suitcases INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'joined', grp INTEGER,
            PRIMARY KEY (slot_id, email));
        """)

    # --- users -------------------------------------------------------
    def sign_in(self, token, verifier):
        who = auth.verify_token(token, verifier)
        self.db.execute(
            "INSERT OR IGNORE INTO users(email,name,phone,score) VALUES(?,?,?,?)",
            (who["email"], who["name"] or who["email"].split("@")[0],
             "0000000000", credibility.START))
        self.db.commit()
        return who["email"]

    def _require_user(self, email):
        row = self.db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if row is None:
            raise Error("no session: sign in with a verified IITGN account")
        return row

    def score(self, email):
        return self._require_user(email)["score"]

    def adjust(self, email, event):
        row = self._require_user(email)
        self.db.execute("UPDATE users SET score=? WHERE email=?",
                        (credibility.apply_event(row["score"], event), email))
        self.db.commit()

    def decay_all(self, weeks=1):
        for row in self.db.execute("SELECT email,score FROM users").fetchall():
            self.db.execute("UPDATE users SET score=? WHERE email=?",
                            (credibility.decay(row["score"], weeks), row["email"]))
        self.db.commit()

    # --- slots -------------------------------------------------------
    def create_slot(self, email, destination, direction="from_campus",
                    vehicle_pref="any", handbags=0, suitcases=0):
        self._require_user(email)
        if destination not in places.PLACES or destination == places.CAMPUS:
            raise Error(f"unknown destination: {destination}")
        cur = self.db.execute("INSERT INTO slots(direction) VALUES(?)", (direction,))
        slot_id = cur.lastrowid
        self._add_member(slot_id, email, destination, vehicle_pref, handbags, suitcases)
        self.db.commit()
        return slot_id

    def _add_member(self, slot_id, email, destination, vehicle_pref,
                    handbags, suitcases):
        if self.db.execute("SELECT 1 FROM members WHERE email=? AND state='joined'",
                           (email,)).fetchone():
            raise Error("already in a slot")
        self.db.execute(
            "INSERT INTO members(slot_id,email,destination,vehicle_pref,"
            "handbags,suitcases) VALUES(?,?,?,?,?,?)",
            (slot_id, email, destination, vehicle_pref, handbags, suitcases))

    def join_slot(self, email, slot_id, destination, vehicle_pref="any",
                  handbags=0, suitcases=0):
        self._require_user(email)
        slot = self.slot(slot_id)
        if slot["frozen"]:
            raise Error("slot is frozen")
        if destination not in places.PLACES or destination == places.CAMPUS:
            raise Error(f"unknown destination: {destination}")
        self._add_member(slot_id, email, destination, vehicle_pref, handbags, suitcases)
        self.db.commit()
        return slot_id

    def slot(self, slot_id):
        row = self.db.execute("SELECT * FROM slots WHERE id=?", (slot_id,)).fetchone()
        if row is None:
            raise Error("no such slot")
        return row

    def members(self, slot_id, state="joined"):
        return self.db.execute(
            "SELECT * FROM members WHERE slot_id=? AND state=?",
            (slot_id, state)).fetchall()

    def _riders(self, slot_id):
        out = []
        for m in self.members(slot_id):
            out.append(matching.Rider(
                m["email"], m["destination"], self.slot(slot_id)["direction"],
                m["vehicle_pref"], m["handbags"], m["suitcases"],
                self.score(m["email"])))
        return out

    # --- grouping ----------------------------------------------------
    def grouping(self, slot_id):
        """Provisional grouping while the slot is open (SPEC S23)."""
        if self.slot(slot_id)["frozen"]:
            return self._frozen_groups(slot_id)
        return [[r.id for r in g] for g in matching.group_riders(self._riders(slot_id))]

    def freeze(self, slot_id):
        """The single re-optimisation at T-15, then no further change."""
        if self.slot(slot_id)["frozen"]:
            return self._frozen_groups(slot_id)
        groups = matching.reoptimise(self._riders(slot_id))
        for n, group in enumerate(groups):
            for r in group:
                self.db.execute("UPDATE members SET grp=? WHERE slot_id=? AND email=?",
                                (n, slot_id, r.id))
        unmatched = any(len(g) == 1 for g in groups)
        self.db.execute("UPDATE slots SET frozen=1,status=? WHERE id=?",
                        ("unmatched" if unmatched and len(groups) == 1 else "matched",
                         slot_id))
        self.db.commit()
        return [[r.id for r in g] for g in groups]

    def _frozen_groups(self, slot_id):
        rows = self.db.execute(
            "SELECT email,grp FROM members WHERE slot_id=? AND state='joined' "
            "ORDER BY grp", (slot_id,)).fetchall()
        out = {}
        for r in rows:
            out.setdefault(r["grp"], []).append(r["email"])
        return list(out.values())

    # --- what a rider may see ----------------------------------------
    def view(self, email, slot_id, minutes_to_departure):
        """A rider's view. Identities stay hidden until T-15 (SPEC S12/S13)."""
        me = self.db.execute(
            "SELECT * FROM members WHERE slot_id=? AND email=?",
            (slot_id, email)).fetchone()
        if me is None:
            raise Error("not your slot")
        revealed = minutes_to_departure <= FREEZE_MIN
        groups = self._frozen_groups(slot_id) if self.slot(slot_id)["frozen"] \
            else self.grouping(slot_id)
        mine = next((g for g in groups if email in g), [email])
        others = [e for e in mine if e != email]

        out = {"slot": slot_id, "destination": me["destination"],
               "status": "unmatched" if len(mine) == 1 else "matched",
               "revealed": revealed, "partners": []}
        if not revealed:
            out["partners"] = [{"hidden": True} for _ in others]
            return out
        for e in others:
            u = self._require_user(e)
            out["partners"].append({"name": u["name"], "contact": mask_contact(e)})
        riders = [(m["email"], m["destination"])
                  for m in self.members(slot_id) if m["email"] in mine]
        vehicle = matching.feasible([r for r in self._riders(slot_id) if r.id in mine])
        if vehicle and len(mine) > 1:
            out["fares"] = fares.savings(riders, vehicle)
            out["vehicle"] = vehicle
        return out

    # --- cancelling and attendance -----------------------------------
    def cancel(self, email, slot_id, minutes_to_departure):
        me = self.db.execute("SELECT * FROM members WHERE slot_id=? AND email=?",
                             (slot_id, email)).fetchone()
        if me is None:
            raise Error("not your slot")
        self.db.execute("UPDATE members SET state='cancelled' WHERE slot_id=? AND email=?",
                        (slot_id, email))
        self.db.commit()
        self.adjust(email, credibility.cancel_event(minutes_to_departure))
        return "cancelled"

    def check_in(self, email, slot_id, lat, lon, accuracy_m, minutes_to_departure):
        """GPS check-in at the pickup point (SPEC S19)."""
        me = self.db.execute("SELECT * FROM members WHERE slot_id=? AND email=?",
                             (slot_id, email)).fetchone()
        if me is None:
            raise Error("not your slot")
        if not (CHECKIN_CLOSE <= minutes_to_departure <= CHECKIN_OPEN):
            raise Error("outside the check-in window")
        if accuracy_m > PICKUP_RADIUS_M:
            raise Error("GPS accuracy too poor to confirm the pickup point")
        if metres_between((lat, lon), PICKUP) > PICKUP_RADIUS_M:
            raise Error("not at the pickup point")
        self.db.execute("UPDATE members SET state='attended' WHERE slot_id=? AND email=?",
                        (slot_id, email))
        self.db.commit()
        self.adjust(email, "ride_completed")
        return "attended"

    def close_attendance(self, slot_id):
        """After T+10: anyone still only 'joined' never checked in."""
        for m in self.members(slot_id):
            self.db.execute("UPDATE members SET state='no_show' WHERE slot_id=? AND email=?",
                            (slot_id, m["email"]))
            self.adjust(m["email"], "no_show")
        self.db.commit()
