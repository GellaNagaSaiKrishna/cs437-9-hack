"""A small stdlib HTTP app over the store.

Sessions are a token handed out at sign-in and sent back as a Bearer header;
every route except sign-in and the place list needs one. No amount returned
here is ever final - fares are estimates and nothing is ever collected
(SPEC S21).
"""
import json
import secrets
from http.server import BaseHTTPRequestHandler, HTTPServer

from app import places
from app.auth import AuthError
from app.store import Error, Store

SESSIONS = {}       # token -> email


def make_handler(store, verifier=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):      # keep the test output quiet
            pass

        # --- plumbing ------------------------------------------------
        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if not length:
                return {}
            try:
                return json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                raise Error("body is not valid JSON")

        def _send(self, code, payload):
            raw = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _who(self):
            header = self.headers.get("Authorization", "")
            token = header[7:] if header.startswith("Bearer ") else ""
            email = SESSIONS.get(token)
            if not email:
                raise AuthError("no session")
            return email

        def _route(self, method):
            parts = [p for p in self.path.split("?")[0].split("/") if p]
            try:
                if method == "GET" and parts == ["places"]:
                    return 200, {"places": [
                        {"id": p, "name": n,
                         "km_from_campus": places.km_from_campus(p)}
                        for p, n in places.PLACES.items() if p != places.CAMPUS]}

                if method == "POST" and parts == ["signin"]:
                    email = store.sign_in(self._body().get("token", ""), verifier)
                    token = secrets.token_urlsafe(16)
                    SESSIONS[token] = email
                    return 200, {"session": token, "email": email}

                if method == "POST" and parts == ["slots"]:
                    b = self._body()
                    sid = store.create_slot(
                        self._who(), b.get("destination"),
                        b.get("direction", "from_campus"),
                        b.get("vehicle_pref", "any"),
                        int(b.get("handbags", 0)), int(b.get("suitcases", 0)))
                    return 201, {"slot": sid, "status": "open"}

                if method == "GET" and parts == ["slots"]:
                    rows = store.db.execute(
                        "SELECT id,direction,status FROM slots WHERE frozen=0").fetchall()
                    return 200, {"slots": [dict(r) for r in rows]}

                if len(parts) >= 2 and parts[0] == "slots" and parts[1].isdigit():
                    sid = int(parts[1])
                    tail = parts[2] if len(parts) > 2 else None
                    b = self._body() if method == "POST" else {}

                    if method == "GET" and tail is None:
                        return 200, store.view(
                            self._who(), sid, float(b.get("minutes", 60)))
                    if method == "POST" and tail == "join":
                        store.join_slot(
                            self._who(), sid, b.get("destination"),
                            b.get("vehicle_pref", "any"),
                            int(b.get("handbags", 0)), int(b.get("suitcases", 0)))
                        return 200, {"slot": sid, "joined": True}
                    if method == "POST" and tail == "cancel":
                        return 200, {"status": store.cancel(
                            self._who(), sid, float(b["minutes"]))}
                    if method == "POST" and tail == "checkin":
                        return 200, {"status": store.check_in(
                            self._who(), sid, float(b["lat"]), float(b["lon"]),
                            float(b["accuracy_m"]), float(b["minutes"]))}
                    if method == "POST" and tail == "freeze":
                        return 200, {"groups": store.freeze(sid)}

                return 404, {"error": "no such route"}
            except AuthError as e:
                return 401, {"error": str(e)}
            except Error as e:
                return 400, {"error": str(e)}
            except (KeyError, TypeError, ValueError) as e:
                return 400, {"error": f"bad request: {e}"}

        def do_GET(self):
            self._send(*self._route("GET"))

        def do_POST(self):
            self._send(*self._route("POST"))

    return Handler


def serve(store=None, port=0):
    """Start the app. Port 0 picks a free port, which the tests rely on."""
    httpd = HTTPServer(("127.0.0.1", port), make_handler(store or Store()))
    return httpd
