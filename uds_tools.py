"""
Vader-scan - uds_tools.py
Module reader: talks to one module at a time (UDS, ISO 14229) - READ-ONLY.

Allowed requests (nothing here can change a module):
  22 xx xx      read data by identifier (DID)
  19 01/02/03/04/06/0A   read trouble-code information
  3E 00         tester present
  10 01         default session (what a module is already in after key-on)
  01 02 03 06 07 09 0A   OBD-II read services
Anything else (write, routines, resets, security access, clear codes) is refused.
Clearing engine codes stays on the OBD page with its own confirm.
"""

import threading
import time

from obd import ObdError

STANDARD_DIDS = {
    0xF180: "Boot software ID", 0xF181: "Application software ID", 0xF182: "Application data ID",
    0xF183: "Boot software fingerprint", 0xF184: "Application software fingerprint",
    0xF186: "Active diagnostic session", 0xF187: "Spare part number",
    0xF188: "ECU software number", 0xF189: "ECU software version",
    0xF18A: "System supplier ID", 0xF18B: "ECU manufacturing date", 0xF18C: "ECU serial number",
    0xF190: "VIN", 0xF191: "ECU hardware number", 0xF192: "Supplier hardware number",
    0xF193: "Supplier hardware version", 0xF194: "Supplier software number",
    0xF195: "Supplier software version", 0xF197: "System name", 0xF198: "Tester serial number",
    0xF199: "Programming date", 0xF19E: "ODX file ID",
}
NRC = {
    0x10: "general reject", 0x11: "service not supported", 0x12: "sub-function not supported",
    0x13: "wrong message length", 0x14: "response too long", 0x21: "busy, repeat request",
    0x22: "conditions not correct", 0x24: "request sequence error", 0x31: "request out of range",
    0x33: "security access denied", 0x35: "invalid key", 0x7E: "not supported in this session",
    0x7F: "service not supported in this session",
}
STATUS_BITS = ["test failed", "failed this cycle", "pending", "confirmed",
               "not completed since clear", "failed since clear", "not completed this cycle",
               "warning lamp requested"]
ACTIVE_BITS = 0x01 | 0x02 | 0x04 | 0x08 | 0x80     # failing now, pending, confirmed, lamp
HISTORY_BIT = 0x20                                  # failed at some point since the last clear


def code_kind(status):
    """'active', 'history' or None. A module lists every code it can set; codes whose
    status only says 'test not completed' (bits 4 and 6) are not faults."""
    st = int(status, 16) if isinstance(status, str) else status
    if st & ACTIVE_BITS:
        return "active"
    if st & HISTORY_BIT:
        return "history"
    return None


def parse_id(text):
    t = str(text).strip().upper().replace("0X", "")
    if not t:
        raise ObdError("Enter a request ID and an answer ID.")
    v = int(t, 16)
    return v, (len(t) > 3 or v > 0x7FF)


def parse_hex(text):
    t = str(text).replace(",", " ").replace("0x", " ").split()
    out = []
    for word in t:
        if len(word) % 2:
            word = "0" + word
        out += [int(word[i:i + 2], 16) for i in range(0, len(word), 2)]
    return bytes(out)


KWP_READ = {0x1A, 0x21, 0x17, 0x18, 0x3E}      # KWP2000 read services (K-line modules)


def allowed(payload, kind="can"):
    if not payload:
        return False
    sid = payload[0]
    if kind != "can":
        if sid in KWP_READ:
            return True
        if sid == 0x10:
            return len(payload) == 2 and payload[1] == 0x81          # KWP default session
        if sid == 0x22:
            return len(payload) >= 3
        return sid in (0x01, 0x02, 0x03, 0x06, 0x07, 0x09)
    if sid == 0x22:
        return len(payload) >= 3
    if sid == 0x19:
        return len(payload) >= 2 and payload[1] in (0x01, 0x02, 0x03, 0x04, 0x06, 0x0A)
    if sid == 0x3E:
        return True
    if sid == 0x10:
        return len(payload) == 2 and payload[1] == 0x01
    return sid in (0x01, 0x02, 0x03, 0x06, 0x07, 0x09, 0x0A)


def _hex(b):
    return " ".join(f"{x:02X}" for x in b)


def _ascii(b):
    return "".join(chr(x) if 32 <= x < 127 else "." for x in b)


def _dtc(b1, b2, b3):
    return f"{'PCBU'[b1 >> 6]}{(b1 >> 4) & 3}{b1 & 0xF:X}{b2:02X}-{b3:02X}"


class Reader:
    def __init__(self, link, lock):
        self.link, self.lock = link, lock

    @property
    def kind(self):
        return getattr(self.link, "kind", "can")

    def ask(self, req, resp, payload, timeout=1.0):
        if not allowed(payload, self.kind):
            raise ObdError("Refused: Vader-scan's module reader only sends read requests "
                           + ("(KWP2000: 1A, 21, 22, 17, 18, 3E, 10 81, OBD read modes)."
                              if self.kind != "can" else "(22, 19, 3E, 10 01, OBD read modes)."))
        if self.kind != "can":                 # K-line: one module address, no answer ID
            rid = int(str(req).strip().upper().replace("0X", "") or "0", 16)
            if not 0 < rid <= 0xFF:
                raise ObdError("K-line module address is one byte, e.g. 10 (engine).")
            with self.lock:
                return self.link.request_physical(rid, 0, payload, False, timeout)
        rid, rext = parse_id(req)
        aid, aext = parse_id(resp)
        if rext != aext:
            raise ObdError("Request and answer IDs must both be 11-bit or both 29-bit.")
        with self.lock:
            return self.link.request_physical(rid, aid, payload, rext, timeout)

    def _did_row(self, req, resp, did, timeout=1.0):
        local = self.kind != "can" and did <= 0xFF          # KWP2000: 21 = read by local ID
        if local:
            a = self.ask(req, resp, bytes([0x21, did]), timeout)
        else:
            a = self.ask(req, resp, bytes([0x22, did >> 8, did & 0xFF]), timeout)
        row = {"did": f"{did:02X}" if local else f"{did:04X}",
               "name": "local ID" if local else STANDARD_DIDS.get(did, ""), "ok": False,
               "hex": "", "ascii": "", "note": ""}
        if a is None:
            row["note"] = "no answer"
        elif a[0] == 0x7F:
            row["note"] = "refused: " + NRC.get(a[2] if len(a) > 2 else 0, "?")
        elif local and a[0] == 0x61 and len(a) >= 2:
            data = a[2:]
            row.update(ok=True, hex=_hex(data), ascii=_ascii(data), bytes=len(data))
        elif a[0] == 0x62 and len(a) >= 3:
            data = a[3:]
            row.update(ok=True, hex=_hex(data), ascii=_ascii(data), bytes=len(data))
        else:
            row["note"] = "unexpected answer " + _hex(a)
        return row

    KWP_IDENT = [0x80, 0x86, 0x87, 0x88, 0x89, 0x8A, 0x8C, 0x90, 0x91, 0x92, 0x93, 0x94, 0x95, 0x97]

    def _identify_kwp(self, req):
        rows, answered = [], False
        for opt in self.KWP_IDENT:
            a = self.ask(req, "", bytes([0x1A, opt]), 0.5)
            if a is None:
                if not answered and opt == self.KWP_IDENT[1]:
                    return [{"did": "-", "name": "", "ok": False, "hex": "", "ascii": "",
                             "note": "no answer from this module - check the address"}]
                continue
            answered = True
            if a[0] == 0x5A and len(a) >= 2:
                data = a[2:]
                name = {0x90: "VIN", 0x80: "ECU identification"}.get(opt, f"identification option {opt:02X}")
                rows.append({"did": f"1A {opt:02X}", "name": name, "ok": True, "hex": _hex(data),
                             "ascii": _ascii(data), "note": "", "bytes": len(data)})
        return rows

    def identify(self, req, resp):
        """Reads the standard identification DIDs; lists only the ones the module has."""
        if self.kind != "can":
            return self._identify_kwp(req)
        rows, answered = [], False
        for i, did in enumerate(STANDARD_DIDS):
            row = self._did_row(req, resp, did, timeout=0.4)
            if row["note"] != "no answer":
                answered = True
            if row["ok"] or (row["note"] not in ("no answer",) and "out of range" not in row["note"]):
                rows.append(row)
            if i == 2 and not answered:
                return [{"did": "-", "name": "", "ok": False, "hex": "", "ascii": "",
                         "note": "no answer from this module - check the IDs"}]
        return rows

    def read_dids(self, req, resp, text):
        dids = [int(x, 16) for x in str(text).replace(",", " ").split() if x.strip()]
        if not dids:
            raise ObdError("Enter one or more DIDs, e.g. F190, F187")
        return [self._did_row(req, resp, d) for d in dids[:64]]

    def _read_dtcs_kwp(self, req):
        """KWP2000 18 02 FF 00: all stored codes; 3 bytes each (code, code, status)."""
        a = self.ask(req, "", bytes([0x18, 0x02, 0xFF, 0x00]))
        if a is None:
            return {"codes": [], "note": "no answer"}
        if a[0] == 0x7F:
            return {"codes": [], "note": "refused: " + NRC.get(a[2] if len(a) > 2 else 0, "?")}
        if a[0] != 0x58:
            return {"codes": [], "note": "unexpected answer " + _hex(a)}
        recs, codes = a[2:], []
        for i in range(0, len(recs) - 2, 3):
            b1, b2, st = recs[i:i + 3]
            if not (b1 or b2):
                continue
            code = f"{'PCBU'[b1 >> 6]}{(b1 >> 4) & 3}{b1 & 0xF:X}{b2:02X}"
            codes.append({"code": code, "status": f"{st:02X}", "kind": "active" if st & 0x60 == 0x60 else "stored",
                          "meaning": ("present now" if st & 0x60 == 0x60 else "stored") +
                                     (", warning lamp" if st & 0x80 else "")})
        return {"codes": codes, "quiet": 0, "note": f"{len(codes)} stored code(s) (KWP2000)"}

    def read_dtcs(self, req, resp, sub="02", mask="FF"):
        if self.kind != "can":
            return self._read_dtcs_kwp(req)
        sub_b, mask_b = int(sub, 16), int(mask, 16)
        a = self.ask(req, resp, bytes([0x19, sub_b, mask_b]) if sub_b in (0x02,) else bytes([0x19, sub_b]))
        if a is None:
            return {"codes": [], "note": "no answer"}
        if a[0] == 0x7F:
            return {"codes": [], "note": "refused: " + NRC.get(a[2] if len(a) > 2 else 0, "?")}
        if a[0] != 0x59:
            return {"codes": [], "note": "unexpected answer " + _hex(a)}
        recs, codes, quiet = a[3:], [], 0
        for i in range(0, len(recs) - 3, 4):
            st = recs[i + 3]
            kind = code_kind(st)
            if kind is None:
                quiet += 1                     # listed, but no failure bit set
                continue
            codes.append({"code": _dtc(*recs[i:i + 3]), "status": f"{st:02X}", "kind": kind,
                          "meaning": ", ".join(n for b, n in enumerate(STATUS_BITS) if st & (1 << b))})
        codes.sort(key=lambda c: (c["kind"] != "active", c["code"]))
        act = sum(c["kind"] == "active" for c in codes)
        return {"codes": codes, "quiet": quiet,
                "note": f"{act} active, {len(codes) - act} history (failed since last clear); "
                        f"{quiet} more listed with no failure bit (test not completed - not faults)"}

    def raw(self, req, resp, text):
        p = parse_hex(text)
        a = self.ask(req, resp, p)
        if a is None:
            return {"request": _hex(p), "answer": "", "note": "no answer"}
        note = ("refused: " + NRC.get(a[2] if len(a) > 2 else 0, "?")) if a[0] == 0x7F else "ok"
        return {"request": _hex(p), "answer": _hex(a), "ascii": _ascii(a[1:]), "note": note}


class Job(threading.Thread):
    """Background job: 'scan' a DID range on one module, or find 'modules'
    by asking every ID in a range for its VIN DID (22 F190 - read only)."""

    def __init__(self, kind, reader, body):
        super().__init__(daemon=True)
        self.kind, self.r, self.body = kind, reader, body
        self.state, self.done, self.total, self.rows, self.error = "running", 0, 0, [], ""
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def status(self):
        return {"kind": self.kind, "state": self.state, "done": self.done, "total": self.total,
                "rows": self.rows[-2000:], "error": self.error}

    def run(self):
        try:
            if self.kind == "scan":
                a, b = int(self.body.get("from", "F180"), 16), int(self.body.get("to", "F19F"), 16)
                if b < a or b - a > 4095:
                    raise ObdError("DID range must be 1 to 4096 DIDs.")
                self.total = b - a + 1
                for did in range(a, b + 1):
                    if self._cancelled:
                        break
                    row = self.r._did_row(self.body["req"], self.body["resp"], did, timeout=0.3)
                    if row["ok"] or (row["note"] and "out of range" not in row["note"]
                                     and row["note"] != "no answer"):
                        self.rows.append(row)
                    self.done += 1
            elif self.kind == "modules" and self.r.kind != "can":
                a, b = int(self.body.get("from", "01"), 16), int(self.body.get("to", "7F"), 16)
                if not (0 < a <= b <= 0xFF):
                    raise ObdError("K-line module addresses are 01 to FF.")
                self.total = b - a + 1
                for x in range(a, b + 1):
                    if self._cancelled:
                        break
                    with self.r.lock:
                        ok = self.r.link.t.probe(x)
                    if ok:
                        self.rows.append({"req": f"{x:02X}", "resp": "-", "note": "answers (KWP2000)", "vin": ""})
                    self.done += 1
            elif self.kind == "modules":
                ext = bool(self.body.get("ext"))
                a, b = int(self.body.get("from", "00" if ext else "700"), 16), \
                    int(self.body.get("to", "FF" if ext else "7F7"), 16)
                if b < a or b - a > 1023:
                    raise ObdError("ID range must be 1 to 1024 IDs.")
                self.total = b - a + 1
                for x in range(a, b + 1):
                    if self._cancelled:
                        break
                    if ext:
                        req, resp = f"18DA{x:02X}F1", f"18DAF1{x:02X}"
                    else:
                        req, resp = f"{x:03X}", f"{x + 8:03X}"
                    a2 = self.r.ask(req, resp, bytes([0x22, 0xF1, 0x90]), timeout=0.15)
                    if a2 is not None:
                        note = ("answers (refused F190: " + NRC.get(a2[2] if len(a2) > 2 else 0, "?") + ")") \
                            if a2[0] == 0x7F else "answers"
                        self.rows.append({"req": req, "resp": resp, "note": note,
                                          "vin": _ascii(a2[3:]) if a2[0] == 0x62 else ""})
                    self.done += 1
            self.state = "cancelled" if self._cancelled else "finished"
        except Exception as e:
            self.state, self.error = "error", f"{type(e).__name__}: {e}"


class Watch(threading.Thread):
    """Keeps reading a few DIDs. Every answer is also in the CAN page's recording,
    so the values can be graphed there (signal source: DID answer)."""

    def __init__(self, reader, req, resp, dids, interval_ms=200):
        super().__init__(daemon=True)
        self.r, self.req, self.resp = reader, req, resp
        self.dids = [int(x, 16) for x in str(dids).replace(",", " ").split() if x.strip()][:8]
        if not self.dids:
            raise ObdError("Enter the DIDs to watch, e.g. 2011, 2012")
        if reader.kind == "can":
            parse_id(req), parse_id(resp)
        self.interval = max(50, int(interval_ms or 200)) / 1000
        self.on, self.latest, self.error = True, {}, ""

    def stop(self):
        self.on = False

    def status(self):
        return {"on": self.on, "req": self.req, "resp": self.resp, "error": self.error,
                "rows": [self.latest[d] for d in self.dids if d in self.latest]}

    def run(self):
        while self.on:
            t0 = time.time()
            for did in self.dids:
                if not self.on:
                    break
                try:
                    row = self.r._did_row(self.req, self.resp, did, timeout=0.5)
                    old = self.latest.get(did)
                    row["changed"] = bool(old and old.get("hex") != row["hex"])
                    row["t"] = time.time()
                    self.latest[did] = row
                except Exception as e:
                    self.error = f"{type(e).__name__}: {e}"
            time.sleep(max(0.0, self.interval - (time.time() - t0)))
