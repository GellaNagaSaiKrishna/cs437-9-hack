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

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from app.store import Store, Error

STORE = Store("rides.db")
PAGE = (pathlib.Path(__file__).resolve().parent.parent / "index.html").read_text()


class H(BaseHTTPRequestHandler):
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
        if self.path in ("/", "/index.html"):
            return self._send(200, PAGE, "text/html")
        if self.path.startswith("/api/requests"):
            student = self.path.split("student=", 1)[1] if "student=" in self.path else ""
            return self._send(200, json.dumps(STORE.requests_of(student)))
        self._send(404, "{}")

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, json.dumps({"error": "bad json"}))
        try:
            if self.path == "/api/post":
                rid = STORE.post_request(body["student"], body.get("phone", ""),
                                         body["direction"], body["place"],
                                         int(body["window_start"]), int(body["window_end"]))
                return self._send(200, json.dumps({"id": rid}))
            if self.path == "/api/match":
                return self._send(200, json.dumps(STORE.match_for(body["student"], int(body["id"]))))
            if self.path == "/api/accept":
                STORE.accept(body["student"], int(body["id"]))
                return self._send(200, json.dumps({"ok": True}))
            if self.path == "/api/cancel":
                STORE.cancel(body["student"], int(body["id"]))
                return self._send(200, json.dumps({"ok": True}))
        except (Error, KeyError, ValueError) as e:
            return self._send(400, json.dumps({"error": str(e)}))
        self._send(404, "{}")


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    print(f"serving http://localhost:{port}")
    HTTPServer(("0.0.0.0", port), H).serve_forever()
