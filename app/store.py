"""Storage and the slot lifecycle.

Time is owned by the server. A slot stores its departure as an epoch second,
and every rule about T-15 or the check-in window is derived from the server's
own clock - never from anything a client sends. Tests inject a fake `clock`
instead, so they stay deterministic without handing time back to the caller.

A raw phone number is stored (we need something to mask) but never leaves this
module un-masked - see `mask_contact` and SPEC S14.
"""
import hashlib
import math
import time

from app import auth, credibility, fares, matching, places
from app.db import Database, schema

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
    def __init__(self, url=None, clock=time.time):
        """`url` picks the engine: a postgres:// URL in deployment, SQLite
        otherwise. See app/db.py - nothing here knows which it is."""
        self.db = Database(url)
        self.lock = self.db.lock
        self.clock = clock
        self.db.script(schema(self.db))
        
    # --- time, owned here --------------------------------------------
    def minutes_to(self, slot_id):
        """Minutes until this slot departs, from the server's clock."""
        return (self.slot(slot_id)["departure"] - self.clock()) / 60.0

    # --- users -------------------------------------------------------
    def sign_in(self, token, verifier=None):
        who = auth.verify_token(token, verifier)
        with self.lock:
            self.db.execute(
                "INSERT OR IGNORE INTO users(email,name,phone,score) VALUES(?,?,?,?)",
                (who["email"], who["name"] or who["email"].split("@")[0],
                 "0000000000", credibility.START))
            self.db.commit()
        return who["email"]

    def _require_user(self, email):
        row = self.db.one("SELECT * FROM users WHERE email=?", (email,))
        if row is None:
            raise Error("no session: sign in with a verified IITGN account")
        return row

    def score(self, email):
        return self._require_user(email)["score"]

    def adjust(self, email, event):
        row = self._require_user(email)
        with self.lock:
            self.db.execute("UPDATE users SET score=? WHERE email=?",
                            (credibility.apply_event(row["score"], event), email))
            self.db.commit()

    def decay_all(self, weeks=1):
        with self.lock:
            for row in self.db.query("SELECT email,score FROM users"):
                self.db.execute("UPDATE users SET score=? WHERE email=?",
                                (credibility.decay(row["score"], weeks), row["email"]))
            self.db.commit()

    # --- slots -------------------------------------------------------
    def create_slot(self, email, destination, departure, direction="from_campus",
                    vehicle_pref="any", handbags=0, suitcases=0):
        """`departure` is an epoch second. It must be in the future."""
        self._require_user(email)
        if destination not in places.PLACES or destination == places.CAMPUS:
            raise Error(f"unknown destination: {destination}")
        if departure - self.clock() <= FREEZE_MIN * 60:
            raise Error("departure must be more than 15 minutes away")
        with self.lock:
            slot_id = self.db.insert_returning_id(
                "INSERT INTO slots(direction,departure) VALUES(?,?)",
                (direction, float(departure)))
            self._add_member(slot_id, email, destination, vehicle_pref,
                             handbags, suitcases)
            self.db.commit()
        return slot_id

    def _add_member(self, slot_id, email, destination, vehicle_pref,
                    handbags, suitcases):
        if self.db.one("SELECT 1 FROM members WHERE email=? AND state='joined'",
                       (email,)):
            raise Error("already in a slot")
        self.db.execute(
            "INSERT INTO members(slot_id,email,destination,vehicle_pref,"
            "handbags,suitcases) VALUES(?,?,?,?,?,?)",
            (slot_id, email, destination, vehicle_pref, handbags, suitcases))

    def join_slot(self, email, slot_id, destination, vehicle_pref="any",
                  handbags=0, suitcases=0):
        self._require_user(email)
        self.tick(slot_id)          # a slot past T-15 is frozen before anyone joins
        if self.slot(slot_id)["frozen"]:
            raise Error("slot is frozen")
        if destination not in places.PLACES or destination == places.CAMPUS:
            raise Error(f"unknown destination: {destination}")
        with self.lock:
            self._add_member(slot_id, email, destination, vehicle_pref,
                             handbags, suitcases)
            self.db.commit()
        return slot_id

    def slot(self, slot_id):
        row = self.db.one("SELECT * FROM slots WHERE id=?", (slot_id,))
        if row is None:
            raise Error("no such slot")
        return row

    def open_slots(self):
        self.tick_all()
        # a slot's headline destination is whoever opened it; riders joining
        # may be dropped earlier along the same route
        return self.db.query(
            "SELECT s.id, s.direction, s.departure, s.status, "
            "       (SELECT m.destination FROM members m "
            "        WHERE m.slot_id = s.id AND m.state = 'joined' "
            "        LIMIT 1) AS destination, "
            "       (SELECT COUNT(*) FROM members m2 "
            "        WHERE m2.slot_id = s.id AND m2.state = 'joined') AS riders "
            "FROM slots s WHERE s.frozen = 0")

    def search(self, email, destination, direction="from_campus",
               vehicle_pref="any", handbags=0, suitcases=0,
               within_minutes=None):
        """Open slots this rider could actually join, cheapest share first.

        Every slot is tested by building the group that *would* exist and
        running the same feasibility rules the matcher uses - so a slot is only
        offered if joining it would really work. Slots that cannot take this
        rider are still returned, with the reason, because "no auto has room
        for your suitcase" is more useful than an empty list.
        """
        places.check(destination)
        self.tick_all()
        me = matching.Rider(email, destination, direction, vehicle_pref,
                            handbags, suitcases, self.score(email))
        out = []
        for row in self.open_slots():
            slot_id = row["id"]
            if self.db.one("SELECT 1 FROM members WHERE slot_id=? AND email=?",
                           (slot_id, email)):
                continue                       # already in it
            minutes = self.minutes_to(slot_id)
            if within_minutes is not None and minutes > within_minutes:
                continue
            existing = self._riders(slot_id)
            if not existing:
                continue
            entry = {"slot": slot_id, "departure": row["departure"],
                     "minutes_away": round(minutes),
                     "destination": row["destination"],
                     "riders": len(existing), "joinable": False, "reason": None}

            if row["direction"] != direction:
                entry["reason"] = "goes the other way"
            else:
                vehicle = matching.feasible(existing + [me])
                if vehicle is None:
                    entry["reason"] = self._why_not(existing, me)
                else:
                    group = [(r.id, r.destination) for r in existing] + \
                            [(email, destination)]
                    money = fares.savings(group, vehicle)[email]
                    entry.update(joinable=True, vehicle=vehicle,
                                 share=money["share"], saving=money["saving"],
                                 solo=money["solo"], estimate=True)
            out.append(entry)
        # joinable first, then the biggest saving
        out.sort(key=lambda e: (not e["joinable"], -(e.get("saving") or 0)))
        return out

    @staticmethod
    def _why_not(existing, me):
        """A plain reason a rider cannot join, for the UI to show."""
        dests = [r.destination for r in existing]
        if not all(places.can_share(me.destination, d) for d in dests):
            return "not on the same route"
        if not any(matching.accepts(r, v) and matching.accepts(me, v)
                   for v in matching.VEHICLES for r in existing):
            return "different vehicle preference"
        riders = existing + [me]
        for v in matching.VEHICLES:
            if all(matching.accepts(r, v) for r in riders):
                if len(riders) > fares.SEATS[v]:
                    return "no seat left"
                if sum(r.units for r in riders) > fares.LUGGAGE_UNITS[v]:
                    return "not enough luggage room"
        return "cannot be combined"

    def members(self, slot_id, state="joined"):
        return self.db.query(
            "SELECT * FROM members WHERE slot_id=? AND state=?", (slot_id, state))

    def _riders(self, slot_id):
        direction = self.slot(slot_id)["direction"]
        return [matching.Rider(m["email"], m["destination"], direction,
                               m["vehicle_pref"], m["handbags"], m["suitcases"],
                               self.score(m["email"]))
                for m in self.members(slot_id)]

    # --- grouping ----------------------------------------------------
    def tick(self, slot_id):
        """Freeze the slot if the server's clock has reached T-15 (SPEC S23)."""
        row = self.slot(slot_id)
        if not row["frozen"] and self.minutes_to(slot_id) <= FREEZE_MIN:
            return self.freeze(slot_id)
        return None

    def tick_all(self):
        for row in self.db.query("SELECT id FROM slots WHERE frozen=0"):
            self.tick(row["id"])

    def grouping(self, slot_id):
        """Provisional grouping while the slot is open (SPEC S23)."""
        self.tick(slot_id)
        if self.slot(slot_id)["frozen"]:
            return self._frozen_groups(slot_id)
        return [[r.id for r in g] for g in matching.group_riders(self._riders(slot_id))]

    def freeze(self, slot_id):
        """The single re-optimisation at T-15, then no further change."""
        if self.slot(slot_id)["frozen"]:
            return self._frozen_groups(slot_id)
        groups = matching.reoptimise(self._riders(slot_id))
        with self.lock:
            for n, group in enumerate(groups):
                for r in group:
                    self.db.execute(
                        "UPDATE members SET grp=? WHERE slot_id=? AND email=?",
                        (n, slot_id, r.id))
            alone = all(len(g) == 1 for g in groups) if groups else True
            self.db.execute("UPDATE slots SET frozen=1,status=? WHERE id=?",
                            ("unmatched" if alone else "matched", slot_id))
            self.db.commit()
        return [[r.id for r in g] for g in groups]

    def _frozen_groups(self, slot_id):
        rows = self.db.query(
            "SELECT email,grp FROM members WHERE slot_id=? AND state='joined' "
            "ORDER BY grp", (slot_id,))
        out = {}
        for r in rows:
            out.setdefault(r["grp"], []).append(r["email"])
        return list(out.values())

    # --- what a rider may see ----------------------------------------
    def view(self, email, slot_id):
        """A rider's view. Identities stay hidden until T-15 (SPEC S12/S13)."""
        me = self.db.one(
            "SELECT * FROM members WHERE slot_id=? AND email=?", (slot_id, email))
        if me is None:
            raise Error("not your slot")
        self.tick(slot_id)
        revealed = self.minutes_to(slot_id) <= FREEZE_MIN
        groups = self._frozen_groups(slot_id) if self.slot(slot_id)["frozen"] \
            else self.grouping(slot_id)
        mine = next((g for g in groups if email in g), [email])
        others = [e for e in mine if e != email]

        out = {"slot": slot_id, "me": email, "destination": me["destination"],
               "departure": self.slot(slot_id)["departure"],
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
    def cancel(self, email, slot_id):
        me = self.db.one("SELECT * FROM members WHERE slot_id=? AND email=?",
                         (slot_id, email))
        if me is None:
            raise Error("not your slot")
        minutes = self.minutes_to(slot_id)
        with self.lock:
            self.db.execute(
                "UPDATE members SET state='cancelled' WHERE slot_id=? AND email=?",
                (slot_id, email))
            self.db.commit()
        self.adjust(email, credibility.cancel_event(minutes))
        return "cancelled"

    def check_in(self, email, slot_id, lat, lon, accuracy_m):
        """GPS check-in at the pickup point (SPEC S19)."""
        me = self.db.one("SELECT * FROM members WHERE slot_id=? AND email=?",
                         (slot_id, email))
        if me is None:
            raise Error("not your slot")
        minutes = self.minutes_to(slot_id)
        if not (CHECKIN_CLOSE <= minutes <= CHECKIN_OPEN):
            raise Error("outside the check-in window")
        if accuracy_m > PICKUP_RADIUS_M:
            raise Error("GPS accuracy too poor to confirm the pickup point")
        if metres_between((lat, lon), PICKUP) > PICKUP_RADIUS_M:
            raise Error("not at the pickup point")
        with self.lock:
            self.db.execute(
                "UPDATE members SET state='attended' WHERE slot_id=? AND email=?",
                (slot_id, email))
            self.db.commit()
        self.adjust(email, "ride_completed")
        return "attended"

    def close_attendance(self, slot_id):
        """After T+10: anyone still only 'joined' never checked in."""
        if self.minutes_to(slot_id) > CHECKIN_CLOSE:
            raise Error("the check-in window is still open")
        for m in self.members(slot_id):
            with self.lock:
                self.db.execute(
                    "UPDATE members SET state='no_show' WHERE slot_id=? AND email=?",
                    (slot_id, m["email"]))
                self.db.commit()
            self.adjust(m["email"], "no_show")
