"""
Vader-scan - kline.py
K-line, L-line and J1850 vehicles (mostly 1996-2007), through two kinds of hardware:

  RawKLine    a plain K-line converter: "KKL" USB cable, or a K-line chip on the
              Pi's serial port. Vader-scan does all the timing itself.
  ElmAdapter  an STN1110 / ELM327-type board (e.g. SparkFun OBD-II UART). The board
              does the low-level timing; Vader-scan sends it commands. Also covers
              J1850 PWM (old Ford) and VPW (old GM), which a K-line cable can't.

How K-line works (ISO 9141-2 and ISO 14230 / KWP2000)
  * One wire (OBD pin 7), idle at battery voltage, 10400 baud, half duplex: every byte
    we send also comes back to us (the "echo"), and we throw it away.
  * Wake-up ("init") before talking:
      5-baud init: send the address 0x33 at 5 baud (200 ms per bit) on K (and on L,
                   OBD pin 15, where wired). The ECU answers 0x55 (sync) and two
                   key bytes; we send back key byte 2 inverted; the ECU answers the
                   address inverted (0xCC).  Key bytes 08 08 / 94 94 = ISO 9141-2,
                   8F xx = KWP2000.
      fast init:   K low 25 ms, high 25 ms, then a StartCommunication message
                   (KWP2000 only).
  * Messages:  header (3 bytes) + data + checksum (sum of all bytes, low 8 bits)
      ISO 9141-2 request    68 6A F1 <data> cs     answer  48 6B <ECU> <data> cs
      KWP2000 functional    C<len> 33 F1 <data> cs answer  8<len> F1 <ECU> <data> cs
      KWP2000 to one module 8<len> <module> F1 <data> cs
  * Timing: tester waits >= 55 ms after the last answer before a new request (P3),
    and the link sleeps if quiet for 5 s, so we wake it again when needed.
"""

import time

from obd import ObdError, ObdLink

TESTER = 0xF1
OBD_FUNCTIONAL = 0x33


def _cs(data):
    return sum(data) & 0xFF


def _hexs(b):
    return " ".join(f"{x:02X}" for x in b)


# ======================================================================
#  Raw K-line (KKL cable / K-line chip on a serial port)
# ======================================================================
class RawKLine:
    kind = "kline"

    def __init__(self, port, init="auto", lline="none", serial_factory=None):
        self.port_name = port
        self.init_mode = init            # auto / fast / slow
        self.lline = lline               # none / rts / dtr / gpio:<pin>
        self.ser = serial_factory() if serial_factory else self._open(port)
        self.protocol = None             # "ISO 9141-2" / "ISO 14230-4 KWP2000 (fast init)" ...
        self.kwp = False
        self.session_target = None       # functional (0x33) or one module address
        self.last_activity = 0.0
        self.on_message = None           # (direction, bytes) -> recording
        self._gpio = None
        self._lline_setup()

    @staticmethod
    def _open(port):
        try:
            import serial                # pyserial
        except ImportError:
            raise ObdError("K-line needs pyserial:  python -m pip install pyserial")
        return serial.Serial(port, 10400, timeout=0.02)

    # ---------- line control ----------
    def _lline_setup(self):
        if self.lline.startswith("gpio:"):
            try:
                from gpiozero import DigitalOutputDevice
                # L-line driver input: on = pull the L-line low
                self._gpio = DigitalOutputDevice(int(self.lline.split(":")[1]), active_high=True)
            except Exception as e:
                raise ObdError(f"L-line GPIO setup failed ({e}). On the Pi: sudo apt install python3-gpiozero")

    def _set_lines(self, low):
        """low=True pulls K (and L if wired) to 0 V; False releases them (idle high)."""
        self.ser.break_condition = bool(low)
        if self.lline in ("rts", "dtr"):
            setattr(self.ser, self.lline, bool(low))
        elif self._gpio is not None:
            self._gpio.value = 1 if low else 0

    @staticmethod
    def _wait_until(t):
        while True:
            left = t - time.perf_counter()
            if left <= 0:
                return
            time.sleep(left - 0.002 if left > 0.003 else 0)

    def _flush(self):
        try:
            self.ser.reset_input_buffer()
        except Exception:
            pass

    def _read_byte(self, timeout):
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            b = self.ser.read(1)
            if b:
                return b[0], time.perf_counter()
        return None, None

    # ---------- wake-up ----------
    def _slow_init(self, address=OBD_FUNCTIONAL):
        """5-baud init. Returns key bytes or raises."""
        time.sleep(0.35)                                   # W5: bus idle >= 300 ms
        bits = [0] + [(address >> i) & 1 for i in range(8)] + [1]   # start, 8 data LSB first, stop
        t = time.perf_counter()
        for bit in bits:
            self._set_lines(low=(bit == 0))
            t += 0.200
            self._wait_until(t)
        self._set_lines(low=False)
        self._flush()                                      # line noise from the toggling
        sync, _ = self._read_byte(0.35)                    # W1 <= 300 ms
        if sync != 0x55:
            raise ObdError("No answer to 5-baud init (no 0x55 sync)." if sync is None
                           else f"5-baud init: expected 0x55 sync, got {sync:02X}.")
        kb1, _ = self._read_byte(0.05)
        kb2, _ = self._read_byte(0.05)
        if kb1 is None or kb2 is None:
            raise ObdError("5-baud init: key bytes missing.")
        time.sleep(0.030)                                  # W4 25..50 ms
        self._write([kb2 ^ 0xFF], gap=0)
        inv, _ = self._read_byte(0.06)
        if inv != (address ^ 0xFF):
            raise ObdError(f"5-baud init: ECU did not confirm (got {inv}).")
        return kb1, kb2

    def _fast_init(self, target=OBD_FUNCTIONAL, functional=True):
        """KWP2000 fast init + StartCommunication. Returns key bytes or raises."""
        self.kwp = True                                    # KWP framing from here on
        time.sleep(0.35)                                   # W5
        t = time.perf_counter()
        self._set_lines(low=True)
        self._wait_until(t + 0.025)
        self._set_lines(low=False)
        self._wait_until(t + 0.050)
        self._flush()
        hdr = 0xC1 if functional else 0x81
        msgs = self._transact([hdr, target, TESTER, 0x81], first_wait=0.3)
        for m in msgs:
            if len(m) >= 6 and m[3] == 0xC1:
                return m[4], m[5]
        raise ObdError("No answer to fast init (KWP2000 StartCommunication).")

    def connect(self):
        """Wake the vehicle for OBD (functional address 0x33)."""
        tries = {"fast": ["fast"], "slow": ["slow"], "auto": ["fast", "slow"]}[self.init_mode]
        last = None
        for how in tries:
            try:
                if how == "fast":
                    self._fast_init()
                    self.kwp, self.protocol = True, "ISO 14230-4 KWP2000 (fast init), K-line 10400 baud"
                else:
                    kb1, kb2 = self._slow_init()
                    self.kwp = kb1 == 0x8F or kb2 in (0xE9, 0x6B, 0x6D, 0xEF)
                    self.protocol = ("ISO 14230-4 KWP2000 (5-baud init)" if self.kwp else
                                     "ISO 9141-2") + f", K-line 10400 baud, key bytes {kb1:02X} {kb2:02X}"
                self.session_target = OBD_FUNCTIONAL
                self.last_activity = time.perf_counter()
                return self.protocol
            except ObdError as e:
                last = e
        raise ObdError(f"K-line: no ECU woke up ({last}). Check ignition ON, K-line on OBD pin 7, "
                       "+12 V on pin 16 for the converter, ground on pins 4/5.")

    def _ensure(self, target):
        stale = time.perf_counter() - self.last_activity > 4.0   # link sleeps after 5 s quiet
        if self.session_target == target and not stale:
            return
        if target == OBD_FUNCTIONAL:
            self.connect()
        else:
            if not self.kwp and self.protocol and "9141" in self.protocol:
                raise ObdError("This vehicle uses ISO 9141-2: OBD requests only, no module addressing.")
            self._fast_init(target, functional=False)
            self.kwp = True
            self.session_target = target
            self.last_activity = time.perf_counter()

    # ---------- messages ----------
    def _write(self, data, gap=0.005):
        """Send bytes with the inter-byte gap ISO 9141 asks for (P4 >= 5 ms) and eat the echo."""
        for b in data:
            self.ser.write(bytes([b]))
            echo, _ = self._read_byte(0.02)
            if echo is not None and echo != b:
                raise ObdError(f"K-line echo mismatch (sent {b:02X}, read {echo:02X}): bus collision or wiring.")
            if gap:
                time.sleep(gap)

    def _frame(self, target, payload, functional):
        if self.kwp:
            if len(payload) > 63:
                raise ObdError("Request too long for K-line.")
            hdr = [(0xC0 if functional else 0x80) | len(payload), target, TESTER]
        else:
            hdr = [0x68, 0x6A, TESTER]
        msg = hdr + list(payload)
        return msg + [_cs(msg)]

    def _transact(self, msg, first_wait=0.3):
        """Send one framed message (checksum added if missing), return the raw answers."""
        if len(msg) < 4 or _cs(msg[:-1]) != msg[-1]:
            msg = list(msg) + [_cs(msg)]
        elapsed = time.perf_counter() - self.last_activity
        if elapsed < 0.06:
            time.sleep(0.06 - elapsed)                     # P3 >= 55 ms
        self._flush()
        self._write(msg)
        if self.on_message:
            self.on_message("tx", bytes(msg))
        return self._collect(first_wait)

    def _collect(self, first_wait):
        """Read answers: bytes closer than 20 ms belong to one message (P1),
        a longer gap starts the next one; stop 60 ms after the last byte (P2 max 50)."""
        msgs, cur, last_t = [], [], None
        deadline = time.perf_counter() + first_wait
        while True:
            now = time.perf_counter()
            if last_t is None and now > deadline:
                break
            if last_t is not None and now - last_t > 0.06:
                break
            b, t = self._read_byte(0.005)
            if b is None:
                if cur and last_t and now - last_t > 0.02:
                    msgs.append(cur)
                    cur = []
                continue
            if cur and last_t and t - last_t > 0.02:
                msgs.append(cur)
                cur = []
            cur.append(b)
            last_t = t
            # KWP format byte carries the length: close the message when it's complete
            if self.kwp and cur and (cur[0] & 0x3F):
                need = 3 + (cur[0] & 0x3F) + 1
                if len(cur) >= need:
                    msgs.append(cur)
                    cur = []
        if cur:
            msgs.append(cur)
        self.last_activity = time.perf_counter()
        good = []
        for m in msgs:
            if len(m) >= 4 and _cs(m[:-1]) == m[-1]:
                good.append(m)
                if self.on_message:
                    self.on_message("rx", bytes(m))
        return good

    def _split(self, raw):
        """(source address, data) from one raw answer."""
        return raw[2], bytes(raw[3:-1])

    def query(self, payload, first_wait=0.3):
        """OBD request to all ECUs. Returns [(ecu address, data), ...] (may hold several
        messages per ECU, e.g. trouble codes 3 per message, VIN in 5 parts)."""
        self._ensure(OBD_FUNCTIONAL)
        out = []
        end = time.perf_counter() + 5.0
        raws = self._transact(self._frame(OBD_FUNCTIONAL, payload, True), first_wait)
        while True:
            pending = False
            for r in raws:
                src, data = self._split(r)
                if len(data) >= 3 and data[0] == 0x7F and data[2] == 0x78:
                    pending = True                          # "busy, wait"
                    continue
                out.append((src, data))
            if not pending or time.perf_counter() > end:
                break
            raws = self._collect(1.0)
        return out

    def query_physical(self, target, payload, timeout=1.0):
        self._ensure(target)
        raws = self._transact(self._frame(target, payload, False), timeout)
        for r in raws:
            src, data = self._split(r)
            if len(data) >= 3 and data[0] == 0x7F and data[2] == 0x78:
                more = self._collect(5.0)
                for r2 in more:
                    s2, d2 = self._split(r2)
                    if s2 == target:
                        return d2
                continue
            if src == target:
                return data
        return None

    def probe(self, target):
        """Is there a module at this address? (fast init to it; read-only)"""
        try:
            self._fast_init(target, functional=False)
            self.kwp = True
            self.session_target = target
            self.last_activity = time.perf_counter()
            return True
        except ObdError:
            self.session_target = None
            return False

    def shutdown(self):
        try:
            self.ser.close()
        except Exception:
            pass


# ======================================================================
#  STN1110 / ELM327-type board
# ======================================================================
ELM_PROTOCOLS = {"auto": "0", "j1850pwm": "1", "j1850vpw": "2", "iso9141": "3",
                 "kwp-slow": "4", "kwp-fast": "5"}
ELM_NAMES = {"1": "SAE J1850 PWM 41.6 kbaud", "2": "SAE J1850 VPW 10.4 kbaud",
             "3": "ISO 9141-2", "4": "ISO 14230-4 KWP2000 (5-baud init)",
             "5": "ISO 14230-4 KWP2000 (fast init)", "6": "ISO 15765-4 CAN 11-bit 500k",
             "7": "ISO 15765-4 CAN 29-bit 500k", "8": "ISO 15765-4 CAN 11-bit 250k",
             "9": "ISO 15765-4 CAN 29-bit 250k"}


class ElmAdapter:
    kind = "elm"

    def __init__(self, port, protocol="auto", baud=9600, serial_factory=None):
        self.want = ELM_PROTOCOLS.get(protocol, "0")
        self.ser = serial_factory() if serial_factory else self._open(port, baud)
        self.protocol = None
        self.proto_num = None
        self.on_message = None
        self.header = None

    @staticmethod
    def _open(port, baud):
        try:
            import serial
        except ImportError:
            raise ObdError("The STN/ELM board needs pyserial:  python -m pip install pyserial")
        return serial.Serial(port, baud, timeout=0.05)

    def _cmd(self, text, timeout=3.0):
        """Send one line, read until the '>' prompt. Returns the answer lines."""
        try:
            self.ser.reset_input_buffer()
        except Exception:
            pass
        self.ser.write((text + "\r").encode())
        buf, end = b"", time.time() + timeout
        while time.time() < end:
            chunk = self.ser.read(256)
            if chunk:
                buf += chunk
                if b">" in buf:
                    break
        text_out = buf.decode("ascii", "replace").replace(">", "")
        lines = [l.strip() for l in text_out.replace("\n", "\r").split("\r")]
        return [l for l in lines if l and l != text]

    def connect(self):
        ident = self._cmd("ATZ", 5.0)
        if not any("ELM" in l or "STN" in l for l in ident):
            ident = self._cmd("ATI")
            if not ident:
                raise ObdError("No answer from the STN/ELM board - check its serial port and baud rate.")
        for c in ("ATE0", "ATL0", "ATS1", "ATH1", "ATAT1", "ATSP" + self.want):
            self._cmd(c)
        ans = self._cmd("0100", 15.0)                      # first request wakes the bus
        joined = " ".join(ans).upper()
        if "UNABLE" in joined or "NO DATA" in joined or "ERROR" in joined or not ans:
            raise ObdError(f"STN/ELM board: no vehicle answer ({' / '.join(ans) or 'nothing'}). "
                           "Ignition ON? Board powered from the OBD plug?")
        num = "".join(self._cmd("ATDPN")).replace("A", "").strip()[:1]
        self.proto_num = num
        self.protocol = ELM_NAMES.get(num, f"protocol {num}") + " (STN/ELM board)"
        self.header = None
        return self.protocol

    def _parse(self, lines):
        out = []
        for l in lines:
            if any(w in l.upper() for w in ("NO DATA", "SEARCHING", "STOPPED", "ERROR", "BUS INIT", "?")):
                continue
            parts = l.split()
            try:
                if parts and len(parts[0]) == 3:            # CAN, 11-bit: "7E8 06 41 00 .."
                    src, n = int(parts[0], 16), int(parts[1], 16)
                    data = bytes(int(x, 16) for x in parts[2:2 + n])
                else:
                    b = [int(x, 16) for x in parts]
                    if len(b) < 4:
                        continue
                    src, data = b[2], bytes(b[3:-1])          # header 3 bytes ... checksum
            except ValueError:
                continue
            if self.on_message:
                self.on_message("rx", bytes.fromhex(l.replace(" ", "")) if len(parts[0]) != 3 else l.encode())
            if len(data) >= 3 and data[0] == 0x7F and data[2] == 0x78:
                continue
            out.append((src, data))
        return out

    def _functional_header(self):
        if self.header is not None:
            default = {"1": "616AF1", "2": "686AF1", "3": "686AF1", "4": "C133F1", "5": "C133F1"}
            self._cmd("ATSH" + default.get(self.proto_num, "686AF1"))
            self.header = None

    def query(self, payload, first_wait=None):
        self._functional_header()
        if self.on_message:
            self.on_message("tx", bytes(payload))
        return self._parse(self._cmd(_hexs(payload).replace(" ", ""), 5.0))

    def query_physical(self, target, payload, timeout=1.0):
        if self.proto_num not in ("4", "5"):
            raise ObdError("Module addressing over the STN/ELM board is for KWP2000 vehicles only.")
        hdr = f"81{target:02X}F1"
        if self.header != hdr:
            self._cmd("ATSH" + hdr)
            self.header = hdr
        if self.on_message:
            self.on_message("tx", bytes(payload))
        for src, data in self._parse(self._cmd(_hexs(payload).replace(" ", ""), max(timeout, 2.0))):
            if src == target:
                return data
        return None

    def probe(self, target):
        try:
            return self.query_physical(target, bytes([0x3E])) is not None
        except ObdError:
            return False

    def shutdown(self):
        try:
            self._cmd("ATPC", 1.0)
            self.ser.close()
        except Exception:
            pass


# ======================================================================
#  The OBD link on top of either transport (same API the pages use)
# ======================================================================
class KLineLink(ObdLink):
    """Reuses ObdLink's PID / freeze-frame logic; replaces the parts where
    K-line and J1850 answers differ from CAN."""

    def __init__(self, transport):
        self.t = transport
        self.bus = transport                 # so shutdown() works the same way
        self.can = None
        self.extended = False
        self.ecus = []
        self.on_frame = None
        self.kind = transport.kind

    def connect(self):
        proto = self.t.connect()
        answers = self.request([0x01, 0x00])
        good = sorted(e for e, a in answers.items() if a[:2] == bytes([0x41, 0x00]))
        if not good:
            raise ObdError(f"{proto}: woke up, but no ECU answered OBD mode 01.")
        self.ecus = good
        return {"protocol": proto, "ecus": [self.ecu_name(e) for e in good]}

    def ecu_name(self, ecu_id):
        return f"{ecu_id:02X}"

    def request_all(self, payload, first_wait=0.3):
        out = {}
        for src, data in self.t.query(bytes(payload), first_wait):
            out.setdefault(src, []).append(data)
        return out

    def request(self, payload, expect=None, first_wait=0.3, idle_wait=0.06):
        return {src: msgs[0] for src, msgs in self.request_all(payload, first_wait).items()}

    def request_physical(self, req_id, resp_id, payload, extended=False, timeout=1.0):
        return self.t.query_physical(req_id & 0xFF, bytes(payload), timeout)

    def read_dtcs(self, mode):
        """K-line / J1850: 3 codes per answer message (no count byte), padded with 00 00."""
        out = {}
        for ecu, msgs in self.request_all([mode]).items():
            codes = []
            for m in msgs:
                if not m or m[0] != mode + 0x40:
                    continue
                data = m[1:]
                for i in range(0, len(data) - 1, 2):
                    if data[i] or data[i + 1]:
                        codes.append(self.decode_dtc(data[i], data[i + 1]))
            out[self.ecu_name(ecu)] = codes
        return out

    def clear_dtcs(self):
        return {self.ecu_name(e): bool(msgs and msgs[0][:1] == b"\x44")
                for e, msgs in self.request_all([0x04], first_wait=1.0).items()}

    def _mode9_text(self, pid, chunk):
        """VIN / calibration IDs arrive as several numbered messages: 49 pid n + 4 bytes."""
        res = {}
        for ecu, msgs in self.request_all([0x09, pid]).items():
            parts = sorted((m[2], m[3:]) for m in msgs if len(m) >= 4 and m[0] == 0x49 and m[1] == pid)
            raw = b"".join(p for _, p in parts)
            res[ecu] = raw
        return res

    def vehicle_info(self):
        info = {"calibration_ids": {}, "ecu_names": {}}
        for ecu, raw in self._mode9_text(0x02, 4).items():
            vin = "".join(chr(c) for c in raw if 48 <= c < 127 and chr(c).isalnum())
            if len(vin) >= 11:
                info["vin"] = vin[-17:]
                break
        for ecu, raw in self._mode9_text(0x04, 4).items():
            ids = [raw[i:i + 16].decode("ascii", "replace").strip("\x00 ") for i in range(0, len(raw), 16)]
            ids = [i for i in ids if i]
            if ids:
                info["calibration_ids"][self.ecu_name(ecu)] = ids
        return info

    def mode06(self):
        raise ObdError("Mode 06 on K-line / J1850 uses the older test-ID format, which Vader-scan "
                       "doesn't read yet - CAN vehicles only for now.")
