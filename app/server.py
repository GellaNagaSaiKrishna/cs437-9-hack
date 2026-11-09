"""A small stdlib HTTP app over the store.

Sign-in is "Continue with Google": the page sends Google's ID token to
/signin, the server checks it with Google and hands back a session token,
sent back as a Bearer header. Every route except sign-in, the page itself,
/config and the place list needs a session (SPEC T1), and /signout ends it
(T15). Nothing here ever shows a fare or takes money (T13).
"""
import json
import mimetypes
import os
import pathlib
import secrets
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

if __package__ in (None, ""):         # `python app/server.py` from the repo root
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from app import places                 # noqa: E402
from app.auth import AuthError         # noqa: E402
from app.store import Error, NotYours, Store   # noqa: E402

SESSIONS = {}       # token -> email
ROOT = pathlib.Path(__file__).resolve().parent.parent


def dev_mode():
    return os.environ.get("DEV_AUTH") == "1"


def dev_verifier(token):
    """Stand-in for Google, enabled only by DEV_AUTH=1.

    Lets the app be tried locally without Google credentials. It refuses to
    run unless the environment asks for it, because anything that mints a
    session from a plain string must never be reachable in deployment. The
    domain rule still applies (SPEC T1).
    """
    if not dev_mode():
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
        def _drain(self):
            """Read the whole request body up front. Leaving it unread (say,
            on a 404) makes some systems reset the connection."""
            length = int(self.headers.get("Content-Length") or 0)
            self._raw = self.rfile.read(length) if length > 0 else b""

        def _body(self):
            if not self._raw:
                return {}
            try:
                body = json.loads(self._raw)
            except json.JSONDecodeError:
                raise Error("body is not valid JSON")
            if not isinstance(body, dict):
                raise Error("body must be a JSON object")
            return body

        def _send(self, code, payload):
            raw = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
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

        def _token(self):
            header = self.headers.get("Authorization", "")
            return header[7:] if header.startswith("Bearer ") else ""

        def _who(self):
            email = SESSIONS.get(self._token())
            if not email:
                raise AuthError("no session")
            return email

        def _route(self, method):
            parts = [p for p in self.path.split("?")[0].split("/") if p]
            try:
                if method == "GET" and parts in ([], ["index.html"]):
                    return self._static("index.html")

                if method == "GET" and parts == ["config"]:
                    return 200, {
                        "google_client_id": os.environ.get("GOOGLE_CLIENT_ID", ""),
                        "dev_sign_in": dev_mode()}

                if method == "GET" and parts == ["places"]:
                    return 200, {"places": [
                        {"id": p, "name": n,
                         "km_from_campus": places.km_from_campus(p)}
                        for p, n in places.PLACES.items() if p != places.CAMPUS]}

                if method == "POST" and parts == ["signin"]:
                    token = self._body().get("token", "")
                    use = verifier
                    if use is None and dev_mode() and str(token).startswith("dev:"):
                        use = dev_verifier
                    email = store.sign_in(token, use)
                    session = secrets.token_urlsafe(24)
                    SESSIONS[session] = email
                    return 200, {"session": session, **store.profile(email)}

                if method == "POST" and parts == ["signout"]:
                    self._who()
                    SESSIONS.pop(self._token(), None)
                    return 200, {"signed_out": True}

                if method == "GET" and parts == ["me"]:
                    return 200, store.profile(self._who())

                if parts == ["requests"]:
                    who = self._who()
                    if method == "GET":        # only ever your own (T4)
                        return 200, {"requests": store.my_requests(who)}
                    if method == "POST":
                        b = self._body()       # any "name" sent is ignored (T14)
                        rid = store.post_request(
                            who, b.get("destination"),
                            b.get("direction", "from_campus"), b.get("slots"),
                            b.get("handbags"), b.get("suitcases"))
                        return 201, store.view(who, rid)

                if len(parts) in (2, 3) and parts[0] == "requests" \
                        and parts[1].isdigit():
                    who = self._who()
                    rid = int(parts[1])
                    tail = parts[2] if len(parts) == 3 else None
                    if method == "GET" and tail is None:
                        return 200, store.view(who, rid)
                    if method == "POST" and tail == "accept":
                        store.accept(who, rid)
                        return 200, store.view(who, rid)
                    if method == "POST" and tail == "cancel":
                        store.cancel(who, rid)
                        return 200, store.view(who, rid)

                return 404, {"error": "no such route"}
            except AuthError as e:
                return 401, {"error": str(e)}
            except NotYours as e:
                return 403, {"error": str(e)}
            except Error as e:
                return 400, {"error": str(e)}
            except (KeyError, TypeError, ValueError) as e:
                return 400, {"error": f"bad request: {e}"}

        def do_GET(self):
            self._drain()
            out = self._route("GET")
            if out is not None:
                self._send(*out)

        def do_POST(self):
            self._drain()
            self._send(*self._route("POST"))

    return Handler


def serve(store=None, port=0, host="127.0.0.1"):
    """Start the app. Port 0 picks a free port, which the tests rely on."""
    return HTTPServer((host, port), make_handler(store or Store()))


def check_config(env):
    """Refuse a configuration where the dev sign-in could reach a real database.

    DEV_AUTH=1 lets anyone sign in as any student by typing an email, so it is
    only allowed for local SQLite (no DATABASE_URL). Issue #14, SPEC S24.
    """
    if env.get("DEV_AUTH") == "1" and env.get("DATABASE_URL"):
        raise SystemExit("refusing to start: DEV_AUTH=1 must not be combined "
                         "with DATABASE_URL (dev sign-in is local only)")


def main():  # pragma: no cover - entrypoint
    """Run the app. HOST=0.0.0.0 in deployment; DATABASE_URL picks the store."""
    check_config(os.environ)
    port = int(os.environ.get("PORT", "8000"))
    host = os.environ.get("HOST", "127.0.0.1")
    store = Store(os.environ.get("DATABASE_URL") or "sqlite://rides.db")
    httpd = serve(store, port, host)
    print(f"listening on http://{host}:{port} ({store.db.engine})", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
