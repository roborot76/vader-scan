"""
Vader-scan - vader_scan.py   (step 1)
Your own offline OBD-II scan tool: PEAK PCAN-USB + this program + a browser.

Run (vehicle):   python vader_scan.py
Run (no van):    python vader_scan.py --demo
Then the page opens by itself at http://127.0.0.1:8090

OBD page (/):   connect, VIN / calibration IDs, read codes (stored, pending,
                permanent) with freeze frame, clear codes, live data with CSV logging.
CAN page (/can): listen-only recording with marks, sniffer, byte graphs,
                diagnostic (ISO-TP / UDS) decoding, replay of recordings
                (ours .csv, PCAN-View .trc, .asc, .blf).
"""

import argparse
import csv
import json
import os
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import can_tools
import dbc as dbcmod
import dtc_codes
import uds_tools
import vehicles
import vin as vinmod
import pids as pidtable
import gauges as gaugemod
from obd import ObdError, ObdLink
import kline

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(HERE, "logs")
REC_DIR = os.path.join(HERE, "recordings")
DBC_DIR = os.path.join(HERE, "dbc")
VEH_DIR = os.path.join(HERE, "vehicles")
REC_TYPES = (".csv", ".trc", ".asc", ".blf")
AUTO_BITRATES = (500000, 250000, 125000, 1000000)
PORT = 8090


class Scanner:
    """Owns the CAN bus. One lock, so only one request is on the wire at a time."""

    def __init__(self, demo, channel, opts=None):
        self.demo = demo
        self.channel = channel
        # interface: pcan (Windows/Linux PEAK driver), socketcan (Linux kernel driver, e.g. Pi),
        #            kline (KKL cable / K-line chip), elm (STN1110/ELM327 board)
        self.opts = opts or {"interface": "pcan"}
        self.iface = self.opts.get("interface", "pcan")
        self.lock = threading.Lock()
        self.link = None
        self.live_pids = {}         # ecu_id -> [pids]
        self.latest = {}            # "ECU/PID" -> row for the page
        self.live_on = False
        self.log_file = None
        self.log_writer = None
        self.log_name = ""
        self.sweep_ms = 0
        # CAN page
        self.can_lock = threading.RLock()
        self.can_mode = "idle"      # idle / listening / stopped / replay
        self.can_bus = None
        self.can_thread = None
        self.session = None
        self.sniffer = None
        self.recorder = None
        self.player = None
        self.bitrate = None
        self.can_error = ""
        self.wall_zero = 0.0
        self._decoded = (None, None, 0.0)   # cache: (result, (session, version), time)
        self.active = None          # recording of everything the OBD page sends/receives
        self.dbc = None
        self.job = None             # DID scan / module search running in the background
        self.watch = None           # DID watch running in the background
        self.garage = vehicles.Garage(VEH_DIR)
        # Gauges page
        self.g_raw = {}             # (ecu, pid) -> (answer bytes, time) - shared with the live loop
        self.g_cards = []           # keys on screen
        self.g_need = {}            # pid -> {ecu ids} the cards need asked
        self.g_on = False
        self.g_poll = 0.0
        self.g_sweep_ms = 0

    # ---------- bus ----------
    def open(self):
        if self.can_mode == "listening":
            self.listen_stop()           # one owner of the PCAN at a time
        if self.link:
            return
        o = self.opts
        if self.iface == "kline":
            factory = None
            if self.demo:
                import sim_kline
                factory = lambda: sim_kline.SimKLineSerial("iso9141" if o.get("demo_9141") else "kwp")
            t = kline.RawKLine(o.get("port"), o.get("init", "auto"), o.get("lline", "none"), factory)
            self.link = kline.KLineLink(t)
        elif self.iface == "elm":
            factory = None
            if self.demo:
                import sim_kline
                factory = sim_kline.SimElmSerial
            t = kline.ElmAdapter(o.get("port"), o.get("protocol", "auto"), int(o.get("baud", 9600)), factory)
            self.link = kline.KLineLink(t)
        elif self.demo:
            from demo_bus import DemoBus, DemoCan
            self.link = ObdLink(DemoBus(), DemoCan)
        else:
            import can          # python-can
            if self.iface == "socketcan":
                self._socketcan_setup(500000, listen_only=False)
                bus = can.Bus(interface="socketcan", channel=self.channel)
            else:                # PEAK driver (PCANBasic.dll on Windows, libpcanbasic on Linux)
                bus = can.Bus(interface="pcan", channel=self.channel, bitrate=500000)
            self.link = ObdLink(bus, can)
        self.link.kind = getattr(self.link, "kind", "can")
        self._start_active()

    def _socketcan_setup(self, bitrate, listen_only):
        """Linux (Pi): the PCAN-USB appears as can0 through the kernel's peak_usb driver.
        The bit rate and listen-only are set on the interface itself."""
        import subprocess
        cmds = [["sudo", "ip", "link", "set", self.channel, "down"],
                ["sudo", "ip", "link", "set", self.channel, "up", "type", "can", "bitrate", str(bitrate)]
                + (["listen-only", "on"] if listen_only else [])]
        for c in cmds:
            r = subprocess.run(c, capture_output=True, text=True)
            if r.returncode != 0 and "down" not in c:
                raise ObdError(f"Could not set up {self.channel}: {r.stderr.strip() or r.stdout.strip()} "
                               f"(command: {' '.join(c)})")

    # ---------- actions ----------
    def connect(self):
        with self.lock:
            self.open()
            self.g_raw = {}                      # answers from a previous vehicle don't carry over
            result = self.link.connect()
            result.update(self.link.vehicle_info())
            sup = self.link.supported_pids(0x01)
            self.live_pids = {e: [p for p in ps if p not in pidtable.BITMAP_PIDS]
                              for e, ps in sup.items()}
            result["live_pid_count"] = {self.link.ecu_name(e): len(p)
                                        for e, p in self.live_pids.items()}
            result["demo"] = self.demo
            result["interface"] = self.link.kind
            result["vehicle"] = vinmod.describe(result.get("vin"))
            result["visit"] = self.garage.open_visit(result)
            if self.active:
                vid = result["visit"]["id"] if result["visit"] else None
                if self.active.get("visit") not in (None, vid):
                    self.active["rec"].close()           # new visit -> its own recording
                    self._start_active()
                self.active["visit"] = vid
                self.garage.record("recording", self.active["rec"].name)
            return result

    def codes(self):
        with self.lock:
            self._need_link()
            out = {}
            for label, mode in (("stored", 0x03), ("pending", 0x07), ("permanent", 0x0A)):
                for ecu, codes in self.link.read_dtcs(mode).items():
                    out.setdefault(ecu, {"stored": [], "pending": [], "permanent": []})
                    out[ecu][label] = [{"code": c, "text": dtc_codes.describe(c)}
                                       for c in codes]
            mil = {}
            for ecu, d in self.link.read_pid(0x01).items():
                mil[self.link.ecu_name(ecu)] = bool(d[0] & 0x80)
            result = {"ecus": out, "mil": mil}
            self.garage.record("codes", result)
            return result

    def freeze(self):
        with self.lock:
            self._need_link()
            frames = {}
            sup = self.link.supported_pids(0x02, frame=0)
            for ecu, plist in sup.items():
                name = self.link.ecu_name(ecu)
                cause = self.link.read_pid(0x02, mode=0x02, only=ecu).get(ecu)
                if not cause or cause[:2] == b"\x00\x00":
                    continue                            # no freeze frame stored
                rows = []
                for pid in plist:
                    if pid in pidtable.BITMAP_PIDS or pid == 0x02:
                        continue
                    data = self.link.read_pid(pid, mode=0x02, only=ecu).get(ecu)
                    if data:
                        for sub, n, val, u in pidtable.decode_rows(pid, data):
                            rows.append({"pid": sub, "name": n, "value": val, "unit": u})
                frames[name] = {"cause": ObdLink.decode_dtc(cause[0], cause[1]), "values": rows}
            self.garage.record("freeze", frames)
            return frames

    def clear(self):
        with self.lock:
            self._need_link()
            result = self.link.clear_dtcs()
            self.garage.record("cleared", result)
            return result

    def _need_link(self):
        if not self.link or not self.link.ecus:
            raise ObdError("Not connected - press Connect first.")

    # ---------- live data (background thread) ----------
    def live_start(self):
        self._need_link()
        if not self.live_on:
            self.live_on = True
            threading.Thread(target=self._live_loop, daemon=True).start()

    def live_stop(self):
        self.live_on = False
        self.log_stop()

    def _live_loop(self):
        """Ask each PID ONCE (functional request) and take every module's answer.
        With 4 modules answering the same PIDs this is about 4x faster than
        asking each module in turn."""
        by_pid = {}
        for ecu, plist in self.live_pids.items():
            for pid in plist:
                by_pid.setdefault(pid, set()).add(ecu)
        while self.live_on:
            t_start = time.time()
            with self.lock:
                for pid in sorted(by_pid):
                    if not self.live_on:
                        break
                    answers = self.link.read_pid(pid, expect=by_pid[pid])
                    stamp = time.time()
                    for ecu, data in answers.items():
                        self.g_raw[(ecu, pid)] = (bytes(data), stamp)
                        en = self.link.ecu_name(ecu)
                        for sub, name, value, unit in pidtable.decode_rows(pid, data):
                            self.latest[f"{en}/{sub}"] = {"ecu": en, "pid": sub, "name": name,
                                                          "value": value, "unit": unit, "t": stamp}
                            if self.log_writer:
                                self.log_writer.writerow([
                                    datetime.fromtimestamp(stamp).isoformat(timespec="milliseconds"),
                                    en, sub, name, value, unit])
            if self.log_file:
                self.log_file.flush()
            self.sweep_ms = int((time.time() - t_start) * 1000)
            time.sleep(0.05)

    def log_start(self):
        self.live_start()
        if self.log_file:
            return self.log_name
        os.makedirs(LOG_DIR, exist_ok=True)
        self.log_name = datetime.now().strftime("live_%Y%m%d_%H%M%S.csv")
        self.log_file = open(os.path.join(LOG_DIR, self.log_name), "w", newline="", encoding="utf-8")
        self.log_writer = csv.writer(self.log_file)
        self.log_writer.writerow(["time", "ecu", "pid", "name", "value", "unit"])
        self.garage.record("recording", "logs/" + self.log_name)
        return self.log_name

    def log_stop(self):
        f, self.log_file, self.log_writer = self.log_file, None, None
        if f:
            f.close()


    # ---------- recording of the OBD page's own traffic ----------
    def _start_active(self):
        """Everything the OBD page sends and receives is recorded too, so the
        CAN page (sniffer, graph, diagnostics) can look at it.
        On K-line / J1850 the messages go to a text log in logs folder instead."""
        if self.link.kind != "can":
            os.makedirs(LOG_DIR, exist_ok=True)
            name = datetime.now().strftime("kline_%Y%m%d_%H%M%S.txt")
            f = open(os.path.join(LOG_DIR, name), "w", encoding="utf-8")
            f.write("# Vader-scan K-line / J1850 message log: time, direction, bytes (hex)\n")
            zero = time.time()

            def log(direction, data):
                f.write(f"{time.time() - zero:.3f} {direction} {' '.join(f'{b:02X}' for b in data)}\n")
                f.flush()
            self.link.t.on_message = log
            self.active = {"rec": _TextRec(f, "logs/" + name), "zero": zero, "kline": True}
            return
        session = can_tools.Session("active")
        rec = can_tools.Recorder(REC_DIR, prefix="obd")
        session.source = rec.name
        zero = time.time()
        rec.start(zero)
        session.start_epoch = zero
        self.active = {"session": session, "rec": rec, "sniffer": can_tools.Sniffer(), "zero": zero}
        self.link.on_frame = self._active_frame
        if self.can_mode in ("idle", "stopped", "active"):
            self.session, self.sniffer, self.player = session, self.active["sniffer"], None
            self.can_mode = "active"
            self.wall_zero = zero

    def _active_frame(self, fid, ext, data):
        a = self.active
        if not a or a.get("kline"):
            return
        t = time.time() - a["zero"]
        a["session"].add(t, fid, ext, data)
        a["sniffer"].update(t, fid, ext, data)
        a["rec"].frame(t, fid, ext, data)

    def _stop_active(self):
        if self.active:
            self.active["rec"].close()
            self.active = None
        self.watch_stop()
        self.job_cancel()
        if self.can_mode == "active":
            self.can_mode = "stopped"

    # ---------- mode 06 ----------
    def mode06(self):
        with self.lock:
            self._need_link()
            result = self.link.mode06()
        self.garage.record("mode06", result)
        return result

    # ---------- module reader (UDS, read-only) ----------
    def _uds(self):
        with self.lock:
            self.open()
        return uds_tools.Reader(self.link, self.lock)

    def uds(self, action, body):
        r = self._uds()
        req, resp = body.get("req", ""), body.get("resp", "")
        key = f"{str(req).upper()}>{str(resp).upper()}"
        if action == "ident":
            rows = r.identify(req, resp)
            self.garage.record("module_ident", rows, key)
            return {"rows": rows}
        if action == "read":
            return {"rows": r.read_dids(req, resp, body.get("dids", ""))}
        if action == "dtc":
            res = r.read_dtcs(req, resp, body.get("sub", "02"), body.get("mask", "FF"))
            if res.get("note") != "no answer":
                self.garage.record("module_codes", res, key)
            return res
        if action == "raw":
            return r.raw(req, resp, body.get("hex", ""))
        raise ObdError("unknown action")

    def job_start(self, kind, body):
        self.job_cancel()
        r = self._uds()
        self.job = uds_tools.Job(kind, r, body)
        self.job.start()
        return self.job.status()

    def job_status(self):
        return self.job.status() if self.job else {"state": "none"}

    def job_cancel(self):
        if self.job:
            self.job.cancel()
        return self.job_status()

    def watch_start(self, body):
        self.watch_stop()
        r = self._uds()
        self.watch = uds_tools.Watch(r, body.get("req", ""), body.get("resp", ""),
                                     body.get("dids", ""), body.get("interval_ms", 200))
        self.watch.start()
        return self.watch.status()

    def watch_status(self):
        return self.watch.status() if self.watch else {"on": False, "rows": []}

    def watch_stop(self):
        if self.watch:
            self.watch.stop()
        return self.watch_status()

    # ---------- Gauges page ----------
    def _connected_vin(self):
        if self.link and getattr(self.link, "ecus", None) and self.garage.visit:
            return self.garage.visit["vin"]
        return None

    def _bus_source(self):
        """Where bus frames come from: the OBD connection's own traffic, or the CAN page listening."""
        if self.active and not self.active.get("kline"):
            return self.active["sniffer"], time.time() - self.active["zero"]
        if self.can_mode == "listening" and self.sniffer:
            return self.sniffer, time.time() - self.wall_zero
        return None, 0.0

    def gauges_get(self, vin=None):
        """The list for the side panel. Connected: built fresh from what the vehicle
        offers and saved for its VIN. Not connected: the saved list of the last VIN."""
        cvin = self._connected_vin()
        vin = cvin or vin or self.garage.gauges_last_vin()
        saved = self.garage.gauges_load(vin) if vin else {"catalog": [], "used": [], "dbc": ""}
        if cvin:
            if not self.dbc and saved["dbc"] and os.path.isfile(os.path.join(DBC_DIR, saved["dbc"])):
                self.dbc = dbcmod.load(os.path.join(DBC_DIR, saved["dbc"]))
            cat = gaugemod.catalog(self.live_pids, self.link.ecu_name, self.dbc,
                                   bus_ok=self.link.kind == "can")
            saved = self.garage.gauges_save(cvin, catalog=cat,
                                            dbc=self.dbc.name if self.dbc else saved["dbc"])
        veh = vinmod.describe(vin) if vin and not vin.startswith("NO_VIN") else ""
        return {"vin": vin or "", "vehicle": veh, "connected": bool(cvin),
                "listening": self.can_mode == "listening", "demo": self.demo,
                "catalog": saved["catalog"], "used": saved["used"], "dbc": saved["dbc"],
                "dbc_files": self.dbc_files()["files"], "updated": saved.get("updated", "")}

    def gauges_set(self, body):
        """Cards on screen changed. body: {"cards": [keys], "used": [{key,min,max}], "dbc": name}."""
        cvin = self._connected_vin()
        if "dbc" in body and (body["dbc"] or "") != (self.dbc.name if self.dbc else ""):
            self.dbc_load(body["dbc"] or "")
        self.g_cards = [k for k in body.get("cards", []) if isinstance(k, str)][:40]
        self.g_need = gaugemod.obd_pids(self.g_cards)
        self.g_poll = time.time()
        if cvin and not self.g_on:
            self.g_on = True
            threading.Thread(target=self._gauge_loop, daemon=True).start()
        vin = cvin or body.get("vin")
        if vin:
            changes = {"used": body.get("used", [])[:24]}
            if "dbc" in body:
                changes["dbc"] = body["dbc"] or ""
            self.garage.gauges_save(vin, **changes)
        if "dbc" in body:
            return self.gauges_get(vin)
        return {"ok": True, "obd": len(self.g_need)}

    def gauges_values(self):
        """Called by the page about 4 times a second. Keeps the gauge loop alive."""
        self.g_poll = time.time()
        if self._connected_vin() and not self.g_on:
            self.g_on = True
            threading.Thread(target=self._gauge_loop, daemon=True).start()
        sniffer, now_rel = self._bus_source()
        now = time.time()
        out = {}
        for k in self.g_cards:
            if k.startswith("obd:"):
                r = gaugemod.obd_value(k, self.g_raw)
                if r:
                    out[k] = {"v": r[0], "text": r[1], "age": round(now - r[2], 2)}
            elif k.startswith("bus:"):
                r = gaugemod.bus_value(k, sniffer, self.dbc, now_rel)
                if r:
                    out[k] = {"v": r[0], "text": r[1], "age": round(r[2], 2)}
        return {"values": out, "connected": bool(self._connected_vin()),
                "listening": self.can_mode == "listening",
                "sweep_ms": self.sweep_ms if self.live_on else self.g_sweep_ms,
                "obd": len(self.g_need), "live_page": self.live_on}

    def _gauge_loop(self):
        """Ask only the PIDs on screen. With no OBD cards, just keep reading the
        bus so bus cards stay current. Stops 5 s after the page stops asking."""
        try:
            while self.g_on and time.time() - self.g_poll < 5 and self._connected_vin():
                if self.live_on:                    # OBD page's live data is already sweeping
                    time.sleep(0.2)
                    continue
                t0 = time.time()
                with self.lock:
                    if not self.link:
                        break
                    if self.g_need:
                        for pid in sorted(self.g_need):
                            ecus = self.g_need.get(pid)
                            if not ecus:
                                continue
                            answers = self.link.read_pid(pid, expect=ecus)
                            stamp = time.time()
                            for ecu, data in answers.items():
                                self.g_raw[(ecu, pid)] = (bytes(data), stamp)
                    elif self.link.kind == "can":
                        while self.link._recv(0) is not None:   # passes every frame to the sniffer
                            pass
                self.g_sweep_ms = int((time.time() - t0) * 1000) if self.g_need else 0
                time.sleep(0.02)
        finally:
            self.g_on = False

    # ---------- Phone page ----------
    def phone_state(self):
        """Small status for the phone page: vehicle, connection, and the recording
        that runs automatically while connected."""
        cvin = self._connected_vin()
        out = {"connected": bool(cvin), "vin": cvin or "", "demo": self.demo,
               "vehicle": vinmod.describe(cvin) if cvin and not cvin.startswith("NO_VIN") else "",
               "listening": self.can_mode == "listening", "rec": None}
        v = self.garage.summary()
        if v:
            out["name"] = v.get("name", "")
        a = self.active
        if a:
            marks = a.get("marks", 0) if a.get("kline") else len(a["session"].marks)
            out["rec"] = {"name": a["rec"].name, "seconds": int(time.time() - a["zero"]), "marks": marks}
        return out

    # ---------- DBC ----------
    def dbc_files(self):
        os.makedirs(DBC_DIR, exist_ok=True)
        files = sorted(n for n in os.listdir(DBC_DIR) if n.lower().endswith(".dbc"))
        return {"files": files, "loaded": self.dbc.name if self.dbc else "",
                "signals": self.dbc.listing() if self.dbc else []}

    def dbc_load(self, name):
        if not name:
            self.dbc = None
            return self.dbc_files()
        path = os.path.join(DBC_DIR, os.path.basename(name))
        if not os.path.isfile(path):
            raise ObdError(f"DBC not found: {name}")
        self.dbc = dbcmod.load(path)
        return self.dbc_files()

    def dbc_save(self, body):
        spec = body.get("spec", {})
        fname = os.path.basename(body.get("file") or "my_signals.dbc")
        if not fname.lower().endswith(".dbc"):
            fname += ".dbc"
        if spec.get("kind") != "frame":
            raise ObdError("Only frame-byte signals can be saved to a DBC.")
        fid, ext = can_tools.parse_id(spec["id"])
        sig = dbcmod.signal_from_bytes(spec.get("label") or f"S_{spec['id']}_{spec.get('start', 0)}",
                                       int(spec.get("start", 0)), int(spec.get("len", 1)),
                                       spec.get("order", "be"), bool(spec.get("signed")),
                                       spec.get("bit"), float(spec.get("scale") or 1),
                                       float(spec.get("offset") or 0), spec.get("unit", ""))
        os.makedirs(DBC_DIR, exist_ok=True)
        path = os.path.join(DBC_DIR, fname)
        written = dbcmod.append_signal(path, fid, ext, sig)
        if not self.dbc or self.dbc.name == fname:
            self.dbc = dbcmod.load(path)
        return {"file": fname, "signal": written, **self.dbc_files()}

    # ---------- sensor files (vibration) ----------
    def sensor_import(self, text, name, offset):
        s = self.session
        if not s:
            raise ObdError("Record or load a recording first, then import the sensor file.")
        name = "".join(c for c in (name or "phone") if c.isalnum() or c in "-_ ") or "phone"
        times, cols, absolute = can_tools.parse_sensor_csv(text)
        for k in [k for k in s.sensors if k.startswith(name + ": ")]:
            del s.sensors[k]
        added = can_tools.add_sensor_channels(s, name, times, cols, absolute, offset or 0)
        if s.source and s.source.endswith(".csv"):
            can_tools.save_sensor(s, REC_DIR, name, None)
        return {"channels": added, "aligned": "by clock" if absolute else f"offset {float(offset or 0):.3f} s"}

    # ---------- CAN: listen-only capture ----------
    def _open_passive(self, bitrate):
        """Open the PCAN in listen-only: it never sends, never acknowledges."""
        import can
        if self.iface == "socketcan":
            self._socketcan_setup(bitrate, listen_only=True)
            return can.Bus(interface="socketcan", channel=self.channel)
        try:
            bus = can.Bus(interface="pcan", channel=self.channel, bitrate=bitrate,
                          state=can.BusState.PASSIVE)
        except TypeError:
            bus = can.Bus(interface="pcan", channel=self.channel, bitrate=bitrate)
            bus.state = can.BusState.PASSIVE
        state = getattr(bus, "state", "not reported")
        if state != "not reported" and state != can.BusState.PASSIVE:
            bus.shutdown()
            raise RuntimeError("PCAN did not accept listen-only mode - not recording.")
        return bus

    def _auto_bitrate(self):
        """Listen 1 s at each common bit rate; pick the one with clean traffic."""
        best, report = None, []
        for br in AUTO_BITRATES:
            frames = errors = 0
            try:
                bus = self._open_passive(br)
            except Exception as e:
                report.append(f"{br // 1000}k: {e}")
                continue
            end = time.time() + 1.0
            while time.time() < end:
                try:
                    m = bus.recv(0.1)
                except Exception:
                    errors += 1
                    continue
                if m is None:
                    continue
                if getattr(m, "is_error_frame", False):
                    errors += 1
                else:
                    frames += 1
            bus.shutdown()
            report.append(f"{br // 1000}k: {frames} frames, {errors} errors")
            score = frames if errors == 0 else frames / (errors + 1) / 10
            if frames and (best is None or score > best[1]):
                best = (br, score)
        chosen = best[0] if best else 500000
        note = ("" if best else "no traffic at any rate - using 500k (OBD-II standard). ") + \
               " | ".join(report)
        return chosen, note

    def listen_start(self, bitrate="500000"):
        if self.iface in ("kline", "elm"):
            raise ObdError("The CAN page needs the PCAN. Vader-scan was started for K-line / J1850 "
                           "(one tester talking to one ECU - there's no bus traffic to record).")
        with self.can_lock:
            if self.can_mode == "listening":
                return self.can_state()
            self.live_stop()
            if self.link:                               # the OBD side lets go of the PCAN
                self._stop_active()
                try:
                    self.link.bus.shutdown()
                except Exception:
                    pass
                self.link = None
            self.player = None
            self.can_error = ""
            if self.demo:
                bus, br, note = can_tools.DemoTrafficBus(), 500000, "demo traffic"
            elif str(bitrate) == "auto":
                br, note = self._auto_bitrate()
                bus = self._open_passive(br)
            else:
                br, note = int(bitrate), ""
                bus = self._open_passive(br)
            self.can_bus, self.bitrate = bus, br
            self.session = can_tools.Session("live")
            self.sniffer = can_tools.Sniffer()
            self.recorder = can_tools.Recorder(REC_DIR)
            self.session.source = self.recorder.name
            self.garage.record("recording", self.recorder.name)
            self.wall_zero = time.time()
            self.can_mode = "listening"
            self.can_note = note
            self.can_thread = threading.Thread(target=self._listen_loop, daemon=True)
            self.can_thread.start()
            return self.can_state()

    def _listen_loop(self):
        t0 = None
        bad = 0
        while self.can_mode == "listening":
            try:
                m = self.can_bus.recv(0.2)
                bad = 0
            except Exception as e:
                self.session.errors += 1
                self.can_error = f"{type(e).__name__}: {e}"
                bad += 1
                if bad > 50:
                    self.can_error += " - stopped after repeated errors"
                    threading.Thread(target=self.listen_stop, daemon=True).start()
                    return
                time.sleep(0.05)
                continue
            if m is None:
                continue
            if getattr(m, "is_error_frame", False):
                self.session.errors += 1
                continue
            ts = getattr(m, "timestamp", None) or time.time()
            if t0 is None:
                t0 = ts
                self.wall_zero = time.time()
                self.session.start_epoch = self.wall_zero
                self.recorder.start(self.wall_zero)
            t = ts - t0
            data = bytes(m.data)
            fid, ext = m.arbitration_id, bool(m.is_extended_id)
            self.session.add(t, fid, ext, data)
            self.sniffer.update(t, fid, ext, data)
            self.recorder.frame(t, fid, ext, data)

    def listen_stop(self):
        with self.can_lock:
            if self.can_mode != "listening":
                return self.can_state()
            self.can_mode = "stopped"
            if self.can_thread and self.can_thread is not threading.current_thread():
                self.can_thread.join(timeout=2)
            try:
                self.can_bus.shutdown()
            except Exception:
                pass
            self.can_bus = None
            if self.recorder:
                self.recorder.close()
            return self.can_state()

    def _now(self):
        if self.can_mode in ("listening", "active"):
            return time.time() - self.wall_zero
        if self.player:
            return self.player.cursor
        return self.session.duration if self.session else 0.0

    def mark(self, text):
        if self.active and self.active.get("kline"):
            t = time.time() - self.active["zero"]
            self.active["marks"] = self.active.get("marks", 0) + 1
            text = (text or "").strip() or f"mark {self.active['marks']}"
            self.active["rec"].mark(t, text)
            return {"t": round(t, 3), "text": text}
        if self.can_mode not in ("listening", "active"):
            raise ObdError("Marks are added while recording.")
        t = self._now()
        text = (text or "").strip() or f"mark {len(self.session.marks) + 1}"
        self.session.add_mark(t, text)
        (self.recorder if self.can_mode == "listening" else self.active["rec"]).mark(t, text)
        return {"t": round(t, 3), "text": text}

    # ---------- CAN: replay ----------
    def recordings(self):
        if not os.path.isdir(REC_DIR):
            return []
        out = []
        for n in os.listdir(REC_DIR):
            p = os.path.join(REC_DIR, n)
            if os.path.isfile(p) and n.lower().endswith(REC_TYPES) and "__sensor__" not in n:
                out.append({"name": n, "kb": round(os.path.getsize(p) / 1024),
                            "mtime": os.path.getmtime(p)})
        out.sort(key=lambda r: -r["mtime"])
        return out

    def load(self, name):
        name = os.path.basename(name or "")
        path = os.path.join(REC_DIR, name)
        if not os.path.isfile(path):
            raise ObdError(f"Recording not found: {name}")
        with self.can_lock:
            self.listen_stop()
            can_module = None
            try:
                import can as can_module
            except ImportError:
                pass
            self.session = can_tools.load_recording(path, can_module)
            can_tools.load_saved_sensors(self.session, REC_DIR)
            self.player = can_tools.Player(self.session)
            self.sniffer = None
            self.can_mode = "replay"
            self.can_error = ""
            return self.can_state()

    def replay(self, action, value=None):
        if not self.player:
            raise ObdError("Load a recording first.")
        p = self.player
        p.tick()
        if action == "play":
            if p.cursor >= self.session.duration:
                p.seek(0)
            p.playing = True
        elif action == "pause":
            p.playing = False
        elif action == "seek":
            p.seek(float(value))
        elif action == "speed":
            p.speed = float(value)
        return self.can_state()

    # ---------- CAN: views ----------
    def can_state(self):
        s = self.session
        if self.player:
            self.player.tick()
        return {
            "mode": self.can_mode, "demo": self.demo,
            "bitrate": self.bitrate, "note": getattr(self, "can_note", ""),
            "source": s.source if s else "", "frames": len(s.frames) if s else 0,
            "ids": len(s.by_id) if s else 0, "errors": s.errors if s else 0,
            "duration": round(s.duration, 3) if s else 0, "now": round(self._now(), 3),
            "marks": [{"t": round(t, 3), "text": x} for t, x in (s.marks if s else [])],
            "cursor": round(self.player.cursor, 3) if self.player else None,
            "playing": self.player.playing if self.player else False,
            "speed": self.player.speed if self.player else 1,
            "error": self.can_error, "recordings": self.recordings(),
            "sensors": sorted(s.sensors) if s else [],
            "dbc": self.dbc.name if self.dbc else "",
            "obd_recording": self.active["rec"].name if self.active else "",
        }

    def can_sniffer(self):
        if self.player:
            self.player.tick()
            return {"now": self.player.cursor,
                    "rows": self.player.sniffer.snapshot(self.player.cursor, self.dbc)}
        if self.sniffer:
            now = self._now()
            if self.can_mode == "stopped":
                now = self.session.duration
            return {"now": now, "rows": self.sniffer.snapshot(now, self.dbc)}
        return {"now": 0, "rows": []}

    def can_decode(self):
        s = self.session
        if not s:
            return {"messages": [], "modules": [], "dids": []}
        res, key, when = self._decoded
        fresh = key == (id(s), s.version) or \
            (key and key[0] == id(s) and self.can_mode in ("listening", "active")
             and time.time() - when < 1.0)
        if res is None or not fresh:
            res = can_tools.decode_diagnostics(s)
            self._decoded = (res, (id(s), s.version), time.time())
        return res

    def can_graph(self, signals):
        s = self.session
        if not s:
            raise ObdError("Nothing to graph - start recording or load a recording.")
        decoded = self.can_decode() if any(x.get("kind") == "did" for x in signals) else None
        out = []
        for spec in signals[:8]:
            try:
                pts = can_tools.series(s, spec, decoded, self.dbc)
                out.append({"label": spec.get("label") or "", "points": pts, "error": ""})
            except Exception as e:
                out.append({"label": spec.get("label") or "", "points": [],
                            "error": f"{type(e).__name__}: {e}"})
        return {"series": out, "duration": s.duration,
                "marks": [{"t": t, "text": x} for t, x in s.marks],
                "cursor": self.player.cursor if self.player else None}


class _TextRec:
    """Minimal recorder for the K-line text log (same close/mark/name as the CAN recorder)."""

    def __init__(self, f, name):
        self.f, self.name = f, name

    def mark(self, t, text):
        self.f.write(f"{t:.3f} MARK {text}\n")
        self.f.flush()

    def close(self):
        try:
            self.f.close()
        except Exception:
            pass


# ---------------- web server ----------------
SCANNER = None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass                                    # keep the terminal quiet

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _page(self, name):
        path = os.path.join(HERE, "web", name)
        if not os.path.isfile(path):            # say so, instead of a blank page
            body = (f"<h3>Vader-scan: page file not found</h3><p>web/{name} is missing on this "
                    f"computer. Copy it into the Vader-Scan/web folder.</p>").encode()
            self.send_response(404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _run(self, fn):
        try:
            self._json(fn())
        except (ObdError, ValueError) as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:                  # show hardware/driver errors on the page
            self._json({"error": f"{type(e).__name__}: {e}"}, 500)

    def do_GET(self):
        url = urlparse(self.path)
        s = SCANNER
        if url.path in ("/", "/index.html"):
            return self._page("index.html")
        if url.path in ("/can", "/can.html"):
            return self._page("can.html")
        if url.path in ("/vehicles", "/vehicles.html"):
            return self._page("vehicles.html")
        if url.path in ("/gauges", "/gauges.html"):
            return self._page("gauges.html")
        if url.path in ("/phone", "/phone.html"):
            return self._page("phone.html")
        q = parse_qs(url.query)
        if url.path == "/report":
            try:
                body = s.garage.report_html(q.get("vin", [""])[0], q.get("id", [""])[0]).encode()
            except Exception as e:
                return self._json({"error": str(e)}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if url.path == "/api/live":
            return self._json({"on": s.live_on, "logging": s.log_name if s.log_file else "",
                               "sweep_ms": s.sweep_ms, "rows": list(s.latest.values()),
                               "now": time.time()})
        routes = {
            "/api/vehicles": lambda: {"vehicles": s.garage.list_vehicles(), "open": s.garage.summary()},
            "/api/vehicle": lambda: s.garage.vehicle_detail(q.get("vin", [""])[0]),
            "/api/visit": lambda: s.garage.get_visit(q.get("vin", [""])[0], q.get("id", [""])[0]),
            "/api/visit/current": lambda: {"visit": s.garage.summary()},
            "/api/uds/job": s.job_status,
            "/api/uds/watch": s.watch_status,
            "/api/gauges": lambda: s.gauges_get(q.get("vin", [""])[0] or None),
            "/api/gauges/values": s.gauges_values,
            "/api/phone/state": s.phone_state,
            "/api/can/dbc": s.dbc_files,
            "/api/can/state": s.can_state,
            "/api/can/sniffer": s.can_sniffer,
            "/api/can/decode": lambda: decode_for_page(s.can_decode()),
        }
        fn = routes.get(url.path)
        if fn:
            return self._run(fn)
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        s = SCANNER
        url = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        if length > 200 * 1024 * 1024:
            return self._json({"error": "file too large (200 MB max)"}, 400)
        raw = self.rfile.read(length) if length else b""
        if url.path == "/api/can/sensor":             # body is the CSV file itself
            q = parse_qs(url.query)
            return self._run(lambda: s.sensor_import(raw.decode("utf-8", "replace"),
                                                     q.get("name", ["phone"])[0],
                                                     q.get("offset", ["0"])[0]))
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        actions = {
            "/api/connect": s.connect,
            "/api/codes": s.codes,
            "/api/freeze": s.freeze,
            "/api/clear": s.clear,
            "/api/live/start": lambda: s.live_start() or {"ok": True},
            "/api/live/stop": lambda: s.live_stop() or {"ok": True},
            "/api/log/start": lambda: {"file": s.log_start()},
            "/api/log/stop": lambda: s.log_stop() or {"ok": True},
            "/api/can/listen/start": lambda: s.listen_start(body.get("bitrate", "500000")),
            "/api/can/listen/stop": s.listen_stop,
            "/api/can/mark": lambda: s.mark(body.get("text", "")),
            "/api/can/load": lambda: s.load(body.get("name", "")),
            "/api/can/replay": lambda: s.replay(body.get("action"), body.get("value")),
            "/api/can/graph": lambda: s.can_graph(body.get("signals", [])),
            "/api/can/dbc/load": lambda: s.dbc_load(body.get("name", "")),
            "/api/can/dbc/save": lambda: s.dbc_save(body),
            "/api/gauges/set": lambda: s.gauges_set(body),
            "/api/mode06": s.mode06,
            "/api/visit/notes": lambda: s.garage.set_notes(body.get("notes", "")),
            "/api/visit/end": s.garage.end_visit,
            "/api/vehicle/update": lambda: s.garage.update_vehicle(body.get("vin", ""), body.get("name"),
                                                                   body.get("notes")),
            "/api/uds/ident": lambda: s.uds("ident", body),
            "/api/uds/read": lambda: s.uds("read", body),
            "/api/uds/dtc": lambda: s.uds("dtc", body),
            "/api/uds/raw": lambda: s.uds("raw", body),
            "/api/uds/scan": lambda: s.job_start("scan", body),
            "/api/uds/modules": lambda: s.job_start("modules", body),
            "/api/uds/job/cancel": s.job_cancel,
            "/api/uds/watch/start": lambda: s.watch_start(body),
            "/api/uds/watch/stop": s.watch_stop,
        }
        fn = actions.get(url.path)
        if not fn:
            return self._json({"error": "not found"}, 404)
        self._run(fn)


def decode_for_page(res):
    """Drop the raw-bytes fields the browser doesn't need (they aren't JSON)."""
    hide = ("resp_data", "resp_num", "did_num")
    msgs = res["messages"]
    return {"messages": [{k: v for k, v in m.items() if k not in hide} for m in msgs[-3000:]],
            "total": len(msgs), "modules": res["modules"], "dids": res["dids"]}


def main():
    global SCANNER
    ap = argparse.ArgumentParser(description="Vader-scan OBD-II tool")
    ap.add_argument("--demo", action="store_true", help="pretend CAN vehicle, no hardware needed")
    ap.add_argument("--demo-kline", action="store_true", help="pretend K-line car (KWP2000, fast init)")
    ap.add_argument("--demo-kline-9141", action="store_true", help="pretend K-line car (ISO 9141-2, 5-baud)")
    ap.add_argument("--demo-elm", action="store_true", help="pretend STN/ELM board on a K-line car")
    ap.add_argument("--interface", default="pcan", choices=["pcan", "socketcan", "kline", "elm"],
                    help="pcan (default), socketcan (Pi/Linux: PCAN as can0), kline (KKL cable or "
                         "K-line chip), elm (STN1110/ELM327 board)")
    ap.add_argument("--channel", default=None, help="CAN channel: PCAN_USBBUS1 (pcan) or can0 (socketcan)")
    ap.add_argument("--port", default=None, help="serial port for kline/elm: COM5, /dev/ttyUSB0, /dev/serial0")
    ap.add_argument("--init", default="auto", choices=["auto", "fast", "slow"],
                    help="K-line wake-up: fast (KWP2000), slow (5-baud), auto tries fast then slow")
    ap.add_argument("--lline", default="none",
                    help="L-line driver for 5-baud init: none, rts, dtr, or gpio:<BCM pin> on the Pi")
    ap.add_argument("--protocol", default="auto",
                    choices=["auto", "iso9141", "kwp-slow", "kwp-fast", "j1850pwm", "j1850vpw"],
                    help="STN/ELM board protocol (auto = let the board find it)")
    ap.add_argument("--baud", default=9600, type=int, help="STN/ELM board serial speed")
    ap.add_argument("--host", default="127.0.0.1",
                    help="127.0.0.1 = this computer only; 0.0.0.0 = reachable from your phone (Pi)")
    ap.add_argument("--web-port", default=PORT, type=int,
                    help="page port (default 8090); run a second copy on 8091 for K-line next to CAN")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    iface = args.interface
    demo = args.demo or args.demo_kline or args.demo_kline_9141 or args.demo_elm
    if args.demo_kline or args.demo_kline_9141:
        iface = "kline"
    if args.demo_elm:
        iface = "elm"
    if iface in ("kline", "elm") and not args.port and not demo:
        ap.error("--port is needed for kline / elm, e.g. --port COM5 or --port /dev/ttyUSB0")
    channel = args.channel or ("can0" if iface == "socketcan" else "PCAN_USBBUS1")
    opts = {"interface": iface, "port": args.port, "init": "slow" if args.demo_kline_9141 else args.init,
            "lline": args.lline, "protocol": args.protocol, "baud": args.baud,
            "demo_9141": args.demo_kline_9141}
    SCANNER = Scanner(demo, channel, opts)
    server = ThreadingHTTPServer((args.host, args.web_port), Handler)
    url = f"http://127.0.0.1:{args.web_port}"
    port_txt = args.port or "simulated"
    where = {"pcan": channel, "socketcan": channel, "kline": f"K-line {port_txt}",
             "elm": f"STN/ELM {port_txt}"}[iface]
    print(f"Vader-scan running at {url}  ({'DEMO ' if demo else ''}{where})")
    if args.host != "127.0.0.1":
        print(f"Reachable from other devices on port {args.web_port} (use this computer's IP address).")
    print("Ctrl+C to stop.")
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        SCANNER.live_stop()
        SCANNER.listen_stop()
        SCANNER._stop_active()
        SCANNER.garage.end_visit()
        if SCANNER.link:
            try:
                SCANNER.link.bus.shutdown()
            except Exception:
                pass


if __name__ == "__main__":
    main()
