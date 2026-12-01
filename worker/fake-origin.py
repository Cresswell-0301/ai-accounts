#!/usr/bin/env python3
"""Fake "Mac" dashboard origin for the Worker's offline test harness.

usage: fake-origin.py <port> <report-log-path>

  GET  /           -> HTML  "<html><body><h1>LIVE DASH v1</h1></body></html>"
  GET  /data.json  -> JSON
  GET  /updates    -> HTML
  POST /api/report -> needs "Authorization: Bearer testkey" (else 401); appends the
                      body (one line) to <report-log-path>; 200 {"ok":true}
  anything else    -> 404

Binds 127.0.0.1 only. Stdlib only. Handles chunked request bodies (a Worker that
forwards req.body as a stream sends Transfer-Encoding: chunked).
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1])
LOG = sys.argv[2]

PAGES = {
    "/": ("text/html; charset=utf-8", b"<html><body><h1>LIVE DASH v1</h1></body></html>"),
    "/data.json": (
        "application/json",
        json.dumps({"live": True, "dash": "LIVE DASH v1", "accounts": [{"name": "a1", "pct": 42}]}).encode(),
    ),
    "/updates": ("text/html; charset=utf-8", b"<html><body><h1>LIVE UPDATES v1</h1></body></html>"),
}


class H(BaseHTTPRequestHandler):
    server_version = "fake-origin/1"

    def log_message(self, *a):  # quiet
        pass

    def _send(self, status, ctype, body):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _read_body(self):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            out = b""
            while True:
                line = self.rfile.readline().strip()
                size = int(line.split(b";")[0] or b"0", 16)
                if size == 0:
                    # consume trailers up to the blank line
                    while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                        pass
                    return out
                out += self.rfile.read(size)
                self.rfile.readline()  # CRLF after chunk
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n > 0 else b""

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in PAGES:
            ctype, body = PAGES[path]
            return self._send(200, ctype, body)
        return self._send(404, "text/plain", b"not found")

    do_HEAD = do_GET

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        body = self._read_body()
        if path != "/api/report":
            return self._send(404, "text/plain", b"not found")
        if self.headers.get("Authorization") != "Bearer testkey":
            return self._send(401, "application/json", b'{"ok":false,"error":"unauthorized"}')
        with open(LOG, "ab") as f:
            f.write(body.replace(b"\n", b" ") + b"\n")
        return self._send(200, "application/json", b'{"ok":true}')


if __name__ == "__main__":
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
