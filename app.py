#!/usr/bin/env python3
"""Van Command Center - public read-only Guest View. Standard library only."""
import hmac, json, os, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

PORT = int(os.environ.get("PORT", "10000"))
TOKEN = os.environ.get("PUSH_TOKEN", "")
STATE_PATH = "/tmp/guest_state.json"
LOCK = threading.Lock()
STATE = {"snap": None, "received": 0.0}
HERE = os.path.dirname(os.path.abspath(__file__))

def num(v, lo=-1e6, hi=1e6, nd=2):
    try:
        f = float(v)
    except Exception:
        return None
    if f != f or f < lo or f > hi:
        return None
    return round(f, nd)

def txt(v, n=40):
    if v is None:
        return None
    s = str(v)[:n]
    return "".join(c for c in s if c.isalnum() or c in " -_:.,()/'")

def clean_unit(u):
    if not isinstance(u, dict):
        return None
    return {
        "label": txt(u.get("label")), "online": bool(u.get("online")),
        "volts": num(u.get("volts"), 0, 100), "soc": num(u.get("soc"), 0, 100, 1),
        "amps": num(u.get("amps"), -1000, 1000), "temp_f": num(u.get("temp_f"), -100, 300, 1),
        "cell_delta_mv": num(u.get("cell_delta_mv"), 0, 5000, 0), "cycles": num(u.get("cycles"), 0, 100000, 0),
        "remaining_ah": num(u.get("remaining_ah"), 0, 10000, 1), "nominal_ah": num(u.get("nominal_ah"), 0, 10000, 1),
    }

def sanitize(p):
    """Whitelist only. Anything not listed here (shopify, wifi, ips, mac, ...) is dropped."""
    p = p if isinstance(p, dict) else {}
    b = p.get("bank") if isinstance(p.get("bank"), dict) else {}
    state = b.get("state") if b.get("state") in ("Charging", "Discharging", "Idle") else None
    units = [clean_unit(u) for u in (p.get("units") or [])[:4] if isinstance(u, dict)]
    sysd = p.get("system") if isinstance(p.get("system"), dict) else {}
    probes = []
    for pr in (p.get("probes") or [])[:6]:
        if isinstance(pr, dict):
            probes.append({"label": txt(pr.get("label"), 20), "f": num(pr.get("f"), -100, 300, 1)})
    return {
        "ts": num(p.get("ts"), 0, 1e11, 0),
        "bank": {
            "connected": bool(b.get("connected")), "soc": num(b.get("soc"), 0, 100, 1),
            "volts": num(b.get("volts"), 0, 100), "amps": num(b.get("amps"), -2000, 2000),
            "watts": num(b.get("watts"), -100000, 100000, 0), "state": state,
            "remaining_ah": num(b.get("remaining_ah"), 0, 10000, 1), "nominal_ah": num(b.get("nominal_ah"), 0, 10000, 1),
            "temp_f": num(b.get("temp_f"), -100, 300, 1), "hours_left": num(b.get("hours_left"), 0, 10000, 1),
            "reporting": num(b.get("reporting"), 0, 10, 0),
        },
        "units": [u for u in units if u],
        "system": {"cpu_c": num(sysd.get("cpu_c"), -50, 150, 1), "uptime": txt(sysd.get("uptime"), 60)},
        "probes": probes,
    }

def load_state():
    try:
        with open(STATE_PATH) as f:
            d = json.load(f)
        STATE["snap"] = sanitize(d.get("snap"))
        STATE["received"] = float(d.get("received", 0))
    except Exception:
        pass

def guest_status():
    with LOCK:
        snap, rec = STATE["snap"], STATE["received"]
    if not snap:
        return {"online": False, "age_s": None, "snap": None}
    age = max(0, round(time.time() - rec))
    return {"online": age < 90, "age_s": age, "snap": snap}

class H(BaseHTTPRequestHandler):
    server_version = "VanGuest/1.0"
    def log_message(self, *a):
        pass
    def out(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_HEAD(self):
        self.send_response(200); self.end_headers()
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/healthz":
            return self.out(200, {"ok": True})
        if path == "/api/guest-status":
            return self.out(200, guest_status())
        if path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                return self.out(200, f.read(), "text/html; charset=utf-8")
        if path == "/icon.svg":
            with open(os.path.join(HERE, "icon.svg"), "rb") as f:
                return self.out(200, f.read(), "image/svg+xml")
        return self.out(404, {"error": "not found"})
    def do_POST(self):
        if self.path.split("?")[0] != "/api/push":
            return self.out(404, {"error": "not found"})
        auth = self.headers.get("Authorization", "")
        given = auth[7:] if auth.startswith("Bearer ") else ""
        if not TOKEN or not hmac.compare_digest(given.encode(), TOKEN.encode()):
            return self.out(401, {"error": "unauthorized"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 32768:
                return self.out(413, {"error": "bad size"})
            payload = json.loads(self.rfile.read(n))
        except Exception:
            return self.out(400, {"error": "bad json"})
        snap = sanitize(payload)
        with LOCK:
            STATE["snap"], STATE["received"] = snap, time.time()
            try:
                with open(STATE_PATH + ".tmp", "w") as f:
                    json.dump({"snap": snap, "received": STATE["received"]}, f)
                os.replace(STATE_PATH + ".tmp", STATE_PATH)
            except Exception:
                pass
        return self.out(200, {"ok": True})

if __name__ == "__main__":
    load_state()
    ThreadingHTTPServer.daemon_threads = True
    print("guest view on", PORT, flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
