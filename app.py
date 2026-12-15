"""pendick.com - static Slot Grill fuel metrics page. Accepts no telemetry."""
import os
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse

PORT = int(os.environ.get("PORT", "10000"))
HERE = os.path.dirname(os.path.abspath(__file__))

# Remove any telemetry left on disk by the old guest view.
for _p in ("/tmp/guest_state.json", "/tmp/guest_history.json",
           "/tmp/guest_state.json.tmp", "/tmp/guest_history.json.tmp"):
    try:
        os.remove(_p)
    except OSError:
        pass

FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/slot-grill-logo.png": ("slot-grill-logo.png", "image/png"),
}

class H(BaseHTTPRequestHandler):
    server_version = "pendick"
    sys_version = ""
    def log_message(self, *a):
        pass
    def out(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/healthz":
            return self.out(200, '{"ok": true}')
        if path in FILES:
            name, ctype = FILES[path]
            with open(os.path.join(HERE, name), "rb") as f:
                return self.out(200, f.read(), ctype)
        return self.out(404, '{"error": "not found"}')
    do_HEAD = do_GET
    def reject(self):
        # No telemetry is accepted or stored.
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if 0 < n <= 1000000:
                self.rfile.read(n)
        except Exception:
            pass
        return self.out(410, '{"error": "gone"}')
    do_POST = do_PUT = do_PATCH = do_DELETE = reject

if __name__ == "__main__":
    ThreadingHTTPServer.daemon_threads = True
    print("pendick static page on", PORT, flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
