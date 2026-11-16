"""A small stdlib HTTP app over the store.

Sign-in is "Continue with Google": the page sends Google's ID token to
/signin, the server checks it with Google and hands back a session token,
sent back as a Bearer header. Every route except sign-in, the page itself,
/config and the place list needs a session (SPEC T1), and /signout ends it
(T15). Fares are estimates only; nothing here takes money (T13, T19).
"""
import json
import mimetypes
import os
import pathlib
import time
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if __package__ in (None, ""):         # `python app/server.py` from the repo root
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from app import geocode, matching, places   # noqa: E402
from app.auth import AuthError         # noqa: E402
from app.db import Busy                # noqa: E402
from app.store import Error, NotYours, Store, page_size   # noqa: E402

# Google Identity Services is loaded from accounts.google.com and renders its
# button and prompt in an iframe, so the policy must allow that origin for
# scripts, frames and connections, or sign-in breaks.
#
# Scripts: the page's one inline <script> is allowed by its SHA-256 hash, not
# by 'unsafe-inline'. 'unsafe-inline' would also let an injected
# <img onerror=...> run, so a rider's name that slipped past escaping could
# act as a co-rider (#16, #61). With a hash, only the page's own script runs.
# The hash is taken from the index.html this server actually serves, so it
# cannot drift from the file. Styles keep 'unsafe-inline': CSS cannot run
# script.
GOOGLE = "https://accounts.google.com"
ROOT = pathlib.Path(__file__).resolve().parent.parent


def inline_script_hashes(html):
    """CSP source expressions for each inline <script> in `html`."""
    import base64
    import hashlib
    import re
    return " ".join(
        "'sha256-" + base64.b64encode(
            hashlib.sha256(body.encode("utf-8")).digest()).decode() + "'"
        for body in re.findall(r"<script>(.*?)</script>", html, re.S))


# read_text turns CRLF into LF, as a browser's HTML parser does before it
# hashes a script, so a Windows checkout still gets the right hash
PAGE_SCRIPTS = inline_script_hashes(
    (ROOT / "index.html").read_text(encoding="utf-8"))
CSP = ("default-src 'self'; "
       f"script-src 'self' {PAGE_SCRIPTS} {GOOGLE} https://apis.google.com; "
       "style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: https://*.googleusercontent.com; "
       f"connect-src 'self' {GOOGLE}; "
       f"frame-src {GOOGLE}; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

SECURITY_HEADERS = (
    ("Content-Security-Policy", CSP),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
    ("Cross-Origin-Opener-Policy", "same-origin-allow-popups"),
    # Azure terminates TLS in front of this, so the app is reached over HTTPS.
    ("Strict-Transport-Security", "max-age=31536000; includeSubDomains"),
    # the page itself may ask for location, only for check-in (T18)
    ("Permissions-Policy", "geolocation=(self), camera=(), microphone=()"),
)


MAX_BODY = 64 * 1024     # bytes; a sign-in token is about 2 KB (T28)
REQUEST_TIMEOUT = 30     # seconds a connection may sit idle or half-sent (T28)
# Connections served at once, and how many of them may be live-update
# streams, which each hold a thread for up to half an hour (T32). Past
# either, a request is answered 503 at once rather than given a thread that
# would queue behind the rest: unbounded threads let one slow spell snowball
# into an app that answered nothing, not even the page itself.
MAX_THREADS = int(os.environ.get("MAX_THREADS", "256"))
MAX_LIVE = int(os.environ.get("MAX_LIVE", "150"))
STARTED = time.monotonic()


def start_background_jobs(store):
    """The one-time go-live wipe and the road-distance lookup, in a thread of
    their own, once per store (T32). They used to run before the server
    took its first request (and again on Azure's first request), so a slow
    database at start-up left the port open but nothing answered."""
    with _jobs_lock:
        if getattr(store, "_jobs_started", False):
            return False
        store._jobs_started = True

    def run():
        for job in (store.clean_start_once, store.rescale_once):
            try:
                job()
            except Exception:
                traceback.print_exc()
    # starting the lookup only starts its own thread, so it is done here, at
    # once: the request that triggers it then sees it started (T19)
    store.start_route_lookup()
    threading.Thread(target=run, daemon=True, name="start-up jobs").start()
    return True


_jobs_lock = threading.Lock()


class _Page:
    """index.html as sent: read once per change, with a gzip copy and an
    ETag, so a reload costs a 304 instead of 130 KB (T32)."""
    _lock = threading.Lock()
    _cache = {}

    @classmethod
    def get(cls, path):
        stamp = path.stat().st_mtime_ns
        with cls._lock:
            hit = cls._cache.get(path)
            if hit and hit[0] == stamp:
                return hit[1]
        import gzip
        import hashlib
        body = path.read_bytes()
        page = {"body": body, "gzip": gzip.compress(body, 6),
                "etag": '"' + hashlib.sha256(body).hexdigest()[:20] + '"'}
        with cls._lock:
            cls._cache[path] = (stamp, page)
        return page


def make_handler(store, verifier=None):
    class Handler(BaseHTTPRequestHandler):
        # every connection holds a thread: one that sends nothing, or a
        # request a byte at a time, is dropped rather than kept for ever
        timeout = REQUEST_TIMEOUT

        def log_message(self, *a):      # keep the test output quiet
            pass

        # --- plumbing ------------------------------------------------
        def _drain(self):
            """Read the whole request body up front. Leaving it unread (say,
            on a 404) makes some systems reset the connection.

            A body larger than MAX_BODY is refused unread (T28): nothing the
            app takes comes near it, and reading whatever length a client
            claims would let one request fill the server's memory. Returns
            an error to send instead of routing, or None."""
            self._raw = b""
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self.close_connection = True
                return 400, {"error": "bad request: Content-Length"}
            if length > MAX_BODY:
                self.close_connection = True       # the body stays unread
                return 413, {"error": f"a request body is at most {MAX_BODY} bytes"}
            self._raw = self.rfile.read(length) if length > 0 else b""
            return None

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

        def version_string(self):
            """Don't advertise the exact Python and BaseHTTP version."""
            return "cabshare"

        def _secure(self):
            for name, value in SECURITY_HEADERS:
                self.send_header(name, value)

        def _send(self, code, payload):
            raw = json.dumps(payload).encode()
            self.send_response(code)
            self._secure()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _static(self, name):
            path = (ROOT / name).resolve()
            if ROOT not in path.parents or not path.is_file():
                return 404, {"error": "no such file"}
            page = _Page.get(path)
            kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            if self.headers.get("If-None-Match") == page["etag"]:
                self.send_response(304)
                self._secure()
                self.send_header("ETag", page["etag"])
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return None
            zipped = "gzip" in self.headers.get("Accept-Encoding", "")
            body = page["gzip"] if zipped else page["body"]
            self.send_response(200)
            self._secure()
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            if zipped:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
            self.send_header("ETag", page["etag"])
            # always revalidated, so a deploy is picked up on the next load
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            return None

        def _query(self):
            from urllib.parse import parse_qs, urlparse
            qs = parse_qs(urlparse(self.path).query)
            return lambda k, d=None: qs.get(k, [d])[0]

        def _token(self):
            header = self.headers.get("Authorization", "")
            return header[7:] if header.startswith("Bearer ") else ""

        def _who(self):
            email = store.session_email(self._token())
            if not email:
                raise AuthError("no session")
            return email

        def _route(self, method):
            # On Azure App Service (which always sets WEBSITE_HOSTNAME) the
            # app may be started without main(), so the first request starts
            # the road-distance lookup instead. Once; never in tests.
            if os.environ.get("WEBSITE_HOSTNAME"):
                start_background_jobs(store)       # never waits for them (T32)
            parts = [p for p in self.path.split("?")[0].split("/") if p]
            try:
                if method == "GET" and parts in ([], ["index.html"]):
                    return self._static("index.html")

                if method == "GET" and parts == ["health"]:
                    # no session and no lock wait: it must answer while the
                    # rest of the app is stuck, to say why (T32)
                    held = store.db.lock.held_for()
                    return 200, {
                        "ok": held is None or held < 5,
                        "uptime_s": round(time.monotonic() - STARTED),
                        "db_busy_for_s": None if held is None else round(held, 1),
                        "threads": threading.active_count(),
                        "live_streams": Handler.live_now,
                        **store.db.describe()}

                if method == "GET" and parts == ["config"]:
                    return 200, {
                        "google_client_id": os.environ.get("GOOGLE_CLIENT_ID", "")}

                if method == "GET" and parts == ["vehicles"]:
                    # what each vehicle holds, so the page's limits come from
                    # the same rule the matcher uses (T22)
                    return 200, {"vehicles": matching.VEHICLES}

                if method == "GET" and parts == ["places"]:
                    return 200, {"places": [
                        {"id": p, "name": n,
                         "km_from_campus": places.km_from_campus(p),
                         "fare": store.fare(p, 1),
                         "auto_fare": store.fare(p, 1, vehicle="auto")}
                        for p, n in places.PLACES.items() if p != places.CAMPUS],
                        # where the distances came from (T19)
                        "routing": store.routing_status()}

                if method == "POST" and parts == ["signin"]:
                    # only a Google ID token, checked by app.auth (T1, #14)
                    email = store.sign_in(self._body().get("token", ""), verifier)
                    session = store.start_session(email)
                    return 200, {"session": session, **store.profile(email)}

                if method == "POST" and parts == ["join"]:
                    b = self._body()
                    rid = store.join_time(
                        self._who(), b.get("destination"),
                        b.get("direction", "from_campus"), b.get("departure"),
                        b.get("handbags", 0), b.get("suitcases", 0),
                        b.get("party", 1), b.get("vehicle", "cab"),
                        quote=b.get("quote"), place_note=b.get("place_note"))
                    return 201, store.view(self._who(), rid)

                if method == "GET" and parts == ["geocode"]:
                    # "Not on the list?" search through Photon (T33); a
                    # session first, so the shared lookup cannot be used
                    # by anyone on the internet
                    self._who()
                    try:
                        results, source = geocode.search(self._query()("q"))
                    except geocode.SearchError as e:
                        raise Error(str(e))
                    return 200, {"results": results, "source": source}

                if method == "GET" and parts == ["ride-map"]:
                    return 200, store.ride_map(
                        self._who(), self._query()("direction") or None)

                if method == "GET" and parts == ["browse"]:
                    # the front page's feed of rides to join (T24), a page
                    # at a time: `limit`, and `after` = the last page's
                    # `next` (T27)
                    # `to` = your stop (T26)
                    get = self._query()
                    return 200, store.browse_page(
                        self._who(), get("direction"), get("to"),
                        get("limit"), get("after"))

                if parts and parts[0] == "blocks" and len(parts) <= 2:
                    # people this student never shares a cab with (T25)
                    who = self._who()
                    if method == "GET" and len(parts) == 1:
                        return 200, {"blocked": store.blocked(who)}
                    if method == "POST" and len(parts) == 1:
                        store.block(who, self._body().get("email"))
                        return 200, {"blocked": store.blocked(who)}
                    if method == "POST" and parts == ["blocks", "remove"]:
                        store.unblock(who, self._body().get("email"))
                        return 200, {"blocked": store.blocked(who)}

                # live updates (T31) hold a connection open per open app; on
                # Azure that froze the whole site, so they are off unless
                # LIVE_EVENTS=1, and the page falls back to polling
                if parts and parts[0] == "events" and os.environ.get("LIVE_EVENTS") != "1":
                    return 404, {"error": "live updates are off"}
                if method == "POST" and parts == ["events", "ticket"]:
                    return 200, {"ticket": store.live_ticket(self._who())}
                if method == "GET" and parts == ["events"]:
                    return self._live()

                if parts and parts[0] == "notifications":
                    # what happened, reminders, and which kinds to send (T29)
                    who = self._who()
                    if method == "GET" and parts == ["notifications"]:
                        from urllib.parse import parse_qs, urlparse
                        qs = parse_qs(urlparse(self.path).query)
                        return 200, store.notifications(
                            who, qs.get("limit", [None])[0],
                            qs.get("before", [None])[0])
                    if method == "POST" and parts == ["notifications", "read"]:
                        b = self._body()
                        return 200, {"unread": store.read_notifications(
                            who, b.get("ids"), b.get("all") is True)}
                    if parts == ["notifications", "settings"]:
                        if method == "GET":
                            return 200, {"settings": store.notify_prefs(who)}
                        if method == "POST":
                            return 200, {"settings": store.set_notify_prefs(
                                who, self._body())}

                if method == "GET" and parts == ["open-slots"]:
                    from urllib.parse import parse_qs, urlparse
                    qs = parse_qs(urlparse(self.path).query)
                    get = lambda k, d=None: qs.get(k, [d])[0]
                    return 200, {"slots": store.open_slots(
                        self._who(), get("destination"),
                        get("direction", "from_campus"),
                        get("handbags", 0), get("suitcases", 0),
                        get("party", 1), get("vehicle", "cab"))}

                if method == "POST" and parts == ["signout"]:
                    self._who()
                    store.end_session(self._token())
                    return 200, {"signed_out": True}

                if method == "POST" and parts == ["history", "clear"]:
                    # tidy My trips: only this student's finished trips (T23)
                    return 200, {"cleared": store.clear_history(self._who())}

                if method == "POST" and parts == ["me", "gender"]:
                    # optional; shown to co-riders only with the name (#55, T9)
                    return 200, store.set_gender(self._who(),
                                                 self._body().get("gender"))

                if method == "GET" and parts == ["me"]:
                    return 200, store.profile(self._who())

                if parts and parts[0] == "admin":
                    # T35: admins only; anyone else gets 403 from NotAdmin
                    who, get = self._who(), self._query()
                    if method == "GET" and parts == ["admin", "users"]:
                        return 200, store.admin_users(who, get("limit"),
                                                      get("after"))
                    if method == "GET" and len(parts) == 3 and parts[1] == "users":
                        from urllib.parse import unquote
                        return 200, store.admin_user_history(who,
                                                             unquote(parts[2]))
                    if method == "GET" and parts == ["admin", "rides"]:
                        return 200, store.admin_rides(who, get("limit"),
                                                      get("before"))
                    if method == "GET" and parts == ["admin", "admins"]:
                        return 200, {"admins": store.admins(who)}
                    if method == "POST" and parts == ["admin", "admins"]:
                        return 200, {"admins": store.add_admin(
                            who, self._body().get("email"))}
                    if method == "POST" and parts == ["admin", "admins", "remove"]:
                        return 200, {"admins": store.remove_admin(
                            who, self._body().get("email"))}
                    return 404, {"error": "no such route"}

                if method == "GET" and parts == ["trips"]:
                    # trips, waiting requests and past rides as objects; the
                    # past a page at a time: `past_limit`, `past_before` =
                    # the last page's `past_next` (T27)
                    get = self._query()
                    return 200, store.my_trips(
                        self._who(), get("past_limit") or store.PAST_PAGE,
                        get("past_before"))

                if parts == ["requests"]:
                    who = self._who()
                    if method == "GET":        # only ever your own (T4)
                        # newest first, a page at a time: `limit`, and
                        # `before` = the last page's `next` (T27)
                        get = self._query()
                        size = page_size(get("limit"), store.PAST_PAGE,
                                         store.PAST_PAGE_MAX)
                        page = store.my_requests(who, size + 1, get("before"))
                        return 200, {"requests": page[:size],
                                     "next": (page[size - 1]["request"]
                                              if len(page) > size else None)}
                    if method == "POST":
                        b = self._body()       # any "name" sent is ignored (T14)
                        rid = store.post_request(
                            who, b.get("destination"),
                            b.get("direction", "from_campus"), b.get("slots"),
                            b.get("handbags"), b.get("suitcases"),
                            b.get("party", 1), b.get("vehicle", "cab"),
                            quote=b.get("quote"), place_note=b.get("place_note"))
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
                    if method == "POST" and tail == "edit":
                        # T36: the same fields as posting a trip
                        b = self._body()
                        store.edit_request(
                            who, rid, b.get("destination"),
                            b.get("direction", "from_campus"), b.get("slots"),
                            b.get("handbags"), b.get("suitcases"),
                            b.get("party", 1), b.get("vehicle", "cab"),
                            quote=b.get("quote"), place_note=b.get("place_note"))
                        return 200, store.view(who, rid)
                    if method == "POST" and tail == "quote":
                        # what Ola or Uber shows for this trip (T30)
                        store.set_quote(who, rid, self._body().get("quote"))
                        return 200, store.view(who, rid)
                    if method == "POST" and tail == "seen":
                        store.dismiss_notice(who, rid)
                        return 200, store.view(who, rid)
                    if tail == "messages":
                        # the latest page; `before` = a page's `older` (T27)
                        get = self._query()
                        if method == "GET":
                            return 200, store.messages_page(
                                who, rid, get("limit") or store.CHAT_PAGE,
                                get("before"))
                        if method == "POST":
                            store.send_message(who, rid, self._body().get("body"))
                            return 201, store.messages_page(who, rid)
                    if method == "POST" and tail == "rode":
                        store.confirm_ride(who, rid)
                        return 200, store.view(who, rid)
                    if method == "POST" and tail == "checkin":
                        b = self._body()
                        store.check_in(who, rid, b.get("lat"), b.get("lng"))
                        return 200, store.view(who, rid)
                    if method == "POST" and tail == "no-show":
                        store.report_no_show(who, rid,
                                             self._body().get("handle"))
                        return 200, store.view(who, rid)

                return 404, {"error": "no such route"}
            except AuthError as e:
                return 401, {"error": str(e)}
            except NotYours as e:
                return 403, {"error": str(e)}
            except Busy as e:
                return 503, {"error": str(e)}
            except Error as e:
                return 400, {"error": str(e)}
            except (KeyError, TypeError, ValueError) as e:
                return 400, {"error": f"bad request: {e}"}
            except Exception:
                # Anything else is our bug. Log it, but still answer: before
                # this, the client just saw the connection drop (#23, #24).
                traceback.print_exc()
                return 500, {"error": "something went wrong on our side"}

        def _redirected(self):
            """Send the bare domain to the www address (issue #33).

            Google sign-in only works from the origins listed for our client
            ID, so the app has one address, CANONICAL_HOST. A request for the
            same name without "www." is redirected there, path and query kept;
            301 for reads, 308 for a POST so the method and body survive.
            Every other host (Azure's own name, localhost) is served as before.
            """
            canonical = os.environ.get("CANONICAL_HOST", "").strip().lower()
            host = self.headers.get("Host", "").split(":")[0].strip().lower()
            if not canonical.startswith("www.") or host != canonical[4:]:
                return False
            self.send_response(308 if self.command == "POST" else 301)
            self._secure()
            self.send_header("Location", f"https://{canonical}{self.path}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True

        def do_HEAD(self):
            """Same as GET without a body. BaseHTTPRequestHandler answers 501
            otherwise, which uptime checks and link checkers trip over."""
            if self._redirected():
                return
            out = self._route("GET")
            if out is not None:
                code, payload = out
                raw = json.dumps(payload).encode()
                self.send_response(code)
                self._secure()
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()

        def do_OPTIONS(self):
            """Answer the methods this app actually serves."""
            self.send_response(204)
            self._secure()
            self.send_header("Allow", "GET, HEAD, POST, OPTIONS")
            self.send_header("Content-Length", "0")
            self.end_headers()

        # --- live updates (T31): Server-Sent Events -----------------------
        LIVE_BEAT = 15            # seconds between heartbeats
        LIVE_MAX = 30 * 60        # a connection lasts this long, then the
                                  # page reconnects with a new ticket

        live_now = 0              # open streams, at most MAX_LIVE (T32)
        _live_lock = threading.Lock()

        def _live(self):
            from urllib.parse import parse_qs, urlparse
            ticket = parse_qs(urlparse(self.path).query).get("ticket", [""])[0]
            email = store.use_ticket(ticket)          # AuthError -> 401
            with Handler._live_lock:
                if Handler.live_now >= MAX_LIVE:
                    # the page falls back to polling and retries later
                    return 503, {"error": "too many live connections; "
                                          "updates will come by polling"}
                Handler.live_now += 1
            try:
                return self._stream(email)
            finally:
                with Handler._live_lock:
                    Handler.live_now -= 1

        def _stream(self, email):
            self.send_response(200)
            self._secure()
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            seen = store.changes(email)
            started = time.monotonic()
            try:
                self.wfile.write(b"retry: 3000\nevent: hello\ndata: {}\n\n")
                self.wfile.flush()
                while time.monotonic() - started < self.LIVE_MAX:
                    now = store.wait_change(email, seen, self.LIVE_BEAT)
                    if now == seen:
                        self.wfile.write(b": beat\n\n")
                    else:
                        data = json.dumps({"mine": now[0] != seen[0],
                                           "feed": now[1] != seen[1]})
                        self.wfile.write(f"event: change\ndata: {data}\n\n".encode())
                        seen = now
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass                                   # the page went away
            self.close_connection = True
            return None

        def do_GET(self):
            refused = self._drain()
            if refused:
                return self._send(*refused)
            if self._redirected():
                return
            out = self._route("GET")
            if out is not None:
                self._send(*out)

        def do_POST(self):
            refused = self._drain()
            if refused:
                return self._send(*refused)
            if self._redirected():
                return
            self._send(*self._route("POST"))

    return Handler


_BUSY_BODY = b'{"error": "the app is busy; please try again soon"}'
BUSY_REPLY = (b"HTTP/1.1 503 Service Unavailable\r\n"
              b"Content-Type: application/json\r\nRetry-After: 2\r\n"
              b"Connection: close\r\nContent-Length: "
              + str(len(_BUSY_BODY)).encode() + b"\r\n\r\n" + _BUSY_BODY)


class BoundedServer(ThreadingHTTPServer):
    """A thread per connection, as before, but at most `max_threads` at once
    (T32). One more is answered 503 straight away on the accepting thread,
    so the server keeps answering even when every worker is stuck."""
    daemon_threads = True

    def __init__(self, address, handler, max_threads=None):
        super().__init__(address, handler)
        self.max_threads = max_threads or MAX_THREADS
        self._slots = threading.BoundedSemaphore(self.max_threads)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:
                # read what the client already sent (briefly: this is the
                # accepting thread), or closing with it unread resets the
                # connection and the client never sees the 503
                request.settimeout(0.2)
                try:
                    request.recv(MAX_BODY)
                except OSError:
                    pass
                request.settimeout(2)
                request.sendall(BUSY_REPLY)
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def serve(store=None, port=0, host="127.0.0.1", verifier=None,
          max_threads=None):
    """Start the app. Port 0 picks a free port, which the tests rely on."""
    # threaded, so one slow call to Google cannot hold up other students (#33);
    # the store's transactional lock serialises every database access
    return BoundedServer((host, port),
                         make_handler(store or Store(), verifier), max_threads)


def default_database():
    """DATABASE_URL, or else a SQLite file. On Azure (WEBSITE_HOSTNAME is
    set) that file is kept in /home/data, which survives deploys and
    restarts; `rides.db` in the app folder was replaced by every zip deploy,
    taking every account, trip and credibility score with it (T32)."""
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    if os.environ.get("WEBSITE_HOSTNAME"):
        os.makedirs("/home/data", exist_ok=True)
        return "sqlite:///home/data/rides.db"
    return "sqlite://rides.db"


def main():  # pragma: no cover - entrypoint
    """Run the app. HOST=0.0.0.0 in deployment; DATABASE_URL picks the store."""
    port = int(os.environ.get("PORT", "8000"))
    host = os.environ.get("HOST", "127.0.0.1")
    store = Store(default_database())
    httpd = serve(store, port, host)
    # the go-live wipe and road distances run beside the server, never
    # before it answers (T32, T19)
    start_background_jobs(store)
    where = store.db.describe()
    if not where["kept_across_deploys"]:
        print("WARNING: the database file is replaced on every deploy; "
              "set DATABASE_URL", file=sys.stderr, flush=True)
    print(f"listening on http://{host}:{port} ({store.db.engine})", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
