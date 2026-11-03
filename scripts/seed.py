"""Put believable data into a local run so the UI has something to show.

Goes through the HTTP API rather than writing rows directly, so everything it
creates has passed the same validation a real request would. Dev sign-in must
be on: DEV_AUTH=1.

    DEV_AUTH=1 PORT=8000 python3 -m app.server     # in one terminal
    python3 scripts/seed.py                        # in another
"""
import json
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"


def call(method, path, body=None, token=None):
    req = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": "Bearer " + token} if token else {})})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {"error": e.reason}
    except urllib.error.URLError as e:
        sys.exit(f"Cannot reach {BASE} - is the server running? ({e.reason})")


def sign_in(name):
    email = f"{name}@iitgn.ac.in"
    code, out = call("POST", "/signin", {"token": "dev:" + email})
    if code != 200:
        sys.exit(f"sign-in failed for {email}: {out.get('error')}\n"
                 "Start the server with DEV_AUTH=1.")
    return out["session"]


def main():
    now = time.time()
    mins = lambda m: now + m * 60

    people = {n: sign_in(n) for n in
              ("bhav", "chit", "dev", "esha", "farhan", "gita", "hari")}
    print(f"signed in {len(people)} riders")

    # (opener, destination, minutes from now, vehicle, bags, cases, joiners)
    plan = [
        ("bhav",   "airport",             95,  "cab",  1, 2, [("chit", "dholakuva_metro", 0, 0)]),
        ("dev",    "ahmedabad_jn",        150, "cab",  0, 1, [("esha", "sabarmati", 1, 0)]),
        ("farhan", "sargasan",            70,  "auto", 1, 0, [("gita", "kudasan", 1, 0)]),
        ("hari",   "gift_city",           40,  "any",  0, 0, []),
    ]

    for opener, dest, when, veh, bags, cases, joiners in plan:
        code, out = call("POST", "/slots", {
            "destination": dest, "departure": mins(when),
            "direction": "from_campus", "vehicle_pref": veh,
            "handbags": bags, "suitcases": cases}, people[opener])
        if code != 201:
            print(f"  ! {opener} -> {dest}: {out.get('error')}")
            continue
        slot = out["slot"]
        print(f"  slot {slot}: {opener} -> {dest} in {when} min ({veh})")
        for who, jdest, jbags, jcases in joiners:
            c, o = call("POST", f"/slots/{slot}/join", {
                "destination": jdest, "vehicle_pref": veh,
                "handbags": jbags, "suitcases": jcases}, people[who])
            print(f"      + {who} -> {jdest}: "
                  f"{'joined' if c == 200 else o.get('error')}")

    code, out = call("GET", "/slots", None, people["bhav"])
    print(f"\n{len(out.get('slots', []))} open slots now visible")
    for s in out.get("slots", []):
        left = int((s["departure"] - time.time()) / 60)
        print(f"  #{s['id']} {s['destination']:<18} {s['riders']} rider(s), "
              f"{left} min away")
    print("\nSign in on the page as asha@iitgn.ac.in - that account is left "
          "free so it can browse and join these.")


if __name__ == "__main__":
    main()
