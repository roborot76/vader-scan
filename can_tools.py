"""
Vader-scan - can_tools.py
Bus-level tools: listen-only recording with marks, sniffer, byte graphs,
ISO-TP / UDS diagnostic decoding, and replay of recordings.

A "session" is one set of frames: either the live capture or a loaded file.
Every frame is kept as a tuple:  (t, id, ext, data)
    t    = seconds since the session started
    id   = CAN identifier (int)
    ext  = True for 29-bit IDs
    data = bytes (0..8)
"""

import csv
import os
import threading
import time
from datetime import datetime

import dbc as dbcmod
import pids as pidtable

LIVE_FRAME_CAP = 2_000_000          # frames kept in memory live (the file keeps all)


# ======================================================================
#  Session: frames + marks, indexed by ID for fast graphs
# ======================================================================
class Session:
    def __init__(self, source, start_wall=None):
        self.source = source                    # "live" or a file name
        self.start_wall = start_wall or datetime.now()
        self.frames = []                        # (t, id, ext, data)
        self.by_id = {}                         # (id, ext) -> [frames]
        self.marks = []                         # (t, text)
        self.sensors = {}                       # name -> [(t, value)]  (vibration etc.)
        self.errors = 0
        self.version = 0                        # bumps on every change (for caches)
        self.lock = threading.Lock()

    def add(self, t, fid, ext, data):
        f = (t, fid, ext, bytes(data))
        with self.lock:
            self.frames.append(f)
            self.by_id.setdefault((fid, ext), []).append(f)
            self.version += 1
            if len(self.frames) > LIVE_FRAME_CAP:
                self._trim()

    def _trim(self):
        cut = len(self.frames) // 5
        self.frames = self.frames[cut:]
        self.by_id = {}
        for f in self.frames:
            self.by_id.setdefault((f[1], f[2]), []).append(f)

    def add_mark(self, t, text):
        with self.lock:
            self.marks.append((t, text))
            self.version += 1

    @property
    def duration(self):
        return self.frames[-1][0] if self.frames else 0.0


# ======================================================================
#  Sniffer: per-ID state, byte by byte
# ======================================================================
class Sniffer:
    def __init__(self):
        self.ids = {}
        self.lock = threading.Lock()

    def update(self, t, fid, ext, data):
        with self.lock:
            self._update(t, fid, ext, data)

    def _update(self, t, fid, ext, data):
        s = self.ids.get((fid, ext))
        if s is None:
            self.ids[(fid, ext)] = {"count": 1, "first": t, "last": t, "period": None,
                                    "data": data, "changed": [t] * len(data),
                                    "nchg": [0] * len(data)}
            return
        dt = t - s["last"]
        s["period"] = dt if s["period"] is None else s["period"] * 0.9 + dt * 0.1
        old, ch, n = s["data"], s["changed"], s["nchg"]
        while len(ch) < len(data):
            ch.append(t)
            n.append(0)
        for i, b in enumerate(data):
            if i >= len(old) or old[i] != b:
                ch[i] = t
                n[i] += 1
        s["data"], s["last"] = data, t
        s["count"] += 1

    def snapshot(self, now, dbc=None):
        rows = []
        with self.lock:
            items = [(k, dict(v, data=v["data"], changed=list(v["changed"]), nchg=list(v["nchg"])))
                     for k, v in self.ids.items()]
        for (fid, ext), s in items:
            rows.append({
                "id": fmt_id(fid, ext), "idnum": fid, "ext": ext,
                "count": s["count"],
                "hz": round(1 / s["period"], 1) if s["period"] else None,
                "age": round(max(0.0, now - s["last"]), 2),
                "bytes": [{"v": f"{b:02X}", "age": round(max(0.0, now - s["changed"][i]), 2),
                           "changes": s["nchg"][i]} for i, b in enumerate(s["data"])],
                "ascii": "".join(chr(b) if 32 <= b < 127 else "." for b in s["data"]),
                "signals": dbc.decode(fid, ext, s["data"]) if dbc else [],
            })
        rows.sort(key=lambda r: (r["ext"], r["idnum"]))
        return rows


def fmt_id(fid, ext):
    return f"{fid:08X}" if ext else f"{fid:03X}"


def parse_id(text):
    text = text.strip().upper().replace("0X", "")
    fid = int(text, 16)
    return fid, (len(text) > 3 or fid > 0x7FF)


# ======================================================================
#  Recorder file format (CSV, opens in Excel too)
#    t,id,ext,dlc,data          t in seconds, id hex, data hex bytes with spaces
#    12.345678,MARK,,,brake pressed
# ======================================================================
class Recorder:
    def __init__(self, folder, prefix="can"):
        os.makedirs(folder, exist_ok=True)
        self.name = datetime.now().strftime(prefix + "_%Y%m%d_%H%M%S.csv")
        self.path = os.path.join(folder, self.name)
        self.f = open(self.path, "w", newline="", encoding="utf-8")
        self.w = csv.writer(self.f)
        self.w.writerow(["t", "id", "ext", "dlc", "data"])
        self.last_flush = time.time()

    def frame(self, t, fid, ext, data):
        self.w.writerow([f"{t:.6f}", fmt_id(fid, ext), int(ext), len(data),
                         " ".join(f"{b:02X}" for b in data)])
        if time.time() - self.last_flush > 0.5:
            self.f.flush()
            self.last_flush = time.time()

    def mark(self, t, text):
        self.w.writerow([f"{t:.6f}", "MARK", "", "", text])
        self.f.flush()

    def start(self, epoch):
        """Wall-clock time of t = 0, so phone/Pi sensor files line up later."""
        self.w.writerow(["0.000000", "START", "", "", f"{epoch:.3f}"])

    def close(self):
        try:
            self.f.close()
        except Exception:
            pass


def load_recording(path, can_module=None):
    """Our CSV natively; PCAN-View .trc, .asc, .blf through python-can."""
    name = os.path.basename(path)
    ext = os.path.splitext(path)[1].lower()
    if ext == ".csv":
        s = Session(name)
        with open(path, newline="", encoding="utf-8") as f:
            r = csv.reader(f)
            next(r, None)
            for row in r:
                if len(row) < 5:
                    continue
                t = float(row[0])
                if row[1] == "MARK":
                    s.marks.append((t, row[4]))
                    continue
                if row[1] == "START":
                    s.start_epoch = float(row[4])
                    continue
                data = bytes(int(x, 16) for x in row[4].split()) if row[4].strip() else b""
                s.add(t, int(row[1], 16), row[2] == "1", data)
        return s
    if can_module is None:
        raise ValueError("python-can is needed to read " + ext + " files")
    s = Session(name)
    t0 = None
    for msg in can_module.LogReader(path):
        if getattr(msg, "is_error_frame", False):
            s.errors += 1
            continue
        if t0 is None:
            t0 = msg.timestamp
        s.add(msg.timestamp - t0, msg.arbitration_id, msg.is_extended_id, bytes(msg.data))
    return s


# ======================================================================
#  Graph signals
#  spec: {kind:"frame", id:"1A0", start:4, len:2, order:"be", signed:false,
#         bit:null, scale:1, offset:0}
#        {kind:"did", resp:"7E8", did:"F190", ...same fields...}
# ======================================================================
def _value(data, spec):
    start, length = int(spec.get("start", 0)), int(spec.get("len", 1))
    if len(data) < start + length:
        return None
    raw = int.from_bytes(data[start:start + length],
                         "little" if spec.get("order") == "le" else "big",
                         signed=bool(spec.get("signed")))
    bit = spec.get("bit")
    if bit not in (None, ""):
        raw = (raw >> int(bit)) & 1
    return raw * float(spec.get("scale", 1) or 1) + float(spec.get("offset", 0) or 0)


def downsample(points, max_points=3000):
    """Keeps min and max of each bucket so spikes never disappear."""
    if len(points) <= max_points:
        return points
    bucket = len(points) / (max_points / 2)
    out, i = [], 0.0
    while int(i) < len(points):
        chunk = points[int(i):int(i + bucket)] or points[int(i):int(i) + 1]
        lo = min(chunk, key=lambda p: p[1])
        hi = max(chunk, key=lambda p: p[1])
        out.extend(sorted({lo, hi}))
        i += bucket
    return out


def series(session, spec, decoded=None, dbc=None):
    pts = []
    kind = spec.get("kind")
    if kind == "sensor":
        return downsample(list(session.sensors.get(spec.get("sensor", ""), [])))
    if kind == "dbc":
        if not dbc:
            raise ValueError("no DBC file loaded")
        fid, ext = parse_id(spec["id"])
        sig = next((x for x in dbc.signals_for(fid, ext) if x["name"] == spec.get("signal")), None)
        if not sig:
            raise ValueError(f"signal {spec.get('signal')} not in {dbc.name}")
        with session.lock:
            frames = list(session.by_id.get((fid, ext), []))
        for t, _, _, d in frames:
            v = dbcmod.extract(d, sig)
            if v is not None:
                pts.append((t, v))
        return downsample(pts)
    if kind == "did":
        resp, _ = parse_id(spec["resp"])
        did = int(spec["did"], 16)
        for m in (decoded or {}).get("messages", []):
            if m["resp_num"] == resp and m.get("did_num") == did and m.get("resp_data") is not None:
                v = _value(m["resp_data"], spec)
                if v is not None:
                    pts.append((m["t"], v))
    else:
        fid, ext = parse_id(spec["id"])
        with session.lock:
            frames = list(session.by_id.get((fid, ext), []))
        for t, _, _, d in frames:
            v = _value(d, spec)
            if v is not None:
                pts.append((t, v))
    return downsample(pts)


# ======================================================================
#  ISO-TP + UDS / OBD decoding
# ======================================================================
UDS = {
    0x01: "OBD current data", 0x02: "OBD freeze frame", 0x03: "OBD stored codes",
    0x04: "OBD clear codes", 0x06: "OBD test results", 0x07: "OBD pending codes",
    0x09: "OBD vehicle info", 0x0A: "OBD permanent codes",
    0x10: "Diagnostic session", 0x11: "ECU reset", 0x14: "Clear DTC info",
    0x19: "Read DTC info", 0x22: "Read data by ID", 0x23: "Read memory",
    0x27: "Security access", 0x28: "Communication control", 0x2A: "Read data periodic",
    0x2C: "Dynamically define ID", 0x2E: "Write data by ID", 0x2F: "IO control",
    0x31: "Routine control", 0x34: "Request download", 0x36: "Transfer data",
    0x37: "Transfer exit", 0x3E: "Tester present", 0x85: "Control DTC setting",
}
NRC = {
    0x10: "general reject", 0x11: "service not supported", 0x12: "sub-function not supported",
    0x13: "wrong message length", 0x14: "response too long", 0x21: "busy, repeat request",
    0x22: "conditions not correct", 0x24: "request sequence error", 0x31: "request out of range",
    0x33: "security access denied", 0x35: "invalid key", 0x36: "exceeded attempts",
    0x37: "time delay not expired", 0x72: "general programming failure",
    0x78: "response pending", 0x7E: "sub-function not supported in session",
    0x7F: "service not supported in session",
}
SESSIONS = {0x01: "default", 0x02: "programming", 0x03: "extended"}


def _is_diag_id(fid, ext):
    if ext:
        return (fid & 0x1FFF0000) in (0x18DA0000, 0x18DB0000)
    return 0x600 <= fid <= 0x7FF


def _is_service_byte(b):
    return b in UDS or (b - 0x40) in UDS or b == 0x7F


def _dtc3(b1, b2, b3):
    letter = "PCBU"[b1 >> 6]
    return f"{letter}{(b1 >> 4) & 3}{b1 & 0xF:X}{b2:02X}-{b3:02X}"


def _hex(b):
    return " ".join(f"{x:02X}" for x in b)


def _ascii(b):
    return "".join(chr(x) if 32 <= x < 127 else "." for x in b)


def isotp_messages(frames):
    """Rebuild whole diagnostic messages from single/first/consecutive frames."""
    buf, out = {}, []
    for t, fid, ext, d in frames:
        if not d or not _is_diag_id(fid, ext):
            continue
        pci = d[0] >> 4
        key = (fid, ext)
        if pci == 0:
            n = d[0] & 0x0F
            if 1 <= n <= len(d) - 1:
                out.append((t, fid, ext, bytes(d[1:1 + n])))
        elif pci == 1 and len(d) >= 8:
            n = ((d[0] & 0x0F) << 8) | d[1]
            if n > 7:
                buf[key] = [n, bytearray(d[2:]), 1, t]
        elif pci == 2 and key in buf:
            n, b, seq, t0 = buf[key]
            if (d[0] & 0x0F) != seq:
                del buf[key]
                continue
            b += d[1:]
            buf[key][2] = (seq + 1) & 0x0F
            if len(b) >= n:
                out.append((t0, fid, ext, bytes(b[:n])))
                del buf[key]
    return [m for m in out if _is_service_byte(m[3][0])]


def _detail(req, resp):
    """Human-readable line for one request/answer pair. Returns (text, did, data)."""
    sid = req[0] if req else (resp[0] - 0x40 if resp and resp[0] != 0x7F else None)
    did, data, text = None, None, ""
    if resp and resp[0] == 0x7F:
        code = resp[2] if len(resp) > 2 else 0
        return f"NEGATIVE: {NRC.get(code, hex(code))}", None, None
    if sid == 0x22 and req and len(req) >= 3:
        did = (req[1] << 8) | req[2]
        text = f"DID {did:04X}"
        if resp and len(resp) >= 3:
            data = resp[3:]
            text += f" = {_hex(data)}"
            if sum(32 <= x < 127 for x in data) >= max(3, len(data) * 0.8):
                text += f'  "{_ascii(data)}"'
    elif sid == 0x19 and req and len(req) >= 2:
        text = f"sub-function {req[1]:02X}"
        if resp and len(resp) >= 3 and req[1] in (0x02, 0x0A):
            recs = resp[3:]
            codes = [f"{_dtc3(*recs[i:i + 3])} (status {recs[i + 3]:02X})"
                     for i in range(0, len(recs) - 3, 4)]
            text += f": {len(codes)} code(s) " + ", ".join(codes)
    elif sid == 0x10 and req and len(req) >= 2:
        text = SESSIONS.get(req[1], f"session {req[1]:02X}")
    elif sid in (0x31, 0x2F, 0x2E) and req and len(req) >= 3:
        if sid == 0x31:
            text = f"routine {['', 'start', 'stop', 'results'][req[1]] if req[1] < 4 else req[1]} " \
                   f"{(req[2] << 8 | req[3]) if len(req) > 3 else 0:04X}"
        else:
            did = (req[1] << 8) | req[2]
            text = f"DID {did:04X} {_hex(req[3:])}"
    elif sid == 0x01 and req and len(req) >= 2 and resp and len(resp) >= 2:
        name, value, unit = pidtable.decode(req[1], resp[2:])
        text = f"PID {req[1]:02X} {name}: {value} {unit}"
    elif sid == 0x27 and req and len(req) >= 2:
        text = f"level {req[1]:02X} ({'seed request' if req[1] % 2 else 'key'})"
    if not text and resp:
        text = _hex(resp[1:])[:80]
    return text, did, data


def decode_diagnostics(session):
    msgs = isotp_messages(session.frames)
    rows, pending = [], []
    for t, fid, ext, p in msgs:
        sid = p[0]
        is_resp = sid == 0x7F or ((sid - 0x40) in UDS)
        if not is_resp:
            pending.append({"t": t, "id": fid, "ext": ext, "req": p})
            pending = [q for q in pending if t - q["t"] < 5.0]
            continue
        want = p[1] if sid == 0x7F else sid - 0x40
        if sid == 0x7F and len(p) > 2 and p[2] == 0x78:
            continue                                    # "busy" - the real answer comes later
        match = None
        for q in reversed(pending):
            if q["req"][0] == want and q["id"] != fid and q["ext"] == ext:
                match = q
                break
        if match and match["id"] not in (0x7DF, 0x18DB33F1):
            pending.remove(match)                       # physical request: one answer
        req = match["req"] if match else None
        text, did, data = _detail(req, p)
        rows.append({
            "t": round(match["t"] if match else t, 4), "latency_ms": round((t - match["t"]) * 1000)
            if match else None,
            "req_id": fmt_id(match["id"], ext) if match else "?", "resp_id": fmt_id(fid, ext),
            "resp_num": fid, "service": UDS.get(want, f"{want:02X}"), "sid": want,
            "request": _hex(req) if req else "", "response": _hex(p),
            "ok": sid != 0x7F, "text": text, "did": f"{did:04X}" if did is not None else "",
            "did_num": did, "resp_data": data,
        })
    for q in pending:                                   # requests nobody answered
        text, did, _ = _detail(q["req"], None)
        rows.append({"t": round(q["t"], 4), "latency_ms": None, "req_id": fmt_id(q["id"], q["ext"]),
                     "resp_id": "-", "resp_num": -1, "service": UDS.get(q["req"][0], "?"),
                     "sid": q["req"][0], "request": _hex(q["req"]), "response": "",
                     "ok": None, "text": (text + "  (no answer)").strip(),
                     "did": f"{did:04X}" if did is not None else "", "did_num": did,
                     "resp_data": None})
    rows.sort(key=lambda r: r["t"])

    # summary: modules (request -> answer IDs) and every DID read, with value history
    modules, dids = {}, {}
    for r in rows:
        key = (r["req_id"], r["resp_id"])
        m = modules.setdefault(key, {"req_id": r["req_id"], "resp_id": r["resp_id"],
                                     "services": set(), "count": 0})
        m["services"].add(r["service"])
        m["count"] += 1
        if r["did"] and r["ok"]:
            k = (r["resp_id"], r["did"])
            d = dids.setdefault(k, {"resp_id": r["resp_id"], "req_id": r["req_id"], "did": r["did"],
                                    "count": 0, "values": set(), "last": "", "ascii": ""})
            d["count"] += 1
            if r["resp_data"] is not None:
                d["values"].add(r["resp_data"])
                d["last"] = _hex(r["resp_data"])
                d["ascii"] = _ascii(r["resp_data"])
    summary_modules = [{**m, "services": sorted(m["services"])} for m in modules.values()]
    summary_dids = [{**{k: v for k, v in d.items() if k != "values"},
                     "distinct": len(d["values"]), "changing": len(d["values"]) > 1}
                    for d in dids.values()]
    summary_dids.sort(key=lambda d: (not d["changing"], d["resp_id"], d["did"]))
    return {"messages": rows, "modules": summary_modules, "dids": summary_dids}


# ======================================================================
#  Sensor CSV import (phone accelerometer, Pi sensor, anything with a time column)
# ======================================================================
def session_start_epoch(session):
    """Wall-clock time of t=0. From the live start, or from a can_YYYYMMDD_HHMMSS name."""
    name = os.path.basename(session.source or "")
    m = None
    for prefix in ("can_", "obd_"):
        if name.startswith(prefix):
            try:
                m = datetime.strptime(name[len(prefix):len(prefix) + 15], "%Y%m%d_%H%M%S")
            except ValueError:
                m = None
    if getattr(session, "start_epoch", None):
        return session.start_epoch
    base = m or session.start_wall
    return base.timestamp()


def parse_sensor_csv(text):
    """First column = time (seconds; or epoch seconds/ms), other numeric columns = channels.
    Returns (times, {column: values}, absolute_time?)."""
    lines = [l for l in text.splitlines() if l.strip()]
    if not lines:
        raise ValueError("empty file")
    delim = ";" if lines[0].count(";") > lines[0].count(",") else ("\t" if "\t" in lines[0] else ",")
    rows = list(csv.reader(lines, delimiter=delim))
    header = [h.strip().strip('"') for h in rows[0]]
    try:
        float(header[0])
        header, data = [f"col{i}" for i in range(len(rows[0]))], rows
    except ValueError:
        data = rows[1:]
    times, cols = [], {h: [] for h in header[1:]}
    for r in data:
        try:
            t = float(r[0])
        except (ValueError, IndexError):
            continue
        vals = []
        for i, h in enumerate(header[1:], start=1):
            try:
                vals.append((h, float(r[i])))
            except (ValueError, IndexError):
                vals.append((h, None))
        times.append(t)
        for h, v in vals:
            cols[h].append(v)
    if not times:
        raise ValueError("no numeric rows found")
    absolute = times[0] > 1e9
    if times[0] > 1e12:                      # epoch milliseconds
        times = [t / 1000 for t in times]
    cols = {h: v for h, v in cols.items() if any(x is not None for x in v)}
    return times, cols, absolute


def add_sensor_channels(session, name, times, cols, absolute, offset=0.0):
    """Align the sensor to the session clock and add each column, plus a vibration
    magnitude (acceleration length minus its average) and its 0.25 s RMS when
    x/y/z-like columns are present."""
    if absolute:
        shift = -session_start_epoch(session)
    else:
        shift = float(offset)
    t = [x + shift for x in times]
    added = []
    for h, vals in cols.items():
        key = f"{name}: {h}"
        session.sensors[key] = [(a, b) for a, b in zip(t, vals) if b is not None]
        added.append(key)
    axes = [h for h in cols if any(k in h.lower() for k in ("x", "y", "z"))][:3]
    if len(axes) == 3:
        mag = []
        for i, a in enumerate(t):
            v = [cols[h][i] for h in axes]
            if None not in v:
                mag.append((a, (v[0] ** 2 + v[1] ** 2 + v[2] ** 2) ** 0.5))
        if mag:
            avg = sum(m for _, m in mag) / len(mag)
            dev = [(a, m - avg) for a, m in mag]
            session.sensors[f"{name}: magnitude - average"] = dev
            rms, win, acc, j = [], 0.25, 0.0, 0
            sq = [d * d for _, d in dev]
            for i in range(len(dev)):
                acc += sq[i]
                while dev[i][0] - dev[j][0] > win:
                    acc -= sq[j]
                    j += 1
                rms.append((dev[i][0], (acc / (i - j + 1)) ** 0.5))
            session.sensors[f"{name}: vibration RMS 0.25 s"] = rms
            added += [f"{name}: magnitude - average", f"{name}: vibration RMS 0.25 s"]
    session.version += 1
    return added


def save_sensor(session, folder, name, times_aligned_pairs):
    """Keep an aligned copy next to the recording, so Load brings it back."""
    base = os.path.splitext(os.path.basename(session.source or "session"))[0]
    path = os.path.join(folder, f"{base}__sensor__{name}.csv")
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        keys = [k for k in session.sensors if k.startswith(name + ": ")]
        w.writerow(["channel", "t", "value"])
        for k in keys:
            for t, v in session.sensors[k]:
                w.writerow([k, f"{t:.6f}", v])
    return path


def load_saved_sensors(session, folder):
    base = os.path.splitext(os.path.basename(session.source or ""))[0]
    if not base or not os.path.isdir(folder):
        return
    for n in os.listdir(folder):
        if n.startswith(base + "__sensor__") and n.endswith(".csv"):
            with open(os.path.join(folder, n), newline="", encoding="utf-8") as f:
                r = csv.reader(f)
                next(r, None)
                for row in r:
                    if len(row) == 3:
                        session.sensors.setdefault(row[0], []).append((float(row[1]), float(row[2])))


# ======================================================================
#  Player: replay a loaded session through the sniffer
# ======================================================================
class Player:
    def __init__(self, session):
        self.session = session
        self.sniffer = Sniffer()
        self.idx = 0
        self.cursor = 0.0
        self.playing = False
        self.speed = 1.0
        self._tick = time.time()

    def _feed_to(self, t):
        fr = self.session.frames
        while self.idx < len(fr) and fr[self.idx][0] <= t:
            f = fr[self.idx]
            self.sniffer.update(*f)
            self.idx += 1
        self.cursor = t

    def tick(self):
        now = time.time()
        if self.playing:
            t = min(self.session.duration, self.cursor + (now - self._tick) * self.speed)
            self._feed_to(t)
            if t >= self.session.duration:
                self.playing = False
        self._tick = now

    def seek(self, t):
        t = max(0.0, min(float(t), self.session.duration))
        if t < self.cursor:
            self.sniffer = Sniffer()
            self.idx = 0
        self._feed_to(t)
        self._tick = time.time()


# ======================================================================
#  Demo bus for the CAN pages (made-up traffic, no hardware needed)
# ======================================================================
class DemoTrafficBus:
    """Periodic frames plus a diagnostic tester talking to two modules.
    0x1A0 bytes 4-5 rise and fall like a brake pressure every 8 s,
    byte 0 bit 0 is a pretend brake switch. All values are made up."""

    def __init__(self):
        self.t0 = time.time()
        self.sched = {0x0C8: 0.010, 0x1A0: 0.020, 0x2B0: 0.100, 0x3E0: 1.0}
        self.next = {k: self.t0 for k in self.sched}
        self.counter = 0
        self.queue = []                 # (time, id, data) scripted diagnostic frames
        self.next_diag = self.t0 + 1.0
        self.diag_step = 0

    def _payload(self, fid, now):
        t = now - self.t0
        phase = t % 8.0
        brake = 2.0 < phase < 5.0
        if fid == 0x0C8:
            self.counter = (self.counter + 1) & 0xFF
            rpm = int(720 + 15 * ((t * 7) % 3))
            return bytes([self.counter, 0x00]) + (rpm * 4).to_bytes(2, "big") + bytes(4)
        if fid == 0x1A0:
            p = int(min(1.0, (phase - 2.0) / 0.5) * 1800) if brake else 0
            return bytes([1 if brake else 0, 0, 0, 0]) + p.to_bytes(2, "big") + bytes(2)
        if fid == 0x2B0:
            gear = [0x50, 0x52, 0x4E, 0x44][int(t // 10) % 4]       # P R N D
            return bytes([gear, 0, 0, 0, 0, 0, 0, 0])
        return bytes([0x12, 0x34, 0x56, 0x78])

    def _isotp(self, fid, payload):
        if len(payload) <= 7:
            return [bytes([len(payload)]) + payload + bytes(7 - len(payload))]
        frames = [bytes([0x10 | (len(payload) >> 8), len(payload) & 0xFF]) + payload[:6]]
        rest, seq = payload[6:], 1
        while rest:
            chunk = rest[:7]
            frames.append(bytes([0x20 | seq]) + chunk + bytes(7 - len(chunk)))
            rest, seq = rest[7:], (seq + 1) & 0x0F
        return frames

    def _script(self, now):
        step = self.diag_step % 4
        self.diag_step += 1
        t = now
        out = []
        def tx(fid, payload, delay=0.004):
            nonlocal t
            fr = self._isotp(fid, payload)
            t += delay
            out.append((t, fid, fr[0]))
            if len(fr) > 1:
                t += 0.003
                out.append((t, fid ^ 0x8, bytes([0x30, 0, 0, 0, 0, 0, 0, 0])))     # flow control from the other side
                for f in fr[1:]:
                    t += 0.001
                    out.append((t, fid, f))
        if step == 0:
            tx(0x7E0, bytes([0x22, 0xF1, 0x90]))
            tx(0x7E8, bytes([0x62, 0xF1, 0x90]) + b"W1Y4DEMO0VADER001")
        elif step == 1:
            tx(0x7E1, bytes([0x19, 0x02, 0xFF]))
            tx(0x7E9, bytes([0x59, 0x02, 0xFF, 0x2B, 0xAD, 0x00, 0x2F, 0x04, 0x01, 0x00, 0x28]))
        elif step == 2:
            pressure = self._payload(0x1A0, now)[4:6]
            tx(0x7E1, bytes([0x22, 0x20, 0x11]))
            tx(0x7E9, bytes([0x62, 0x20, 0x11]) + pressure)
        else:
            tx(0x7E1, bytes([0x22, 0x12, 0x34]))
            tx(0x7E9, bytes([0x7F, 0x22, 0x31]))
        return out

    def recv(self, timeout=None):
        from demo_bus import Msg
        deadline = time.time() + (timeout or 0)
        while True:
            now = time.time()
            if now >= self.next_diag:
                self.queue.extend(self._script(now))
                self.next_diag = now + 0.25
            cands = [(self.next[k], k, None) for k in self.next]
            if self.queue:
                cands.append((self.queue[0][0], self.queue[0][1], "q"))
            when, fid, kind = min(cands)
            if when <= now:
                if kind == "q":
                    _, fid, data = self.queue.pop(0)
                else:
                    self.next[fid] = when + self.sched[fid]
                    data = self._payload(fid, now)
                m = Msg(fid, data)
                m.timestamp = now
                return m
            wait = min(when, deadline) - now
            if wait <= 0:
                return None
            time.sleep(min(wait, 0.005))

    def shutdown(self):
        pass
