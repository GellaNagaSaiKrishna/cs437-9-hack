"""A small stdlib HTTP app over the store.

Sessions are a token handed out at sign-in and sent back as a Bearer header;
every route except sign-in and the place list needs one. No amount returned
here is ever final - fares are estimates and nothing is ever collected
(SPEC S21).
"""
import json
import mimetypes
import os
import pathlib
import secrets
from http.server import BaseHTTPRequestHandler, HTTPServer

from app import places
from app.auth import AuthError
from app.store import Error, Store

SESSIONS = {}       # token -> email
ROOT = pathlib.Path(__file__).resolve().parent.parent


def dev_verifier(token):
    """Stand-in for Google, enabled only by DEV_AUTH=1.

    Real OAuth is not wired yet, so the UI needs some way to sign in while the
    app is being built. This is deliberately opt-in and refuses to run unless
    the environment asks for it, because anything that mints a session from a
    plain string must never be reachable in deployment. The domain rule still
    applies - a dev session for a non-IITGN address is impossible (SPEC S24).
    """
    if os.environ.get("DEV_AUTH") != "1":
        raise AuthError("sign-in is not configured")
    if not token.startswith("dev:"):
        raise AuthError("not a dev token")
    email = token[4:].strip().lower()
    return {"email": email, "email_verified": True,
            "name": email.split("@")[0] or email}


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

        def _static(self, name):
            path = (ROOT / name).resolve()
            if ROOT not in path.parents or not path.is_file():
                return 404, {"error": "no such file"}
            body = path.read_bytes()
            kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return None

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
                if method == "GET" and parts in ([], ["index.html"]):
                    return self._static("index.html")

                if method == "GET" and parts == ["places"]:
                    return 200, {"places": [
                        {"id": p, "name": n,
                         "km_from_campus": places.km_from_campus(p)}
                        for p, n in places.PLACES.items() if p != places.CAMPUS]}

                if method == "POST" and parts == ["signin"]:
                    token = self._body().get("token", "")
                    use = verifier
                    if use is None and os.environ.get("DEV_AUTH") == "1":
                        use = dev_verifier
                    email = store.sign_in(token, use)
                    token = secrets.token_urlsafe(16)
                    SESSIONS[token] = email
                    return 200, {"session": token, "email": email}

                if method == "GET" and parts == ["search"]:
                    from urllib.parse import parse_qs, urlparse
                    q = parse_qs(urlparse(self.path).query)
                    first = lambda k, d=None: q.get(k, [d])[0]
                    within = first("within_minutes")
                    return 200, {"results": store.search(
                        self._who(), first("destination"),
                        first("direction", "from_campus"),
                        first("vehicle_pref", "any"),
                        int(first("handbags", 0) or 0),
                        int(first("suitcases", 0) or 0),
                        float(within) if within else None)}

                if method == "GET" and parts == ["me"]:
                    email = self._who()
                    return 200, {"email": email, "credibility": store.score(email)}

                if method == "POST" and parts == ["slots"]:
                    b = self._body()
                    sid = store.create_slot(
                        self._who(), b.get("destination"),
                        float(b["departure"]),
                        b.get("direction", "from_campus"),
                        b.get("vehicle_pref", "any"),
                        int(b.get("handbags", 0)), int(b.get("suitcases", 0)))
                    return 201, {"slot": sid, "status": "open"}

                if method == "GET" and parts == ["slots"]:
                    return 200, {"slots": [
                        {"id": r["id"], "direction": r["direction"],
                         "departure": r["departure"], "status": r["status"],
                         "destination": r["destination"], "riders": r["riders"]}
                        for r in store.open_slots()]}

                if len(parts) >= 2 and parts[0] == "slots" and parts[1].isdigit():
                    sid = int(parts[1])
                    tail = parts[2] if len(parts) > 2 else None
                    b = self._body() if method == "POST" else {}

                    if method == "GET" and tail is None:
                        return 200, store.view(self._who(), sid)
                    if method == "POST" and tail == "join":
                        store.join_slot(
                            self._who(), sid, b.get("destination"),
                            b.get("vehicle_pref", "any"),
                            int(b.get("handbags", 0)), int(b.get("suitcases", 0)))
                        return 200, {"slot": sid, "joined": True}
                    if method == "POST" and tail == "cancel":
                        return 200, {"status": store.cancel(self._who(), sid)}
                    if method == "POST" and tail == "checkin":
                        return 200, {"status": store.check_in(
                            self._who(), sid, float(b["lat"]), float(b["lon"]),
                            float(b["accuracy_m"]))}
                    if method == "POST" and tail == "freeze":
                        # normally the server freezes itself at T-15; this is
                        # here so the flow can be driven in a demo
                        return 200, {"groups": store.freeze(sid)}

                return 404, {"error": "no such route"}
            except AuthError as e:
                return 401, {"error": str(e)}
            except Error as e:
                return 400, {"error": str(e)}
            except (KeyError, TypeError, ValueError) as e:
                return 400, {"error": f"bad request: {e}"}

        def do_GET(self):
            out = self._route("GET")
            if out is not None:
                self._send(*out)

        def do_POST(self):
            self._send(*self._route("POST"))

    return Handler


def serve(store=None, port=0):
    """Start the app. Port 0 picks a free port, which the tests rely on."""
    httpd = HTTPServer(("127.0.0.1", port), make_handler(store or Store()))
    return httpd


def main():  # pragma: no cover - entrypoint
    """Run the app. DATABASE_URL selects Postgres; without it, local SQLite."""
    import os
    port = int(os.environ.get("PORT", "8000"))
    store = Store(os.environ.get("DATABASE_URL") or "sqlite://rides.db")
    httpd = serve(store, port)
    print(f"listening on http://127.0.0.1:{port} "
          f"({store.db.engine})", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
