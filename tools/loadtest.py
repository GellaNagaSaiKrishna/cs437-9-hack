"""Seed a big database and time the hot paths (docs/scale-review.md).

    python3 tools/loadtest.py                       # on-disk SQLite
    DATABASE_URL=postgresql://... python3 tools/loadtest.py
    python3 tools/loadtest.py --users 2000 --requests 5000 --http 8

Seeds users, requests (waiting, grouped into cabs, cancelled, past), slots,
messages, score history and sessions straight into the tables, so seeding
does not depend on the code being timed. Then times the store calls behind
each endpoint, and, with --http N, the real server with N threads at once.
Uses a fake clock, like the tests. Never point it at a live database: it
empties every table first.
"""
import argparse
import json
import os
import pathlib
import random
import statistics
import sys
import tempfile
import threading
import time
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from app import credibility, matching, places      # noqa: E402
from app.store import Store                         # noqa: E402

NOW = 2_000_000_000.0
HOUR, DAY = 3600.0, 86400.0
PLACES = [p for p in places.PLACES if p != places.CAMPUS]
WAYS = ("from_campus", "to_campus")
HISTORY = 300           # past rides of the busiest student


def email(i):
    return f"user{i:05d}@iitgn.ac.in"


def seed(s, users, requests, rnd):
    """Fill the tables directly. About 60% of requests end up grouped."""
    db = s.db
    if db.engine == "postgres":
        tables = [r["table_name"] for r in db.query(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public'")]
        db.execute("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE")
    else:
        for t in ("users", "sessions", "cabs", "messages", "score_log",
                  "reports", "requests", "request_slots", "regroups",
                  "blocks"):
            db.execute(f"DELETE FROM {t}")
        db.commit()
    with s.lock:
        for i in range(users):
            db.execute("INSERT INTO users(email,name,phone,score,handle) "
                       "VALUES(?,?,?,?,?)",
                       (email(i), f"User {i}", "0000000000",
                        rnd.choice([40, 60, 70, 70, 70, 80, 90, 100]),
                        f"relay-{i:010x}@share.iitgn"))
            db.execute("INSERT INTO sessions(token,email,expires) VALUES(?,?,?)",
                       (f"tok{i}", email(i), NOW + 7 * DAY))
            for k in range(rnd.randint(0, 6)):
                db.execute("INSERT INTO score_log(email,reason,change,"
                           "destination,created) VALUES(?,?,?,?,?)",
                           (email(i), rnd.choice(["rode", "late_cancel",
                                                  "cancel_waiting"]),
                            rnd.choice([10, -10, 0]), rnd.choice(PLACES),
                            NOW - rnd.random() * 60 * DAY))
        # departure times: half-hour steps, 14 days back to 14 days ahead
        def a_time():
            return NOW + round(rnd.uniform(-14 * DAY, 14 * DAY) / 1800) * 1800
        made = 0
        busy = {}                       # email -> set of times held
        while made < requests:
            d = a_time()
            place, way = rnd.choice(PLACES), rnd.choice(WAYS)
            vehicle = "cab" if rnd.random() < 0.75 else "auto"
            cap = matching.VEHICLES[vehicle]["seats"]
            kind = rnd.random()
            if kind < 0.6:              # a cab of 2..cap people
                n = rnd.randint(2, cap)
                who = []
                while len(who) < n:
                    e = email(rnd.randrange(users))
                    if e not in who and d not in busy.get(e, ()):
                        who.append(e)
                cab = db.insert_returning_id(
                    "INSERT INTO cabs(destination,direction,departure,settled)"
                    " VALUES(?,?,?,?)",
                    (place, way, d, int(d + 2 * HOUR < NOW)))
                if d - NOW <= 15 * 60:  # its freeze has passed: regrouped
                    db.execute(
                        "INSERT OR IGNORE INTO regroups VALUES(?,?,?)"
                        if db.engine == "sqlite" else
                        "INSERT INTO regroups VALUES(?,?,?) "
                        "ON CONFLICT DO NOTHING", (place, way, d))
                for e in who:
                    busy.setdefault(e, set()).add(d)
                    rid = db.insert_returning_id(
                        "INSERT INTO requests(email,destination,direction,"
                        "handbags,suitcases,state,cab_id,accepted,rode,party,"
                        "vehicle,created) VALUES(?,?,?,?,?,'grouped',?,?,?,1,?,?)",
                        (e, place, way, 0, 0, cab, rnd.randint(0, 1),
                         int(d < NOW and rnd.random() < 0.7), vehicle,
                         d - rnd.uniform(1, 72) * HOUR))
                    db.execute("INSERT INTO request_slots VALUES(?,?)", (rid, d))
                    made += 1
                for _ in range(rnd.randint(0, 12)):
                    db.execute("INSERT INTO messages(cab_id,sender,body,created)"
                               " VALUES(?,?,?,?)",
                               (cab, f"relay-{rnd.randrange(users):010x}"
                                "@share.iitgn", "meet at the gate",
                                d - rnd.uniform(0, 48) * HOUR))
            else:                       # waiting (or cancelled) alone
                e = email(rnd.randrange(users))
                times = sorted({d + k * 1800 for k in range(rnd.randint(1, 3))})
                if busy.get(e, set()) & set(times):
                    continue
                state = "waiting" if kind < 0.9 else "cancelled"
                if state == "waiting":
                    busy.setdefault(e, set()).update(times)
                rid = db.insert_returning_id(
                    "INSERT INTO requests(email,destination,direction,handbags,"
                    "suitcases,state,party,vehicle,created) "
                    "VALUES(?,?,?,?,?,?,1,?,?)",
                    (e, place, way, rnd.randint(0, 1), 0, state, vehicle,
                     times[0] - rnd.uniform(1, 72) * HOUR))
                for t in times:
                    db.execute("INSERT INTO request_slots VALUES(?,?)", (rid, t))
                made += 1
        # some students block others (T25): every match checks both ways
        pairs = {(email(rnd.randrange(users)), email(rnd.randrange(users)))
                 for _ in range(users // 4)}
        for a, b in pairs:
            if a != b:
                db.execute("INSERT INTO blocks(blocker,blocked,created) "
                           "VALUES(?,?,?)", (a, b, NOW - DAY))
        # one long-standing student with a term of past rides: My trips and
        # the score history only grow (T27)
        for k in range(HISTORY):
            d = NOW - (k + 1) * DAY / 3 - 1800
            cab = db.insert_returning_id(
                "INSERT INTO cabs(destination,direction,departure,settled)"
                " VALUES(?,?,?,1)", (rnd.choice(PLACES), "from_campus", d))
            for e in (email(0), email(1 + k % (users - 1))):
                rid = db.insert_returning_id(
                    "INSERT INTO requests(email,destination,direction,handbags,"
                    "suitcases,state,cab_id,accepted,rode,party,vehicle,"
                    "created) VALUES(?,?,?,0,0,'grouped',?,1,1,1,'cab',?)",
                    (e, "airport", "from_campus", cab, d - DAY))
                db.execute("INSERT INTO request_slots VALUES(?,?)", (rid, d))
            db.execute("INSERT INTO score_log(email,reason,change,destination,"
                       "created) VALUES(?,?,?,?,?)",
                       (email(0), "rode", 0, "airport", d + 2 * HOUR))
    if db.engine == "postgres":
        db.execute("ANALYZE")
    else:
        db.execute("ANALYZE")
        db.commit()


def timed(fn, n):
    out = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        out.append((time.perf_counter() - t) * 1000)
    return statistics.median(out), max(out)


def bench(s, users, rnd, reps):
    """Median and worst ms for each store call behind an endpoint."""
    me = email(0)                       # the one with HISTORY past rides
    grouped = s.db.one("SELECT id, email FROM requests WHERE state='grouped' "
                       "AND cab_id IN (SELECT id FROM cabs WHERE departure>?) "
                       "LIMIT 1", (NOW + HOUR,))
    open_ = s.browse(email(1)) or [{}]
    results = {}
    results["browse  GET /browse"] = timed(lambda: s.browse(me), reps)
    results["feed size (rides)"] = (len(s.browse(me)), 0)
    if hasattr(s, "browse_page"):         # after pagination (T27)
        results["browse_page first page (50)"] = timed(
            lambda: s.browse_page(me), reps)
        cursor = s.browse_page(me, limit=200)["next"]
        results["browse_page after 200 rides"] = timed(
            lambda: s.browse_page(me, after=cursor), reps)
        results["my_trips past page (20)"] = timed(
            lambda: s.my_trips(me, 20), reps)
    results["my_trips GET /trips (all past)"] = timed(lambda: s.my_trips(me), reps)
    results["my_requests GET /requests"] = timed(lambda: s.my_requests(me), reps)
    results["open_slots GET /open-slots"] = timed(
        lambda: s.open_slots(me, "airport", "from_campus"), reps)
    results["messages GET .../messages"] = timed(
        lambda: s.messages(grouped["email"], grouped["id"]), reps)
    results["view GET /requests/<id>"] = timed(
        lambda: s.view(grouped["email"], grouped["id"]), reps)
    results["profile GET /me"] = timed(lambda: s.profile(me), reps)
    results["regroup_due (idle)"] = timed(s.regroup_due, reps)
    results["settle_due (idle)"] = timed(s.settle_due, reps)
    results["session_email (every call)"] = timed(
        lambda: s.session_email("tok7"), reps)
    # writes: a fresh student each time so the T5 check never refuses
    k = iter(range(10**6))

    def post():
        i = next(k)
        s.post_request(email(users - 1 - i), rnd.choice(PLACES),
                       rnd.choice(WAYS),
                       [NOW + round(rnd.uniform(1, 14) * DAY / 1800) * 1800],
                       0, 0)
    results["post_request POST /requests"] = timed(post, reps)

    def join():
        i = next(k)
        ride = open_[i % len(open_)]
        try:
            s.join_time(email(users - 200 - i), ride["destination"],
                        ride["direction"], ride["departure"], 0, 0, 1,
                        ride["vehicle"])
        except Exception:
            pass
    results["join_time POST /join"] = timed(join, reps)
    return results


def http_bench(s, users, threads, per_thread):
    from app.server import serve
    httpd = serve(s, port=int(os.environ.get("PORT", "0")))
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    out = {}
    try:
        for path in ("/browse", "/trips", "/me"):
            lat = []

            def worker(t):
                for j in range(per_thread):
                    req = urllib.request.Request(base + path)
                    req.add_header("Authorization",
                                   f"Bearer tok{(t * 37 + j) % users}")
                    a = time.perf_counter()
                    with urllib.request.urlopen(req, timeout=60) as r:
                        json.loads(r.read())
                    lat.append((time.perf_counter() - a) * 1000)
            started = time.perf_counter()
            ts = [threading.Thread(target=worker, args=(t,))
                  for t in range(threads)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            wall = time.perf_counter() - started
            lat.sort()
            out[f"HTTP {path} x{threads} threads"] = (
                statistics.median(lat), lat[int(len(lat) * 0.95) - 1],
                len(lat) / wall)
    finally:
        httpd.shutdown()
        httpd.server_close()
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", type=int, default=2000)
    ap.add_argument("--requests", type=int, default=5000)
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--http", type=int, default=0,
                    help="also hit the real server with this many threads")
    ap.add_argument("--per-thread", type=int, default=10)
    ap.add_argument("--db", default=None, help="sqlite file path")
    a = ap.parse_args()
    url = os.environ.get("DATABASE_URL")
    if not url:
        path = a.db or os.path.join(tempfile.gettempdir(), "cabshare-load.db")
        if os.path.exists(path):
            os.remove(path)
        url = f"sqlite://{path}"
    box = {"t": NOW}
    s = Store(url, clock=lambda: box["t"])
    rnd = random.Random(437)
    t = time.perf_counter()
    seed(s, a.users, a.requests, rnd)
    counts = {t_: s.db.one(f"SELECT COUNT(*) AS n FROM {t_}")["n"]
              for t_ in ("users", "requests", "cabs", "messages", "score_log")}
    print(f"engine={s.db.engine} seeded in {time.perf_counter() - t:.1f}s "
          f"{counts}")
    for name, (med, worst) in bench(s, a.users, rnd, a.reps).items():
        print(f"{name:34s} median {med:9.1f} ms   max {worst:9.1f} ms"
              if "feed size" not in name else f"{name:34s} {med}")
    if a.http:
        for name, (med, p95, rps) in http_bench(
                s, a.users, a.http, a.per_thread).items():
            print(f"{name:34s} median {med:9.1f} ms   p95 {p95:9.1f} ms   "
                  f"{rps:7.1f} req/s")


if __name__ == "__main__":
    main()
