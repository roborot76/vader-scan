"""
Vader-scan - sim_kline.py
Pretend K-line vehicles, so the K-line code can be tried without a car:

  SimKLineSerial   behaves like a KKL cable plugged into a 2003-ish car:
                   echoes what we send, wakes up on 5-baud init (ISO 9141-2 or KWP)
                   or fast init (KWP), answers OBD and a few KWP module requests.
  SimElmSerial     behaves like an STN1110 / ELM327 board on such a car.

Start with:  python vader_scan.py --demo-kline        (KWP2000, fast init)
             python vader_scan.py --demo-kline-9141   (ISO 9141-2, 5-baud init)
             python vader_scan.py --demo-elm          (STN/ELM board)
All values are made up.
"""

import math
import threading
import time


# ---------------------------------------------------------------- the pretend car
class Car:
    """Two ECUs: engine 0x10 and transmission 0x18."""
    VIN = b"JT2DEMO0KLINE0042"

    def __init__(self):
        self.t0 = time.time()
        self.codes = ["P0171", "P0300", "P0420", "P0442"]    # 4 codes -> 2 messages
        self.pending = ["P0301"]

    def _code_bytes(self, c):
        letter = "PCBU".index(c[0])
        return [(letter << 6) | (int(c[1]) << 4) | int(c[2], 16), int(c[3:5], 16)]

    def obd(self, req):
        """Functional OBD request -> [(ecu, data), ...]"""
        mode = req[0]
        t = time.time() - self.t0
        out = []
        if mode == 0x01:
            pid = req[1]
            eng = {0x00: [0xBE, 0x1F, 0xA8, 0x13], 0x01: [0x80 | len(self.codes), 0x07, 0x65, 0x00],
                   0x04: [int((25 + 10 * math.sin(t)) * 2.55)], 0x05: [min(90, 30 + int(t)) + 40],
                   0x0C: list(int((800 + 60 * math.sin(t)) * 4).to_bytes(2, "big")), 0x0D: [0],
                   0x0F: [25 + 40], 0x11: [40], 0x1F: list(int(t).to_bytes(2, "big")),
                   0x20: [0x00, 0x00, 0x00, 0x00]}
            if pid in eng:
                out.append((0x10, bytes([0x41, pid] + eng[pid])))
            trans = {0x00: [0x98, 0x18, 0x00, 0x00], 0x0D: [0]}
            if pid in trans:
                out.append((0x18, bytes([0x41, pid] + trans[pid])))
        elif mode in (0x03, 0x07):
            codes = self.codes if mode == 0x03 else self.pending
            flat = [b for c in codes for b in self._code_bytes(c)]
            flat += [0] * ((-len(flat)) % 6 or (6 if not flat else 0))
            for i in range(0, len(flat), 6):
                out.append((0x10, bytes([mode + 0x40] + flat[i:i + 6])))
            out.append((0x18, bytes([mode + 0x40, 0, 0, 0, 0, 0, 0])))
        elif mode == 0x04:
            self.codes, self.pending = [], []
            out += [(0x10, b"\x44"), (0x18, b"\x44")]
        elif mode == 0x02 and req[1] == 0x02:
            out.append((0x10, bytes([0x42, 0x02, 0x00] + self._code_bytes("P0171"))))
        elif mode == 0x02 and req[1] == 0x00:
            out.append((0x10, bytes([0x42, 0x00, 0x00, 0x7E, 0x00, 0x00, 0x00])))
        elif mode == 0x02:
            frozen = {0x04: [99], 0x05: [88 + 40], 0x0C: [0x0C, 0x80], 0x0D: [50]}
            if req[1] in frozen:
                out.append((0x10, bytes([0x42, req[1], 0x00] + frozen[req[1]])))
        elif mode == 0x09 and req[1] == 0x02:
            raw = b"\x00\x00\x00" + self.VIN
            for n in range(5):
                out.append((0x10, bytes([0x49, 0x02, n + 1]) + raw[n * 4:n * 4 + 4]))
        elif mode == 0x09 and req[1] == 0x04:
            raw = b"DEMOCAL-0001\x00\x00\x00\x00"
            for n in range(4):
                out.append((0x10, bytes([0x49, 0x04, n + 1]) + raw[n * 4:n * 4 + 4]))
        return out

    def kwp(self, target, req):
        """KWP2000 request to one module -> data or None"""
        if target not in (0x10, 0x18):
            return None
        sid = req[0]
        if sid == 0x3E:
            return bytes([0x7E])
        if sid == 0x1A and len(req) > 1:
            if req[1] == 0x90:
                return bytes([0x5A, 0x90]) + self.VIN
            if req[1] == 0x80:
                return bytes([0x5A, 0x80]) + (b"ENGINE DEMO 1.2" if target == 0x10 else b"TRANS DEMO 0.9")
            return bytes([0x7F, 0x1A, 0x12])
        if sid == 0x21 and len(req) > 1:
            if req[1] == 0x01:
                t = time.time() - self.t0
                return bytes([0x61, 0x01, int(80 + 20 * math.sin(t)) & 0xFF, 0x12])
            return bytes([0x7F, 0x21, 0x31])
        if sid == 0x18:
            if target == 0x10:
                recs = [b for c in self.codes[:2] for b in self._code_bytes(c) + [0xE0]]
                return bytes([0x58, len(self.codes[:2])] + recs)
            return bytes([0x58, 0x00])
        return bytes([0x7F, sid, 0x11])


def _cs(b):
    return sum(b) & 0xFF


# ---------------------------------------------------------------- raw K-line cable
class SimKLineSerial:
    def __init__(self, mode="kwp"):
        self.mode = mode                      # "kwp" (fast + 5-baud) or "iso9141" (5-baud only)
        self.car = Car()
        self.rx = []                          # (time available, byte)
        self.lock = threading.Lock()
        self._brk = False
        self.edges = []                       # (time, low?)
        self.awake = False
        self.kwp = False
        self.wait_kb2_inv = None
        self.inbuf = []
        self.last_in = 0
        self.timeout = 0.02
        self.rts = self.dtr = False

    # pyserial-like
    @property
    def break_condition(self):
        return self._brk

    @break_condition.setter
    def break_condition(self, low):
        now = time.perf_counter()
        if low != self._brk:
            self.edges.append((now, low))
        self._brk = low
        if not low:
            self._check_init(now)

    def reset_input_buffer(self):
        with self.lock:
            now = time.perf_counter()
            self.rx = [x for x in self.rx if x[0] > now]

    def close(self):
        pass

    def _queue(self, data, delay=0.025, gap=0.0011):
        t = time.perf_counter() + delay
        with self.lock:
            for b in data:
                self.rx.append((t, b))
                t += gap

    def read(self, n=1):
        end = time.perf_counter() + (self.timeout or 0)
        while True:
            now = time.perf_counter()
            with self.lock:
                ready = [x for x in self.rx if x[0] <= now]
                if ready:
                    ready.sort()
                    take = ready[:n]
                    for x in take:
                        self.rx.remove(x)
                    return bytes(b for _, b in take)
            if now >= end:
                return b""
            time.sleep(0.0005)

    def write(self, data):
        now = time.perf_counter()
        with self.lock:
            for b in data:
                self.rx.append((now, b))          # echo
        for b in data:
            self._byte_in(b, now)
        return len(data)

    # car side
    def _check_init(self, now):
        lows = [e for e in self.edges if e[1]]
        if not lows:
            return
        start = lows[0][0]
        span = now - start
        if 0.02 <= span <= 0.035 and self.mode == "kwp":
            self.edges = []
            self.inbuf = []
            self.fast_pending = True            # StartCommunication follows
            return
        if span >= 1.7:                         # 5-baud byte complete
            def level(t):
                lv = False
                for et, low in self.edges:
                    if et <= t:
                        lv = low
                return lv
            bits = [0 if level(start + 0.1 + 0.2 * i) else 1 for i in range(10)]
            self.edges = []
            if bits[0] == 0 and bits[9] == 1:
                addr = sum(bits[1 + i] << i for i in range(8))
                if addr == 0x33:
                    kb = [0x08, 0x08] if self.mode == "iso9141" else [0x8F, 0xE9]
                    self.kwp = self.mode != "iso9141"
                    self._queue([0x55], delay=0.30)        # W1 after the stop bit ends
                    self._queue(kb, delay=0.32, gap=0.008)
                    self.wait_kb2_inv = kb[1] ^ 0xFF

    def _byte_in(self, b, now):
        if self.wait_kb2_inv is not None:
            if b == self.wait_kb2_inv:
                self._queue([0x33 ^ 0xFF], delay=0.03)
                self.awake = True
            self.wait_kb2_inv = None
            return
        if self.inbuf and now - self.last_in > 0.03:
            self.inbuf = []
        self.inbuf.append(b)
        self.last_in = now
        m = self.inbuf
        if (self.kwp or getattr(self, "fast_pending", False)) and m[0] & 0xC0 in (0x80, 0xC0) and (m[0] & 0x3F):
            need = 3 + (m[0] & 0x3F) + 1
            if len(m) == need:
                self.inbuf = []
                if _cs(m[:-1]) == m[-1]:
                    self._message(m)
        elif not self.kwp and len(m) >= 4 and m[0] == 0x68 and _cs(m[:-1]) == m[-1]:
            # ISO 9141: no length byte; requests here are 2-3 data bytes
            data = m[3:-1]
            if (data[0] in (0x01, 0x02) and len(data) == (3 if data[0] == 0x02 else 2)) or \
               (data[0] in (0x03, 0x04, 0x07) and len(data) == 1) or (data[0] == 0x09 and len(data) == 2):
                self.inbuf = []
                self._message(m)

    def _send_answers(self, answers):
        delay = 0.03
        for src, data in answers:
            if self.kwp:
                msg = [0x80 | len(data), 0xF1, src] + list(data)
            else:
                msg = [0x48, 0x6B, src] + list(data)
            msg.append(_cs(msg))
            self._queue(msg, delay=delay)
            delay += 0.03 + 0.0011 * len(msg)

    def _message(self, m):
        if getattr(self, "fast_pending", False):
            self.fast_pending = False
            if m[3:-1] == [0x81]:
                target = m[1]
                if target == 0x33 or self.car.kwp(target, b"\x3E"):
                    src = 0x10 if target == 0x33 else target
                    self.kwp = True
                    self.awake = True
                    self._send_answers([(src, bytes([0xC1, 0xEF, 0x8F]))])
            return
        if not self.awake:
            return
        target, data = m[1], bytes(m[3:-1])
        if target in (0x33, 0x6A):
            self._send_answers(self.car.obd(data))
        else:
            ans = self.car.kwp(target, data)
            if ans:
                self._send_answers([(target, ans)])


# ---------------------------------------------------------------- STN / ELM board
class SimElmSerial:
    def __init__(self):
        self.car = Car()
        self.out = b""
        self.inb = b""
        self.header = "C133F1"
        self.timeout = 0.05

    def reset_input_buffer(self):
        self.out = b""

    def close(self):
        pass

    def read(self, n=256):
        if not self.out:
            time.sleep(0.01)
            return b""
        chunk, self.out = self.out[:n], self.out[n:]
        return chunk

    def write(self, data):
        self.inb += data
        while b"\r" in self.inb:
            line, self.inb = self.inb.split(b"\r", 1)
            self._line(line.decode().strip().upper())
        return len(data)

    def _reply(self, lines):
        self.out += ("\r".join(lines) + "\r\r>").encode()

    def _line(self, cmd):
        if cmd == "ATZ":
            return self._reply(["", "ELM327 v1.4b"])
        if cmd in ("ATI",):
            return self._reply(["ELM327 v1.4b"])
        if cmd == "ATDPN":
            return self._reply(["A5"])
        if cmd.startswith("ATSH"):
            self.header = cmd[4:]
            return self._reply(["OK"])
        if cmd.startswith("AT"):
            return self._reply(["OK"])
        try:
            req = bytes.fromhex(cmd)
        except ValueError:
            return self._reply(["?"])
        target = int(self.header[2:4], 16)
        if target == 0x33:
            ans = self.car.obd(req)
        else:
            a = self.car.kwp(target, req)
            ans = [(target, a)] if a else []
        if not ans:
            return self._reply(["NO DATA"])
        lines = []
        for src, data in ans:
            msg = [0x80 | len(data), 0xF1, src] + list(data)
            msg.append(_cs(msg))
            lines.append(" ".join(f"{b:02X}" for b in msg))
        self._reply(lines)
