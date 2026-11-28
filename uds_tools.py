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


def allowed(payload):
    if not payload:
        return False
    sid = payload[0]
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

    def ask(self, req, resp, payload, timeout=1.0):
        if not allowed(payload):
            raise ObdError("Refused: Vader-scan's module reader only sends read requests "
                           "(22, 19, 3E, 10 01, OBD read modes).")
        rid, rext = parse_id(req)
        aid, aext = parse_id(resp)
        if rext != aext:
            raise ObdError("Request and answer IDs must both be 11-bit or both 29-bit.")
        with self.lock:
            return self.link.request_physical(rid, aid, payload, rext, timeout)

    def _did_row(self, req, resp, did, timeout=1.0):
        a = self.ask(req, resp, bytes([0x22, did >> 8, did & 0xFF]), timeout)
        row = {"did": f"{did:04X}", "name": STANDARD_DIDS.get(did, ""), "ok": False,
               "hex": "", "ascii": "", "note": ""}
        if a is None:
            row["note"] = "no answer"
        elif a[0] == 0x7F:
            row["note"] = "refused: " + NRC.get(a[2] if len(a) > 2 else 0, "?")
        elif a[0] == 0x62 and len(a) >= 3:
            data = a[3:]
            row.update(ok=True, hex=_hex(data), ascii=_ascii(data), bytes=len(data))
        else:
            row["note"] = "unexpected answer " + _hex(a)
        return row

    def identify(self, req, resp):
        """Reads the standard identification DIDs; lists only the ones the module has."""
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

    def read_dtcs(self, req, resp, sub="02", mask="FF"):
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
