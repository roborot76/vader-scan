"""
Vader-scan - mode06.py
OBD-II Mode 06: the ECU's own on-board test results (SAE J1979).

Each answer record is 9 bytes:  MID TID UASID  value(2)  min(2)  max(2)
  MID   = which monitor (catalyst, EGR, misfire cylinder 3 ...)
  TID   = which test inside that monitor
  UASID = unit and scaling of the three numbers
Pass/fail is judged on the raw numbers (min <= value <= max), so it is
right even for a UASID this table doesn't know - those are shown raw.
"""

# MID names (the monitors). Not every engine has all of them.
MID = {
    0x01: "O2 sensor B1 S1", 0x02: "O2 sensor B1 S2", 0x03: "O2 sensor B1 S3", 0x04: "O2 sensor B1 S4",
    0x05: "O2 sensor B2 S1", 0x06: "O2 sensor B2 S2", 0x07: "O2 sensor B2 S3", 0x08: "O2 sensor B2 S4",
    0x21: "Catalyst B1", 0x22: "Catalyst B2",
    0x31: "EGR monitor B1", 0x32: "EGR monitor B2", 0x33: "EGR/VVT monitor B3", 0x34: "EGR/VVT monitor B4",
    0x35: "VVT monitor B1", 0x36: "VVT monitor B2",
    0x39: "EVAP 0.150 in", 0x3A: "EVAP 0.090 in", 0x3B: "EVAP 0.040 in", 0x3C: "EVAP 0.020 in",
    0x3D: "Purge flow",
    0x41: "O2 heater B1 S1", 0x42: "O2 heater B1 S2", 0x43: "O2 heater B1 S3", 0x44: "O2 heater B1 S4",
    0x45: "O2 heater B2 S1", 0x46: "O2 heater B2 S2", 0x47: "O2 heater B2 S3", 0x48: "O2 heater B2 S4",
    0x61: "Heated catalyst B1", 0x62: "Heated catalyst B2",
    0x71: "Secondary air 1", 0x72: "Secondary air 2",
    0x81: "Fuel system B1", 0x82: "Fuel system B2",
    0x85: "Boost pressure B1", 0x86: "Boost pressure B2",
    0x90: "NOx adsorber B1", 0x91: "NOx adsorber B2",
    0x98: "NOx catalyst B1", 0x99: "NOx catalyst B2",
    0xA1: "Misfire general", 0xA2: "Misfire cylinder 1", 0xA3: "Misfire cylinder 2",
    0xA4: "Misfire cylinder 3", 0xA5: "Misfire cylinder 4", 0xA6: "Misfire cylinder 5",
    0xA7: "Misfire cylinder 6", 0xA8: "Misfire cylinder 7", 0xA9: "Misfire cylinder 8",
    0xB0: "PM filter B1", 0xB1: "PM filter B2",
}

# UASID -> (factor, offset, unit).  0x80+ = signed version.
UASID = {
    0x01: (1, 0, ""), 0x02: (0.1, 0, ""), 0x03: (0.01, 0, ""), 0x04: (0.001, 0, ""),
    0x05: (0.0000305, 0, ""), 0x06: (0.000305, 0, ""), 0x07: (0.25, 0, "rpm"),
    0x08: (0.01, 0, "km/h"), 0x09: (1, 0, "km/h"), 0x0A: (0.122, 0, "mV"),
    0x0B: (0.001, 0, "V"), 0x0C: (0.01, 0, "V"), 0x0D: (0.00390625, 0, "mA"),
    0x0E: (0.001, 0, "A"), 0x0F: (0.01, 0, "A"), 0x10: (1, 0, "ms"), 0x11: (100, 0, "ms"),
    0x12: (1, 0, "s"), 0x13: (1, 0, "mOhm"), 0x14: (1, 0, "Ohm"), 0x15: (1, 0, "kOhm"),
    0x16: (0.1, -40, "°C"), 0x17: (0.01, 0, "kPa"), 0x18: (0.0117, 0, "kPa"),
    0x19: (0.079, 0, "kPa"), 0x1A: (1, 0, "kPa"), 0x1B: (10, 0, "kPa"),
    0x1C: (0.01, 0, "°"), 0x1D: (0.5, 0, "°"), 0x1E: (0.0000305, 0, "lambda"),
    0x1F: (0.05, 0, "A/F"), 0x20: (0.0039062, 0, "ratio"), 0x21: (1, 0, "mHz"),
    0x22: (1, 0, "Hz"), 0x23: (1, 0, "kHz"), 0x24: (1, 0, "counts"), 0x25: (1, 0, "km"),
    0x26: (0.1, 0, "mV/ms"), 0x27: (0.01, 0, "g/s"), 0x28: (1, 0, "g/s"),
    0x29: (0.25, 0, "Pa/s"), 0x2A: (0.001, 0, "kg/h"), 0x2B: (1, 0, "switches"),
    0x2C: (0.01, 0, "g/cyl"), 0x2D: (0.01, 0, "mg/stroke"), 0x2F: (0.01, 0, "%"),
    0x30: (0.001526, 0, "%"), 0x31: (0.001, 0, "L"), 0x34: (1, 0, "min"),
    0x35: (10, 0, "ms"), 0x36: (0.01, 0, "g"), 0x37: (0.1, 0, "g"), 0x38: (1, 0, "g"),
    0x3C: (0.1, 0, "µs"), 0x3D: (0.01, 0, "mA"), 0x40: (1, 0, "ppm"),
    0x81: (1, 0, ""), 0x82: (0.1, 0, ""), 0x83: (0.01, 0, ""), 0x84: (0.001, 0, ""),
    0x8A: (0.122, 0, "mV"), 0x8B: (0.001, 0, "V"), 0x8C: (0.01, 0, "V"),
    0x8E: (0.001, 0, "A"), 0x90: (1, 0, "ms"), 0x96: (0.1, 0, "°C"),
    0x9C: (0.01, 0, "°"), 0x9D: (0.5, 0, "°"), 0xA8: (1, 0, "g/s"), 0xA9: (0.25, 0, "Pa/s"),
    0xAF: (0.01, 0, "%"), 0xFC: (0.01, 0, "kPa"), 0xFD: (0.001, 0, "kPa"), 0xFE: (0.25, 0, "Pa"),
}


def _row(mid, tid, uas, vals):
    signed = uas >= 0x80
    raw = [int.from_bytes(vals[k * 2:k * 2 + 2], "big", signed=signed) for k in range(3)]
    val, lo, hi = raw
    if uas in UASID:
        f, off, unit = UASID[uas]
        conv = [round(x * f + off, 4) for x in raw]
    else:
        unit, conv = f"raw (UASID {uas:02X})", raw
    return {"mid": f"{mid:02X}", "monitor": MID.get(mid, f"MID {mid:02X}"), "tid": f"{tid:02X}",
            "value": conv[0], "min": conv[1], "max": conv[2], "unit": unit, "pass": lo <= val <= hi}


def decode_records(mid, data):
    """data = the answer after the 0x46 byte, starting with the MID.
    CAN answers repeat the MID before every test (9-byte records);
    if an ECU doesn't, fall back to 8-byte records after one MID byte."""
    rows = []
    if len(data) >= 9 and len(data) % 9 == 0 and all(data[i] == mid for i in range(0, len(data), 9)):
        for i in range(0, len(data), 9):
            r = data[i:i + 9]
            rows.append(_row(mid, r[1], r[2], r[3:9]))
    elif len(data) >= 9 and (len(data) - 1) % 8 == 0:
        for i in range(1, len(data), 8):
            r = data[i:i + 8]
            rows.append(_row(mid, r[0], r[1], r[2:8]))
    return rows
