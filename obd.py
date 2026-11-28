"""
Vader-scan - obd.py
OBD-II over CAN (ISO 15765-4), talking through a PEAK PCAN-USB.

How the conversation works on the wire
--------------------------------------
* We send a request to the "functional" (broadcast) address. Every
  emissions ECU listens to it:
      11-bit CAN: 0x7DF          29-bit CAN: 0x18DB33F1
* Each ECU answers from its own address:
      11-bit: 0x7E8..0x7EF       29-bit: 0x18DAF1xx (xx = ECU address)
* A CAN frame only holds 8 bytes. Answers longer than 7 bytes (VIN,
  code lists) are split with ISO-TP:
      Single Frame (SF)  0x0L ...       L = length (fits in one frame)
      First Frame  (FF)  0x1L LL ...    12-bit total length
      Flow Control (FC)  0x30 00 00     we send this = "go ahead, send the rest"
      Consecutive  (CF)  0x2N ...       N = sequence number 1..15, 0, 1...
"""

import time


class ObdError(Exception):
    pass


class ObdLink:
    def __init__(self, bus, can_module):
        # bus        = an opened python-can Bus (or the demo bus)
        # can_module = the python-can module, used to build Message objects
        self.bus = bus
        self.can = can_module
        self.extended = False      # False = 11-bit IDs, True = 29-bit IDs
        self.ecus = []             # ECU response IDs found at connect
        self.on_frame = None       # optional: called with (id, ext, data) for every frame
                                   # sent or received, so the CAN page can record it

    # ---------- addressing ----------
    def _functional_id(self):
        return 0x18DB33F1 if self.extended else 0x7DF

    def _is_response(self, msg):
        if self.extended:
            return msg.is_extended_id and (msg.arbitration_id & 0x1FFFFF00) == 0x18DAF100
        return (not msg.is_extended_id) and 0x7E8 <= msg.arbitration_id <= 0x7EF

    def _physical_id(self, resp_id):
        # Where to send the Flow Control for a given ECU
        if self.extended:
            return 0x18DA00F1 | ((resp_id & 0xFF) << 8)
        return resp_id - 8          # 0x7E8 -> 0x7E0

    def _send(self, arb_id, data, extended=None):
        ext = self.extended if extended is None else extended
        data = bytes(data) + bytes(8 - len(data))      # pad to 8 bytes
        msg = self.can.Message(arbitration_id=arb_id, data=data, is_extended_id=ext)
        self.bus.send(msg)
        self._seen(arb_id, ext, data)

    def _seen(self, arb_id, ext, data):
        if self.on_frame:
            try:
                self.on_frame(arb_id, bool(ext), bytes(data))
            except Exception:
                pass

    def _recv(self, timeout):
        msg = self.bus.recv(timeout)
        if msg is not None and not getattr(msg, "is_error_frame", False):
            self._seen(msg.arbitration_id, msg.is_extended_id, msg.data)
        return msg

    # ---------- one request, all answers ----------
    def request(self, payload, expect=None, first_wait=1.0, idle_wait=0.15):
        """Send an OBD request, return {ecu_id: response_bytes}.

        expect: set of ECU ids we know will answer -> return as soon as
                all of them did (keeps live data fast).
        """
        # throw away anything old sitting in the receive buffer
        while self._recv(0) is not None:
            pass

        self._send(self._functional_id(), [len(payload)] + list(payload))

        done = {}           # ecu_id -> complete answer
        partial = {}        # ecu_id -> [expected_len, bytearray, next_seq]
        start = last = time.time()
        busy_until = 0.0    # set when an ECU says "response pending"

        while True:
            # How long to keep listening:
            #   nothing yet          -> up to first_wait after the request
            #   multi-frame running  -> 1 s after the last frame
            #   answers in           -> idle_wait after the last frame
            if partial:
                limit = last + 1.0
            elif done:
                limit = last + idle_wait
            else:
                limit = start + first_wait
            limit = max(limit, busy_until)
            remaining = limit - time.time()
            if remaining <= 0:
                break
            msg = self._recv(remaining)
            if msg is None:
                continue
            if not self._is_response(msg):
                continue
            last = time.time()
            ecu = msg.arbitration_id
            d = bytes(msg.data)
            kind = d[0] >> 4

            if kind == 0:                                   # Single Frame
                length = d[0] & 0x0F
                answer = d[1:1 + length]
                if len(answer) >= 3 and answer[0] == 0x7F and answer[2] == 0x78:
                    busy_until = time.time() + 5.0          # "busy, wait" - keep listening
                    continue
                done[ecu] = answer
            elif kind == 1:                                 # First Frame
                length = ((d[0] & 0x0F) << 8) | d[1]
                partial[ecu] = [length, bytearray(d[2:8]), 1]
                self._send(self._physical_id(ecu), [0x30, 0x00, 0x00])
            elif kind == 2 and ecu in partial:              # Consecutive Frame
                length, buf, seq = partial[ecu]
                if (d[0] & 0x0F) != seq:
                    del partial[ecu]                        # lost a frame, drop it
                    continue
                buf += d[1:8]
                partial[ecu][2] = (seq + 1) & 0x0F
                if len(buf) >= length:
                    done[ecu] = bytes(buf[:length])
                    del partial[ecu]

            if expect and expect.issubset(done) and not partial:
                break
        return done

    # ---------- connect ----------
    def connect(self):
        """Find out if the vehicle answers on 11-bit or 29-bit CAN."""
        for extended in (False, True):
            self.extended = extended
            answers = self.request([0x01, 0x00])
            good = {e: a for e, a in answers.items() if a[:2] == bytes([0x41, 0x00])}
            if good:
                self.ecus = sorted(good)
                return {"protocol": "ISO 15765-4 CAN, " +
                                    ("29-bit" if extended else "11-bit") + ", 500 kbit/s",
                        "ecus": [self.ecu_name(e) for e in self.ecus]}
        raise ObdError("No ECU answered on 11-bit or 29-bit CAN. "
                       "Check ignition ON, cable pinout (6/14/ground), PCAN channel.")

    def ecu_name(self, ecu_id):
        return f"{ecu_id:08X}" if self.extended else f"{ecu_id:03X}"

    # ---------- mode 01 / 02: supported PIDs ----------
    def supported_pids(self, mode=0x01, frame=None):
        """Read the 'which PIDs do you support' bitmaps (PID 00, 20, 40 ...).
        Returns {ecu_id: sorted list of PIDs}."""
        result = {e: [] for e in self.ecus}
        base = 0x00
        ask = set(self.ecus)
        while ask and base <= 0xE0:
            req = [mode, base] + ([frame] if frame is not None else [])
            answers = self.request(req, expect=ask)
            next_ask = set()
            for ecu in ask:
                a = answers.get(ecu)
                skip = 3 if frame is not None else 2      # mode 02 answers carry the frame number
                if not a or a[0] != mode + 0x40 or len(a) < skip + 4:
                    continue
                bits = int.from_bytes(a[skip:skip + 4], "big")
                for i in range(32):
                    if bits & (1 << (31 - i)):
                        result[ecu].append(base + i + 1)
                if bits & 1:                               # last bit = "next bitmap exists"
                    next_ask.add(ecu)
            ask = next_ask
            base += 0x20
        return result

    # ---------- DTCs ----------
    @staticmethod
    def decode_dtc(b1, b2):
        letter = "PCBU"[b1 >> 6]
        return f"{letter}{(b1 >> 4) & 0x3}{b1 & 0xF:X}{b2 >> 4:X}{b2 & 0xF:X}"

    def read_dtcs(self, mode):
        """mode 0x03 = stored, 0x07 = pending, 0x0A = permanent.
        Returns {ecu_name: [codes]}"""
        answers = self.request([mode], expect=set(self.ecus))
        out = {}
        for ecu, a in answers.items():
            if not a or a[0] != mode + 0x40:
                continue
            codes = []
            data = a[2:]                    # a[1] = number of codes (on CAN)
            for i in range(0, len(data) - 1, 2):
                if data[i] == 0 and data[i + 1] == 0:
                    continue
                codes.append(self.decode_dtc(data[i], data[i + 1]))
            out[self.ecu_name(ecu)] = codes
        return out

    def clear_dtcs(self):
        """Mode 04: clears codes, freeze frame and readiness monitors."""
        answers = self.request([0x04], expect=set(self.ecus), first_wait=3.0)
        return {self.ecu_name(e): (a[:1] == b"\x44") for e, a in answers.items()}

    # ---------- single PID ----------
    def read_pid(self, pid, mode=0x01, frame=0, only=None, expect=None):
        req = [mode, pid] + ([frame] if mode == 0x02 else [])
        expect = {only} if only else (set(expect) if expect else set(self.ecus))
        answers = self.request(req, expect=expect)
        skip = 3 if mode == 0x02 else 2
        out = {}
        for ecu, a in answers.items():
            if a and a[0] == mode + 0x40 and a[1] == pid:
                out[ecu] = a[skip:]
        return out

    # ---------- one module, physical addressing (UDS) ----------
    def request_physical(self, req_id, resp_id, payload, extended=False, timeout=1.0):
        """Ask one module directly. Returns its answer bytes, or None.
        A 'response pending' (7F xx 78) keeps us waiting up to 5 s more."""
        payload = bytes(payload)
        if len(payload) > 7:
            raise ObdError("Request longer than 7 bytes is not supported here.")
        while self._recv(0) is not None:
            pass
        self._send(req_id, [len(payload)] + list(payload), extended)
        deadline = time.time() + timeout
        length, buf, seq = None, bytearray(), 1
        while time.time() < deadline:
            msg = self._recv(max(0.0, deadline - time.time()))
            if msg is None:
                break
            if msg.arbitration_id != resp_id or bool(msg.is_extended_id) != bool(extended):
                continue
            d = bytes(msg.data)
            kind = d[0] >> 4
            if kind == 0:
                answer = d[1:1 + (d[0] & 0x0F)]
                if len(answer) >= 3 and answer[0] == 0x7F and answer[2] == 0x78:
                    deadline = time.time() + 5.0
                    continue
                return answer
            if kind == 1:
                length = ((d[0] & 0x0F) << 8) | d[1]
                buf = bytearray(d[2:8])
                seq = 1
                self._send(req_id, [0x30, 0x00, 0x00], extended)
                deadline = time.time() + 1.0
            elif kind == 2 and length is not None:
                if (d[0] & 0x0F) != seq:
                    return None
                buf += d[1:8]
                seq = (seq + 1) & 0x0F
                deadline = time.time() + 1.0
                if len(buf) >= length:
                    return bytes(buf[:length])
        return None

    # ---------- mode 06: on-board test results ----------
    def mode06(self):
        """Returns {ecu_name: [test rows]} for every monitor the ECU supports."""
        import mode06
        mids = self.supported_pids(0x06)
        out = {}
        for ecu, mlist in mids.items():
            rows = []
            for mid in mlist:
                if mid in (0x00, 0x20, 0x40, 0x60, 0x80, 0xA0, 0xC0, 0xE0):
                    continue
                a = self.request([0x06, mid], expect={ecu}).get(ecu)
                if a and a[0] == 0x46:
                    rows += mode06.decode_records(mid, a[1:])
            out[self.ecu_name(ecu)] = rows
        return out

    # ---------- mode 09: vehicle info ----------
    def vehicle_info(self):
        info = {}
        vin = self.request([0x09, 0x02], expect=set(self.ecus))
        for ecu, a in vin.items():
            if a[:2] == b"\x49\x02":
                text = bytes(a[3:]).decode("ascii", "replace")
                info["vin"] = "".join(c for c in text if c.isalnum())
                break
        cal = self.request([0x09, 0x04], expect=set(self.ecus))
        info["calibration_ids"] = {}
        for ecu, a in cal.items():
            if a[:2] == b"\x49\x04":
                raw = a[3:]
                ids = [raw[i:i + 16].decode("ascii", "replace").strip("\x00 ")
                       for i in range(0, len(raw), 16)]
                info["calibration_ids"][self.ecu_name(ecu)] = [i for i in ids if i]
        names = self.request([0x09, 0x0A], expect=set(self.ecus))
        info["ecu_names"] = {}
        for ecu, a in names.items():
            if a[:2] == b"\x49\x0A":
                info["ecu_names"][self.ecu_name(ecu)] = \
                    a[3:].decode("ascii", "replace").strip("\x00 ")
        return info
