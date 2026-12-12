#!/usr/bin/env python3
"""Van Command Center - public read-only Guest View. Standard library only."""
import hmac, json, os, threading, time
from collections import deque
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

PORT = int(os.environ.get("PORT", "10000"))
TOKEN = os.environ.get("PUSH_TOKEN", "")
STATE_PATH = "/tmp/guest_state.json"
HIST_PATH = "/tmp/guest_history.json"
LOCK = threading.Lock()
STATE = {"snap": None, "received": 0.0}
HIST = deque(maxlen=40000)  # compacted: 30 s (3 h) -> 5 min (24 h) -> 30 min (30 d)
KEEP_S = 30 * 86400
HERE = os.path.dirname(os.path.abspath(__file__))
COLS = ["t", "v", "a", "w", "soc", "tf", "b1v", "b1a", "b1s", "b2v", "b2a", "b2s", "cpuf", "cpuc"]
PUSHES = {"n": 0}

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
    return "".join(c for c in str(v)[:n] if c.isalnum() or c in " -_:.,()/'")

def clean_unit(u):
    if not isinstance(u, dict):
        return None
    cells = []
    for c in (u.get("cells") or [])[:8]:
        x = num(c, 0, 6000, 0)
        if x is not None:
            cells.append(int(x))
    return {
        "online": bool(u.get("online")),
        "volts": num(u.get("volts"), 0, 100), "soc": num(u.get("soc"), 0, 100, 1),
        "amps": num(u.get("amps"), -1000, 1000), "temp_f": num(u.get("temp_f"), -100, 300, 1),
        "mos_temp_f": num(u.get("mos_temp_f"), -100, 400, 1),
        "cell_delta_mv": num(u.get("cell_delta_mv"), 0, 5000, 0), "cycles": num(u.get("cycles"), 0, 100000, 0),
        "remaining_ah": num(u.get("remaining_ah"), 0, 10000, 1), "nominal_ah": num(u.get("nominal_ah"), 0, 10000, 1),
        "cells": cells,
        "charge_fet": None if u.get("charge_fet") is None else bool(u.get("charge_fet")),
        "discharge_fet": None if u.get("discharge_fet") is None else bool(u.get("discharge_fet")),
    }

def clean_printer(x):
    x = x if isinstance(x, dict) else {}
    st = x.get("status") if x.get("status") in ("READY", "OFFLINE", "UNKNOWN") else "UNKNOWN"
    return {"name": txt(x.get("name"), 40) or "Label Printer", "status": st, "link": txt(x.get("link"), 30) or "Bluetooth"}

def clean_comms(x):
    x = x if isinstance(x, dict) else {}
    return {"bms_online": num(x.get("bms_online"), 0, 10, 0), "bms_total": num(x.get("bms_total"), 0, 10, 0),
            "samples": num(x.get("samples"), 0, 1e9, 0), "since": num(x.get("since"), 0, 1e11, 0),
            "retention_days": num(x.get("retention_days"), 0, 3650, 0)}


def clean_runtime(x):
    x = x if isinstance(x, dict) else {}
    mode = x.get("mode") if x.get("mode") in ("empty", "full", "standby", "unknown") else "unknown"
    return {"mode": mode, "label": txt(x.get("label"), 30), "hours": num(x.get("hours"), 0, 100000, 2), "text": txt(x.get("text"), 30)}

def clean_health(x):
    x = x if isinstance(x, dict) else {}
    st = x.get("status") if x.get("status") in ("ok", "warn", "critical", "unknown") else "unknown"
    rs = [txt(r, 140) for r in (x.get("reasons") or [])[:6] if isinstance(r, str)]
    return {"status": st, "label": txt(x.get("label"), 20), "reasons": rs}

def clean_energy(x):
    x = x if isinstance(x, dict) else {}
    return {"ah_used": num(x.get("ah_used"), 0, 100000, 2), "ah_charged": num(x.get("ah_charged"), 0, 100000, 2),
            "ah_net": num(x.get("ah_net"), -100000, 100000, 2), "peak_discharge_w": num(x.get("peak_discharge_w"), 0, 100000, 0),
            "peak_charge_w": num(x.get("peak_charge_w"), 0, 100000, 0), "day": txt(x.get("day"), 12)}

def clean_sessions(x):
    out = []
    for s in (x if isinstance(x, list) else [])[:10]:
        if isinstance(s, dict):
            out.append({"start": num(s.get("start"), 0, 1e11, 0), "duration_s": num(s.get("duration_s"), 0, 1e7, 0),
                        "peak_w": num(s.get("peak_w"), -100000, 100000, 0), "peak_a": num(s.get("peak_a"), -2000, 2000, 1),
                        "ah": num(s.get("ah"), 0, 100000, 2), "active": bool(s.get("active"))})
    return out

def sanitize(p):
    """Whitelist only. Anything not listed here (store, wifi, ips, mac, ...) is dropped."""
    p = p if isinstance(p, dict) else {}
    b = p.get("bank") if isinstance(p.get("bank"), dict) else {}
    state = b.get("state") if b.get("state") in ("Charging", "Discharging", "Idle") else None
    units = [clean_unit(u) for u in (p.get("units") or [])[:2] if isinstance(u, dict)]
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
        "runtime": clean_runtime(p.get("runtime")),
        "health": clean_health(p.get("health")),
        "energy_today": clean_energy(p.get("energy_today")),
        "charging_sessions": clean_sessions(p.get("charging_sessions")),
        "comms": clean_comms(p.get("comms")),
    }

def point(snap, t):
    b, u, s = snap["bank"], snap["units"], snap["system"]
    u1 = u[0] if len(u) > 0 else {}
    u2 = u[1] if len(u) > 1 else {}
    cpu = s.get("cpu_c")
    return [round(t), b.get("volts"), b.get("amps"), b.get("watts"), b.get("soc"), b.get("temp_f"),
            u1.get("volts"), u1.get("amps"), u1.get("soc"), u2.get("volts"), u2.get("amps"), u2.get("soc"),
            None if cpu is None else round(cpu * 9 / 5 + 32, 1), cpu]

def save_all():
    try:
        with open(STATE_PATH + ".tmp", "w") as f:
            json.dump({"snap": STATE["snap"], "received": STATE["received"]}, f)
        os.replace(STATE_PATH + ".tmp", STATE_PATH)
        with open(HIST_PATH + ".tmp", "w") as f:
            json.dump(list(HIST), f)
        os.replace(HIST_PATH + ".tmp", HIST_PATH)
    except Exception:
        pass

def load_state():
    try:
        with open(STATE_PATH) as f:
            d = json.load(f)
        STATE["snap"] = sanitize(d.get("snap"))
        STATE["received"] = float(d.get("received", 0))
    except Exception:
        pass
    try:
        with open(HIST_PATH) as f:
            for row in json.load(f)[-40000:]:
                if isinstance(row, list) and len(row) == len(COLS):
                    HIST.append(row)
    except Exception:
        pass

def guest_status():
    with LOCK:
        snap, rec, n = STATE["snap"], STATE["received"], len(HIST)
    if not snap:
        return {"online": False, "age_s": None, "snap": None, "history_points": n}
    age = max(0, round(time.time() - rec))
    return {"online": age < 90, "age_s": age, "snap": snap, "history_points": n}

def compact():
    with LOCK:
        _compact()

def _compact():
    """Keep the in-memory history small: older points get averaged into 5-min / 30-min buckets, >30 d is dropped."""
    now = time.time()
    if True:
        groups, order = {}, []
        for r in sorted(HIST, key=lambda r: r[0]):
            age = now - r[0]
            if age > KEEP_S:
                continue
            size = 0 if age < 10800 else 300 if age < 86400 else 1800
            key = ("raw", r[0]) if size == 0 else (size, int(r[0] // size))
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(r)
        out = []
        for key in order:
            ch = groups[key]
            if len(ch) == 1:
                out.append(ch[0])
                continue
            row = [round(sum(r[0] for r in ch) / len(ch))]
            for c in range(1, len(COLS)):
                vals = [r[c] for r in ch if r[c] is not None]
                row.append(round(sum(vals) / len(vals), 2) if vals else None)
            out.append(row)
        HIST.clear()
        HIST.extend(out)

def guest_history(range_s, start=None, end=None):
    now = time.time()
    if start is not None and end is not None:
        hi = min(end, now + 60)
        lo = max(start, now - KEEP_S)
        if hi - lo < 60:
            lo = hi - 60
    else:
        range_s = max(60, min(KEEP_S, range_s))
        lo, hi = now - range_s, now + 60
    range_s = round(hi - lo)
    with LOCK:
        rows = [r for r in HIST if lo <= r[0] <= hi]
    total = len(rows)
    maxpts = 500
    bsz = max(1, -(-(hi - lo) // maxpts))
    if total > maxpts:  # time-bucket average so mixed-resolution history stays even and tablets stay fast
        groups, order = {}, []
        for r in rows:
            k = int(r[0] // bsz)
            if k not in groups:
                groups[k] = []
                order.append(k)
            groups[k].append(r)
        out = []
        for k in order:
            chunk = groups[k]
            row = [round(sum(r[0] for r in chunk) / len(chunk))]
            for c in range(1, len(COLS)):
                vals = [r[c] for r in chunk if r[c] is not None]
                row.append(round(sum(vals) / len(vals), 2) if vals else None)
            out.append(row)
        rows = out
    return {"range_s": range_s, "lo": round(lo), "hi": round(hi), "cols": COLS, "rows": rows, "raw_points": total, "now": round(time.time())}

def merge_backfill(rows):
    """Add older history sent by the van after a restart. Whitelist numeric columns only."""
    now = time.time()
    clean = []
    for r in rows[:3000]:
        if not isinstance(r, list) or len(r) != len(COLS):
            continue
        t = num(r[0], now - 31 * 86400, now + 60, 0)
        if t is None:
            continue
        clean.append([int(t)] + [num(v, -100000, 100000, 2) for v in r[1:]])
    with LOCK:
        oldest = HIST[0][0] if HIST else None
        add = [r for r in clean if oldest is None or r[0] < oldest]
        merged = sorted(add + list(HIST), key=lambda r: r[0])
        HIST.clear()
        HIST.extend(merged[-40000:])
        save_all()
    compact()
    return len(add), len(HIST)

CK = {"t": 0.0}

class H(BaseHTTPRequestHandler):
    def backfill(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 600000:
                return self.out(413, {"error": "bad size"})
            rows = json.loads(self.rfile.read(n)).get("rows")
            if not isinstance(rows, list):
                raise ValueError
        except Exception:
            return self.out(400, {"error": "bad json"})
        added, total = merge_backfill(rows)
        return self.out(200, {"ok": True, "added": added, "history_points": total})

    server_version = "VanGuest/2.0"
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
        u = urlparse(self.path)
        path = u.path
        if path == "/healthz":
            return self.out(200, {"ok": True})
        if path == "/api/guest-status":
            return self.out(200, guest_status())
        if path == "/api/guest-history":
            q = parse_qs(u.query)
            try:
                r = int(q.get("range", ["3600"])[0])
            except Exception:
                r = 3600
            st = en = None
            try:
                st, en = float(q["start"][0]), float(q["end"][0])
            except Exception:
                st = en = None
            return self.out(200, guest_history(r, st, en))
        if path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                return self.out(200, f.read(), "text/html; charset=utf-8")
        if path == "/slot-grill-logo.png":
            with open(os.path.join(HERE, "slot-grill-logo.png"), "rb") as f:
                return self.out(200, f.read(), "image/png")
        if path == "/icon.svg":
            with open(os.path.join(HERE, "icon.svg"), "rb") as f:
                return self.out(200, f.read(), "image/svg+xml")
        return self.out(404, {"error": "not found"})
    def do_POST(self):
        pth = self.path.split("?")[0]
        if pth not in ("/api/push", "/api/backfill"):
            return self.out(404, {"error": "not found"})
        auth = self.headers.get("Authorization", "")
        given = auth[7:] if auth.startswith("Bearer ") else ""
        if not TOKEN or not hmac.compare_digest(given.encode(), TOKEN.encode()):
            return self.out(401, {"error": "unauthorized"})
        if pth == "/api/backfill":
            return self.backfill()
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 65536:
                return self.out(413, {"error": "bad size"})
            payload = json.loads(self.rfile.read(n))
        except Exception:
            return self.out(400, {"error": "bad json"})
        snap = sanitize(payload)
        now = time.time()
        with LOCK:
            STATE["snap"], STATE["received"] = snap, now
            HIST.append(point(snap, now))
            if len(HIST) > 2800 and now - CK["t"] > 600:
                CK["t"] = now
                _compact()
            PUSHES["n"] += 1
            if PUSHES["n"] % 4 == 0:
                save_all()
        return self.out(200, {"ok": True, "history_points": len(HIST), "oldest": HIST[0][0] if HIST else None})

if __name__ == "__main__":
    load_state()
    ThreadingHTTPServer.daemon_threads = True
    print("guest view on", PORT, flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
