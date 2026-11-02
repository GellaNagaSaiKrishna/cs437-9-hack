"""Storage for the cab-sharing app. SQLite via the standard library only.

Holds trip requests and matches, and enforces the rules a test can check:
the IITGN-only domain rule (S2), anonymous auto-matching (S3), no double
booking (S4), and hidden identities until both accept (S5, S9).

Identity is an email. Real Google sign-in is a later feature; the checkable
rule is the @iitgn.ac.in restriction, which lives here.
"""
import re
import sqlite3
import time

PLACES = {"svpi_airport", "kalupur_station", "central_ahmedabad", "kudasan"}
DIRECTIONS = {"from_campus", "to_campus"}
IITGN = re.compile(r"^[^@\s]+@iitgn\.ac\.in$")

from app.matching import find_matches


class Error(Exception):
    pass


def mask_phone(phone):
    """A masked contact: a per-app relay handle, never the raw number."""
    tail = phone[-2:] if len(phone) >= 2 else phone
    return f"in-app relay (ends {tail})"


class Store:
    def __init__(self, path=":memory:"):
        # check_same_thread=False: the server (and its tests) may call from another thread
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS requests(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student TEXT NOT NULL,
                phone TEXT NOT NULL,
                direction TEXT NOT NULL,
                place TEXT NOT NULL,
                window_start INTEGER NOT NULL,
                window_end INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'waiting',
                created REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS matches(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                a INTEGER NOT NULL,
                b INTEGER NOT NULL,
                a_ok INTEGER NOT NULL DEFAULT 0,
                b_ok INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        self.db.commit()

    # -- posting -----------------------------------------------------------

    def post_request(self, student, phone, direction, place, window_start, window_end):
        if not IITGN.match(student or ""):            # S2
            raise Error("only @iitgn.ac.in accounts can post")
        if direction not in DIRECTIONS:
            raise Error("bad direction")
        if place not in PLACES:
            raise Error("bad place")
        if not (0 <= window_start <= window_end < 24 * 60):
            raise Error("bad time window")
        cur = self.db.execute(
            "INSERT INTO requests(student,phone,direction,place,window_start,window_end,created)"
            " VALUES(?,?,?,?,?,?,?)",
            (student, phone, direction, place, window_start, window_end, time.time()),
        )
        self.db.commit()
        rid = cur.lastrowid
        self.run_matching()                            # S3: match on arrival
        return rid

    def requests_of(self, student):
        rows = self.db.execute(
            "SELECT id,direction,place,window_start,window_end,status FROM requests"
            " WHERE student=? ORDER BY id",
            (student,),
        ).fetchall()
        return [dict(r) for r in rows]

    def cancel(self, student, rid):                    # S10
        row = self.db.execute("SELECT student,status FROM requests WHERE id=?", (rid,)).fetchone()
        if row is None or row["student"] != student:
            raise Error("not your request")
        if row["status"] == "matched":
            raise Error("already matched, cannot cancel")
        self.db.execute("UPDATE requests SET status='cancelled' WHERE id=?", (rid,))
        self.db.commit()

    # -- matching ----------------------------------------------------------

    def _all(self):
        return [dict(r) for r in self.db.execute(
            "SELECT id,student,direction,place,window_start,window_end,status FROM requests"
        ).fetchall()]

    def run_matching(self):
        reqs = self._all()  # integer ids, so oldest-first sorts 9 before 10
        for a, b in find_matches(reqs):               # S3, S4, S6, S7, S8
            self.db.execute("UPDATE requests SET status='matched' WHERE id IN (?,?)", (a, b))
            self.db.execute("INSERT INTO matches(a,b) VALUES(?,?)", (a, b))
        self.db.commit()

    def match_for(self, student, rid):
        """What `student` may see about request `rid`'s match.

        Hides the other student's identity and phone until BOTH accept
        (S5), and reveals them once both have (S9).
        """
        row = self.db.execute("SELECT student,status FROM requests WHERE id=?", (rid,)).fetchone()
        if row is None or row["student"] != student:
            raise Error("not your request")
        m = self.db.execute("SELECT * FROM matches WHERE a=? OR b=?", (rid, rid)).fetchone()
        if m is None:
            return {"status": row["status"], "matched": False}
        other_id = m["b"] if m["a"] == rid else m["a"]
        mine_ok = m["a_ok"] if m["a"] == rid else m["b_ok"]
        both_ok = m["a_ok"] and m["b_ok"]
        out = {"status": "matched", "matched": True, "you_accepted": bool(mine_ok),
               "both_accepted": bool(both_ok)}
        if both_ok:                                    # S9: reveal only now
            o = self.db.execute("SELECT student,phone FROM requests WHERE id=?", (other_id,)).fetchone()
            # S12: never hand over the raw number. The survey asked for an
            # Uber-style masked contact, so reveal the name and a relay handle
            # plus the last two digits, never the full phone.
            out["partner"] = {"student": o["student"], "contact": mask_phone(o["phone"])}
        return out

    def accept(self, student, rid):
        m = self.db.execute("SELECT * FROM matches WHERE a=? OR b=?", (rid, rid)).fetchone()
        if m is None:
            raise Error("no match to accept")
        row = self.db.execute("SELECT student FROM requests WHERE id=?", (rid,)).fetchone()
        if row is None or row["student"] != student:
            raise Error("not your request")
        col = "a_ok" if m["a"] == rid else "b_ok"
        self.db.execute(f"UPDATE matches SET {col}=1 WHERE id=?", (m["id"],))
        self.db.commit()
