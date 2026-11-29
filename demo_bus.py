"""
Vader-scan - demo_bus.py
A pretend engine ECU, so the program can be tried with no vehicle and no PCAN.
Start with:  python vader_scan.py --demo
It answers like a real 11-bit CAN ECU at 0x7E8, including multi-frame
answers (VIN, code lists), so the real ISO-TP code is exercised.
All values are made up.
"""

import math
import queue
import time


class Msg:
    def __init__(self, arbitration_id, data, is_extended_id=False):
        self.arbitration_id = arbitration_id
        self.data = bytes(data)
        self.is_extended_id = is_extended_id


class DemoCan:
    """Stands in for the python-can module (only Message is used)."""
    Message = Msg


class DemoBus:
    REQ, RESP = 0x7DF, 0x7E8
    MODULES = (0x7E0, 0x7E1)     # pretend engine module and pretend brake module

    def __init__(self):
        self.rx = queue.Queue()
        self.pending_cf = []       # consecutive frames waiting for flow control
        self.t0 = time.time()
        self.stored = ["P2BAD", "P0401"]
        self.pending = ["P0299"]
        self.permanent = ["P2BAD"]

    # ---- python-can style API ----
    def recv(self, timeout=None):
        """Diagnostic answers, plus the made-up periodic traffic of dbc/demo.dbc
        (engine speed, brake, gear), so bus gauges work in demo too."""
        deadline = None if timeout is None else time.time() + timeout
        while True:
            self._broadcast()
            try:
                return self.rx.get_nowait()
            except queue.Empty:
                pass
            if deadline is not None and time.time() >= deadline:
                return None
            time.sleep(0.003)

    def _broadcast(self):
        if not hasattr(self, "traffic"):
            import can_tools
            self.traffic = can_tools.DemoTrafficBus()
            self.periodic = {k: v for k, v in self.traffic.sched.items() if k != 0x3E0}
        now = time.time()
        for fid, period in self.periodic.items():
            if now >= self.traffic.next[fid]:
                self.traffic.next[fid] = now + period
                self.rx.put(Msg(fid, self.traffic._payload(fid, now)))

    def send(self, msg):
        if msg.is_extended_id:
            return                                     # demo ECU is 11-bit only
        d = msg.data
        if msg.arbitration_id in self.MODULES and d[0] == 0x30:     # flow control
            for f in self.pending_cf:
                self.rx.put(f)
            self.pending_cf = []
            return
        if d[0] >> 4 != 0:
            return
        payload = bytes(d[1:1 + (d[0] & 0x0F)])
        if msg.arbitration_id == self.REQ:
            answer = self._answer(payload)
            if answer:
                self._isotp_send(answer)
        elif msg.arbitration_id in self.MODULES:                     # one module, UDS
            answer = self._uds(msg.arbitration_id, payload)
            if answer:
                self._isotp_send(answer, msg.arbitration_id + 8)

    def shutdown(self):
        pass

    # ---- ISO-TP framing of the answer ----
    def _put(self, data, resp=None):
        self.rx.put(Msg(resp or self.RESP, bytes(data) + bytes(8 - len(data))))

    def _isotp_send(self, payload, resp=None):
        resp = resp or self.RESP
        if len(payload) <= 7:
            self._put([len(payload)] + list(payload), resp)
            return
        self._put([0x10 | (len(payload) >> 8), len(payload) & 0xFF] + list(payload[:6]), resp)
        rest, seq = payload[6:], 1
        while rest:
            data = [0x20 | seq] + list(rest[:7])
            self.pending_cf.append(Msg(resp, bytes(data) + bytes(8 - len(data))))
            rest, seq = rest[7:], (seq + 1) & 0x0F

    # ---- the pretend engine ----
    def _live(self, pid):
        t = time.time() - self.t0
        rpm = 750 + 350 * (1 + math.sin(t / 3))
        values = {
            0x01: [(0x80 if self.stored else 0) | len(self.stored), 0x07, 0x65, 0x00],
            0x04: [int(25 + 20 * math.sin(t / 3)) * 255 // 100],
            0x05: [min(88, int(20 + t)) + 40],
            0x0B: [int(100 + 40 * (1 + math.sin(t / 3)))],
            0x0C: list(int(rpm * 4).to_bytes(2, "big")),
            0x0D: [0],
            0x0F: [30 + 40],
            0x10: list(int((8 + 6 * math.sin(t / 3)) * 100).to_bytes(2, "big")),
            0x1F: list(int(t).to_bytes(2, "big")),
            0x2C: [64],
            0x33: [101],
            0x42: list(int(14100 + 100 * math.sin(t)).to_bytes(2, "big")),
            0x46: [26 + 40],
            0x5C: [min(95, int(20 + t * 0.8)) + 40],
            0x5E: list(int((2.5 + math.sin(t / 3)) * 20).to_bytes(2, "big")),
            0x6D: [0x03, 0x0C, 0x80, 0x0C, 0x7E, 0, 0, 0, 0, 0, 0],      # rail pressure (from the van)
            0x78: [0x0F, 0x07, 0x6B, 0x05, 0xF9, 0x05, 0x79, 0x03, 0xB4],  # exhaust temps (from the van)
            0x9B: [0x0E, 0x7C, 0x39, 0xCA],                               # AdBlue (from the van)
            0x72: [0x05, 0x23, 0x00, 0x3C, 0x00],                         # not decoded -> raw
        }
        return values.get(pid)

    def _pressure(self):
        phase = (time.time() - self.t0) % 8.0
        return int(min(1.0, (phase - 2.0) / 0.5) * 1800) if 2.0 < phase < 5.0 else 0

    def _uds(self, module, p):
        sid = p[0]
        engine = module == 0x7E0
        if sid == 0x3E:
            return [0x7E, 0x00]
        if sid == 0x10 and len(p) > 1 and p[1] == 0x01:
            return [0x50, 0x01, 0x00, 0x32, 0x01, 0xF4]
        if sid == 0x22 and len(p) >= 3:
            did = (p[1] << 8) | p[2]
            text = {0xF190: b"W1Y4DEMO0VADER001",
                    0xF187: b"DEMO-ENG-0001" if engine else b"DEMO-BRK-0001",
                    0xF189: b"21.47.00" if engine else b"19.12.03",
                    0xF18C: b"SN0000ENG" if engine else b"SN0000BRK",
                    0xF197: b"DEMO ENGINE" if engine else b"DEMO BRAKE"}.get(did)
            if text:
                return [0x62, p[1], p[2]] + list(text)
            if not engine and did == 0x2011:
                return [0x62, p[1], p[2]] + list(self._pressure().to_bytes(2, "big"))
            if not engine and did == 0x2012:
                return [0x62, p[1], p[2], 1 if self._pressure() else 0]
            if engine and did == 0x1001:
                return [0x62, p[1], p[2]] + list(int(750 * 4).to_bytes(2, "big"))
            return [0x7F, 0x22, 0x31]
        if sid == 0x19 and len(p) >= 2:
            if engine:
                recs = [0x2B, 0xAD, 0x00, 0x2F, 0x04, 0x01, 0x00, 0x28]
            else:
                recs = [0x40, 0x01, 0x00, 0x08]                  # C0001-00, confirmed
            return [0x59, p[1], 0xFF] + recs
        return [0x7F, sid, 0x11]

    MODE06 = {
        0x31: [(0x80, 0x01, 120, 0, 400)],
        0x85: [(0x91, 0x17, 1800, 0, 5000)],
        0xA1: [(0x0B, 0x24, 4, 0, 40), (0x0C, 0x24, 4, 0, 40)],
        0xA2: [(0x0B, 0x24, 0, 0, 40)], 0xA3: [(0x0B, 0x24, 1, 0, 40)],
        0xA4: [(0x0B, 0x24, 52, 0, 40)], 0xA5: [(0x0B, 0x24, 0, 0, 40)],
        0xB0: [(0x80, 0x17, 1200, 0, 3000)],
    }

    def _bitmap(self, pids, base):
        bits = 0
        for p in pids:
            if base < p <= base + 32:
                bits |= 1 << (32 - (p - base))
        if any(p > base + 32 for p in pids):
            bits |= 1
        return list(bits.to_bytes(4, "big"))

    def _codes(self, mode, codes):
        out = [mode + 0x40, len(codes)]
        for c in codes:
            letter = "PCBU".index(c[0])
            out += [(letter << 6) | (int(c[1]) << 4) | int(c[2], 16), int(c[3:5], 16)]
        return out

    def _answer(self, req):
        mode = req[0]
        live_pids = [0x01, 0x04, 0x05, 0x0B, 0x0C, 0x0D, 0x0F, 0x10, 0x1F,
                     0x2C, 0x33, 0x42, 0x46, 0x5C, 0x5E, 0x6D, 0x72, 0x78, 0x9B]
        freeze_pids = [0x02, 0x04, 0x05, 0x0C, 0x0D, 0x42]
        if mode == 0x01:
            pid = req[1]
            if pid in (0x00, 0x20, 0x40, 0x60, 0x80, 0xA0):
                return [0x41, pid] + self._bitmap(live_pids, pid)
            v = self._live(pid)
            return [0x41, pid] + v if v else [0x7F, 0x01, 0x12]
        if mode == 0x02:
            pid = req[1]
            if pid in (0x00, 0x20, 0x40):
                return [0x42, pid, 0x00] + self._bitmap(freeze_pids, pid)
            if pid == 0x02:
                return [0x42, 0x02, 0x00, 0x2B, 0xAD]           # caused by P2BAD
            frozen = {0x04: [140], 0x05: [82 + 40], 0x0C: [0x1A, 0x40],
                      0x0D: [64], 0x42: [0x36, 0xB0]}
            v = frozen.get(pid)
            return [0x42, pid, 0x00] + v if v else None
        if mode == 0x03:
            return self._codes(0x03, self.stored)
        if mode == 0x07:
            return self._codes(0x07, self.pending)
        if mode == 0x0A:
            return self._codes(0x0A, self.permanent)
        if mode == 0x04:
            self.stored, self.pending = [], []     # permanent codes stay (like the real thing)
            return [0x44]
        if mode == 0x06:
            mid = req[1]
            if mid in (0x00, 0x20, 0x40, 0x60, 0x80, 0xA0, 0xC0, 0xE0):
                return [0x46, mid] + self._bitmap(list(self.MODE06), mid)
            tests = self.MODE06.get(mid)
            if not tests:
                return None
            out = [0x46]
            for tid, uas, v, lo, hi in tests:
                out += [mid, tid, uas] + list(v.to_bytes(2, "big")) + list(lo.to_bytes(2, "big")) \
                    + list(hi.to_bytes(2, "big"))
            return out
        if mode == 0x09:
            if req[1] == 0x02:
                return [0x49, 0x02, 0x01] + list(b"W1Y4DEMO0VADER001")
            if req[1] == 0x04:
                return [0x49, 0x04, 0x01] + list(b"DEMO_CAL_0001\x00\x00\x00")
            if req[1] == 0x0A:
                return [0x49, 0x0A, 0x01] + list(b"ECM-EngineControl\x00\x00\x00")
        return [0x7F, mode, 0x11]
