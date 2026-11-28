"""
Vader-scan - pids.py
Standard OBD-II mode 01 PIDs (SAE J1979) and how to turn their bytes into numbers.

Each entry:  PID: (name, unit, formula)
The formula gets the data bytes after the PID; A = d[0], B = d[1], ...
A PID the vehicle supports but that is not in this table is still shown,
as raw hex, so nothing the ECU offers is hidden.
"""


def _u16(d):
    return d[0] * 256 + d[1]


def _monitor_status(d):
    mil = "ON" if d[0] & 0x80 else "off"
    return f"MIL {mil}, {d[0] & 0x7F} code(s)"


def _fuel_system(d):
    names = {1: "open loop (cold)", 2: "closed loop", 4: "open loop (load/decel)",
             8: "open loop (fault)", 16: "closed loop (fault)"}
    return names.get(d[0], f"0x{d[0]:02X}")


PIDS = {
    0x01: ("Monitor status / MIL", "", _monitor_status),
    0x03: ("Fuel system status", "", _fuel_system),
    0x04: ("Calculated engine load", "%", lambda d: d[0] * 100 / 255),
    0x05: ("Coolant temperature", "°C", lambda d: d[0] - 40),
    0x06: ("Short term fuel trim B1", "%", lambda d: (d[0] - 128) * 100 / 128),
    0x07: ("Long term fuel trim B1", "%", lambda d: (d[0] - 128) * 100 / 128),
    0x08: ("Short term fuel trim B2", "%", lambda d: (d[0] - 128) * 100 / 128),
    0x09: ("Long term fuel trim B2", "%", lambda d: (d[0] - 128) * 100 / 128),
    0x0A: ("Fuel pressure (gauge)", "kPa", lambda d: d[0] * 3),
    0x0B: ("Intake manifold pressure", "kPa", lambda d: d[0]),
    0x0C: ("Engine RPM", "rpm", lambda d: _u16(d) / 4),
    0x0D: ("Vehicle speed", "km/h", lambda d: d[0]),
    0x0E: ("Timing advance", "°", lambda d: d[0] / 2 - 64),
    0x0F: ("Intake air temperature", "°C", lambda d: d[0] - 40),
    0x10: ("MAF air flow", "g/s", lambda d: _u16(d) / 100),
    0x11: ("Throttle position", "%", lambda d: d[0] * 100 / 255),
    0x1F: ("Run time since start", "s", lambda d: _u16(d)),
    0x21: ("Distance with MIL on", "km", lambda d: _u16(d)),
    0x22: ("Fuel rail pressure (rel. vacuum)", "kPa", lambda d: _u16(d) * 0.079),
    0x23: ("Fuel rail pressure (direct)", "kPa", lambda d: _u16(d) * 10),
    0x2C: ("Commanded EGR", "%", lambda d: d[0] * 100 / 255),
    0x2D: ("EGR error", "%", lambda d: (d[0] - 128) * 100 / 128),
    0x2E: ("Commanded evap purge", "%", lambda d: d[0] * 100 / 255),
    0x2F: ("Fuel tank level", "%", lambda d: d[0] * 100 / 255),
    0x30: ("Warm-ups since codes cleared", "", lambda d: d[0]),
    0x31: ("Distance since codes cleared", "km", lambda d: _u16(d)),
    0x33: ("Barometric pressure", "kPa", lambda d: d[0]),
    0x42: ("Control module voltage", "V", lambda d: _u16(d) / 1000),
    0x43: ("Absolute load", "%", lambda d: _u16(d) * 100 / 255),
    0x44: ("Commanded air/fuel ratio (lambda)", "", lambda d: _u16(d) * 2 / 65536),
    0x45: ("Relative throttle position", "%", lambda d: d[0] * 100 / 255),
    0x46: ("Ambient air temperature", "°C", lambda d: d[0] - 40),
    0x47: ("Absolute throttle position B", "%", lambda d: d[0] * 100 / 255),
    0x49: ("Accelerator pedal position D", "%", lambda d: d[0] * 100 / 255),
    0x4A: ("Accelerator pedal position E", "%", lambda d: d[0] * 100 / 255),
    0x4C: ("Commanded throttle actuator", "%", lambda d: d[0] * 100 / 255),
    0x4D: ("Time run with MIL on", "min", lambda d: _u16(d)),
    0x4E: ("Time since codes cleared", "min", lambda d: _u16(d)),
    0x5A: ("Relative accelerator pedal", "%", lambda d: d[0] * 100 / 255),
    0x5C: ("Engine oil temperature", "°C", lambda d: d[0] - 40),
    0x5E: ("Engine fuel rate", "L/h", lambda d: _u16(d) / 20),
    0x61: ("Driver demand torque", "%", lambda d: d[0] - 125),
    0x62: ("Actual engine torque", "%", lambda d: d[0] - 125),
    0x63: ("Engine reference torque", "Nm", lambda d: _u16(d)),
    0xA6: ("Odometer", "km", lambda d: int.from_bytes(d[:4], "big") / 10),
}

# ----------------------------------------------------------------------
#  Multi-value PIDs (mostly diesel). Byte A says which values the engine
#  supports (bit 0 = first value ...); only supported ones are shown.
#  Each entry: PID: (title, [(support bit, name, unit, function of data)])
# ----------------------------------------------------------------------
def _w(d, i):
    return d[i] * 256 + d[i + 1]


MULTI = {
    0x66: ("MAF", [(0, "MAF sensor A", "g/s", lambda d: _w(d, 1) / 32),
                   (1, "MAF sensor B", "g/s", lambda d: _w(d, 3) / 32)]),
    0x67: ("Coolant temperature", [(0, "Coolant temp sensor 1", "°C", lambda d: d[1] - 40),
                                   (1, "Coolant temp sensor 2", "°C", lambda d: d[2] - 40)]),
    0x69: ("EGR", [(0, "EGR A commanded", "%", lambda d: d[1] * 100 / 255),
                   (1, "EGR A actual", "%", lambda d: d[2] * 100 / 255),
                   (2, "EGR A error", "%", lambda d: d[3] * 100 / 128 - 100),
                   (3, "EGR B commanded", "%", lambda d: d[4] * 100 / 255),
                   (4, "EGR B actual", "%", lambda d: d[5] * 100 / 255),
                   (5, "EGR B error", "%", lambda d: d[6] * 100 / 128 - 100)]),
    0x6D: ("Fuel pressure control", [(0, "Rail pressure commanded", "bar", lambda d: _w(d, 1) * 10 / 100),
                                     (1, "Rail pressure actual", "bar", lambda d: _w(d, 3) * 10 / 100)]),
    0x70: ("Boost pressure", [(0, "Boost A commanded (abs)", "kPa", lambda d: _w(d, 1) * 0.03125),
                              (1, "Boost A actual (abs)", "kPa", lambda d: _w(d, 3) * 0.03125),
                              (2, "Boost B commanded (abs)", "kPa", lambda d: _w(d, 5) * 0.03125),
                              (3, "Boost B actual (abs)", "kPa", lambda d: _w(d, 7) * 0.03125)]),
    0x73: ("Exhaust pressure", [(0, "Exhaust pressure bank 1", "kPa", lambda d: _w(d, 1) * 0.01),
                                (1, "Exhaust pressure bank 2", "kPa", lambda d: _w(d, 3) * 0.01)]),
    0x77: ("Charge air cooler temp", [(0, "Charge air temp B1 S1", "°C", lambda d: d[1] - 40),
                                      (1, "Charge air temp B1 S2", "°C", lambda d: d[2] - 40),
                                      (2, "Charge air temp B2 S1", "°C", lambda d: d[3] - 40),
                                      (3, "Charge air temp B2 S2", "°C", lambda d: d[4] - 40)]),
    0x78: ("Exhaust gas temp bank 1", [(i, f"Exhaust temp B1 S{i + 1}", "°C",
                                        (lambda k: lambda d: _w(d, 1 + 2 * k) / 10 - 40)(i)) for i in range(4)]),
    0x79: ("Exhaust gas temp bank 2", [(i, f"Exhaust temp B2 S{i + 1}", "°C",
                                        (lambda k: lambda d: _w(d, 1 + 2 * k) / 10 - 40)(i)) for i in range(4)]),
    0x7A: ("DPF bank 1", [(0, "DPF B1 delta pressure", "kPa", lambda d: _w(d, 1) * 0.01),
                          (1, "DPF B1 inlet pressure", "kPa", lambda d: _w(d, 3) * 0.01),
                          (2, "DPF B1 outlet pressure", "kPa", lambda d: _w(d, 5) * 0.01)]),
    0x7B: ("DPF bank 2", [(0, "DPF B2 delta pressure", "kPa", lambda d: _w(d, 1) * 0.01),
                          (1, "DPF B2 inlet pressure", "kPa", lambda d: _w(d, 3) * 0.01),
                          (2, "DPF B2 outlet pressure", "kPa", lambda d: _w(d, 5) * 0.01)]),
    0x7F: ("Engine run time", [(0, "Engine run time total", "h", lambda d: int.from_bytes(d[1:5], "big") / 3600),
                               (1, "Engine run time idle", "h", lambda d: int.from_bytes(d[5:9], "big") / 3600),
                               (2, "Engine run time PTO", "h", lambda d: int.from_bytes(d[9:13], "big") / 3600)]),
}

# Plain multi-value PIDs without a support byte
SPLIT = {
    0x7C: [("DPF temperature", "°C", lambda d: _w(d, 0) / 10 - 40)],
    0x9B: [("AdBlue concentration", "%", lambda d: d[1] * 0.25),
           ("AdBlue tank temperature", "°C", lambda d: d[2] - 40),
           ("AdBlue tank level", "%", lambda d: d[3] * 100 / 255)],
    0x9D: [("Engine fuel rate", "g/s", lambda d: _w(d, 0) * 0.02),
           ("Vehicle fuel rate", "g/s", lambda d: _w(d, 2) * 0.02)],
    0x9E: [("Exhaust flow rate", "kg/h", lambda d: _w(d, 0) / 5)],
    0xA2: [("Cylinder fuel rate", "mg/stroke", lambda d: _w(d, 0) / 32)],
}


def decode_multi(pid, data):
    """Multi-value PIDs -> [(name, value, unit), ...]; None if not a multi-value PID."""
    out = []
    try:
        if pid in MULTI:
            for bit, name, unit, fn in MULTI[pid][1]:
                if data[0] & (1 << bit):
                    out.append((name, round(fn(data), 2), unit))
            return out
        if pid in SPLIT:
            for name, unit, fn in SPLIT[pid]:
                out.append((name, round(fn(data), 2), unit))
            return out
    except (IndexError, ValueError):
        return None
    return None


def decode_rows(pid, data):
    """Every PID as a list of rows: multi-value PIDs give one row per value."""
    m = decode_multi(pid, data)
    if m:
        return [(f"{pid:02X}.{i}", n, v, u) for i, (n, v, u) in enumerate(m)]
    n, v, u = decode(pid, data)
    return [(f"{pid:02X}", n, v, u)]


# Bitmap PIDs (00, 20, 40 ...) only say which PIDs exist - never shown as values
BITMAP_PIDS = {0x00, 0x20, 0x40, 0x60, 0x80, 0xA0, 0xC0, 0xE0}


def decode(pid, data):
    """Returns (name, value, unit). Unknown PIDs come back as raw hex."""
    entry = PIDS.get(pid)
    if entry:
        name, unit, fn = entry
        try:
            value = fn(data)
            if isinstance(value, float):
                value = round(value, 2)
            return name, value, unit
        except (IndexError, ValueError):
            pass
    m = decode_multi(pid, data)
    if m:
        return (MULTI.get(pid, ("",))[0] or m[0][0],
                " · ".join(f"{n} {v} {u}".strip() for n, v, u in m), "")
    name = entry[0] if entry else f"PID {pid:02X} (not decoded)"
    return name, " ".join(f"{b:02X}" for b in data), "raw"
