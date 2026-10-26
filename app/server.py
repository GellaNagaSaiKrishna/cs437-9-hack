"""Tiny web app for the cab-sharing platform. Standard library only.

    python3 app/server.py          # serves http://localhost:8000

A single page plus a small JSON API over the Store. Identity is picked in the
page (a demo stand-in for @iitgn.ac.in Google sign-in, which is a later
feature); the domain rule is still enforced server-side.
"""
import json
import pathlib
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from app.store import Store, Error

PAGE = (pathlib.Path(__file__).resolve().parent.parent / "index.html").read_text(encoding="utf-8")


class H(BaseHTTPRequestHandler):
    store = None  # set by serve(); tests give it an in-memory Store

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in ("/", "/index.html"):
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if url.path == "/api/requests":
            # Only the named student's own requests (S3: nobody browses others).
            # The page sends the email URL-encoded, so decode it here.
            student = parse_qs(url.query).get("student", [""])[0]
            return self._send(200, json.dumps(self.store.requests_of(student)))
        self._send(404, "{}")

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, json.dumps({"error": "bad json"}))
        try:
            if self.path == "/api/post":
                rid = self.store.post_request(body["student"], body.get("phone", ""),
                                         body["direction"], body["place"],
                                         int(body["window_start"]), int(body["window_end"]))
                return self._send(200, json.dumps({"id": rid}))
            if self.path == "/api/match":
                return self._send(200, json.dumps(self.store.match_for(body["student"], int(body["id"]))))
            if self.path == "/api/accept":
                self.store.accept(body["student"], int(body["id"]))
                return self._send(200, json.dumps({"ok": True}))
            if self.path == "/api/cancel":
                self.store.cancel(body["student"], int(body["id"]))
                return self._send(200, json.dumps({"ok": True}))
        except (Error, KeyError, ValueError) as e:
            return self._send(400, json.dumps({"error": str(e)}))
        self._send(404, "{}")


def serve(store, port=8000, host="0.0.0.0"):
    """An HTTPServer bound to `store`. Port 0 picks a free port (for tests)."""
    handler = type("Handler", (H,), {"store": store})
    return HTTPServer((host, port), handler)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    print(f"serving http://localhost:{port}")
    serve(Store("rides.db"), port).serve_forever()
