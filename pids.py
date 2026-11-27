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
    name = entry[0] if entry else f"PID {pid:02X} (not decoded)"
    return name, " ".join(f"{b:02X}" for b in data), "raw"
