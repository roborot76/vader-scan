"""
Vader-scan - gauges.py
What the Gauges page can show, and how each card gets its number.

Two kinds of gauge:
  obd  - a mode 01 PID the vehicle said it supports. Vader-scan asks for it
         (only the PIDs that are on screen), so more OBD cards = slower updates.
  bus  - a signal from the loaded DBC file. Taken from the traffic the PCAN
         already receives (listening only), so it costs the vehicle nothing.

Keys stay the same between visits, so the cards picked for a VIN come back:
  obd:<ECU id hex>:<PID hex>:<value number in the PID>   e.g. obd:18DAF158:6D:1
  bus:<frame id hex>:<signal name>                       e.g. bus:087:Brake_pressure_A
"""

import pids as pidtable

# Bar ranges for common PIDs. Anything not here uses the full range of its formula.
RANGES = {
    0x04: (0, 100), 0x05: (-40, 130), 0x0B: (0, 300), 0x0C: (0, 5000), 0x0D: (0, 160),
    0x0F: (-40, 100), 0x10: (0, 300), 0x11: (0, 100), 0x1F: (0, 3600), 0x2F: (0, 100),
    0x33: (80, 110), 0x42: (10, 16), 0x46: (-40, 60), 0x5C: (-40, 150),
}
# Multi-value PIDs: range per value table entry where the formula's full span is useless
MULTI_RANGES = {
    0x6D: (0, 2500), 0x70: (0, 400), 0x73: (0, 400), 0x77: (-40, 100),
    0x78: (-40, 900), 0x79: (-40, 900), 0x7A: (0, 100), 0x7B: (0, 100),
}
SPLIT_RANGES = {(0x7C, 0): (-40, 900), (0x9B, 0): (0, 100), (0x9B, 1): (-40, 80), (0x9B, 2): (0, 100),
                (0x9D, 0): (0, 20), (0x9D, 1): (0, 20), (0x9E, 0): (0, 1000), (0xA2, 0): (0, 100)}


def _span(fn, length, support=False):
    """Lowest and highest value a formula can give (all bytes 00 vs all FF)."""
    lo = bytes([0xFF] if support else []) + bytes(length)
    hi = bytes([0xFF] * (length + (1 if support else 0)))
    try:
        a, b = fn(lo), fn(hi)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return (round(min(a, b), 2), round(max(a, b), 2))
    except (IndexError, ValueError, TypeError):
        pass
    return (0, 100)


def _r(x):
    return round(x, 2) if isinstance(x, float) else x


# ---------------------------------------------------------------- catalog
def catalog(live_pids, ecu_name, dbc=None, bus_ok=True):
    """Everything this vehicle offers, as cards to pick from."""
    items = []
    for ecu in sorted(live_pids):
        group = f"OBD · {ecu_name(ecu)}"
        for pid in sorted(live_pids[ecu]):
            base = f"obd:{ecu:X}:{pid:02X}"
            if pid in pidtable.MULTI:
                for i, (bit, name, unit, fn) in enumerate(pidtable.MULTI[pid][1]):
                    rng = MULTI_RANGES.get(pid) or _span(fn, 12, support=True)
                    items.append({"key": f"{base}:{i}", "group": group, "name": name, "unit": unit,
                                  "min": rng[0], "max": rng[1], "kind": "obd", "pid": f"{pid:02X}"})
            elif pid in pidtable.SPLIT:
                for i, (name, unit, fn) in enumerate(pidtable.SPLIT[pid]):
                    rng = SPLIT_RANGES.get((pid, i)) or _span(fn, 8)
                    items.append({"key": f"{base}:{i}", "group": group, "name": name, "unit": unit,
                                  "min": rng[0], "max": rng[1], "kind": "obd", "pid": f"{pid:02X}"})
            else:
                entry = pidtable.PIDS.get(pid)
                name, unit = (entry[0], entry[1]) if entry else (f"PID {pid:02X} (not decoded)", "raw")
                rng = RANGES.get(pid) or (_span(entry[2], 4) if entry else (0, 255))
                items.append({"key": f"{base}:0", "group": group, "name": name, "unit": unit,
                              "min": rng[0], "max": rng[1], "kind": "obd", "pid": f"{pid:02X}"})
    if dbc and bus_ok:
        group = f"Bus · {dbc.name}"
        for s in dbc.listing():
            if s["mux"]:
                continue
            items.append({"key": f"bus:{s['id']}:{s['signal']}", "group": group,
                          "name": s["signal"].replace("_", " "), "unit": s["unit"],
                          "min": s["min"], "max": s["max"], "kind": "bus", "id": s["id"]})
    return items


def obd_pids(keys):
    """Cards on screen -> {pid: {ecu ids}} that have to be asked for."""
    need = {}
    for k in keys:
        if k.startswith("obd:"):
            _, ecu, pid, _ = k.split(":")
            need.setdefault(int(pid, 16), set()).add(int(ecu, 16))
    return need


# ---------------------------------------------------------------- values
def obd_value(key, raw):
    """raw = {(ecu, pid): (data bytes, time)} -> (value, text, time) or None."""
    _, ecu, pid, idx = key.split(":")
    ecu, pid, idx = int(ecu, 16), int(pid, 16), int(idx)
    got = raw.get((ecu, pid))
    if not got:
        return None
    data, t = got
    try:
        if pid in pidtable.MULTI:
            bit, _, _, fn = pidtable.MULTI[pid][1][idx]
            if not data[0] & (1 << bit):
                return (None, "not supported", t)
            return (_r(fn(data)), None, t)
        if pid in pidtable.SPLIT:
            return (_r(pidtable.SPLIT[pid][idx][2](data)), None, t)
    except (IndexError, ValueError):
        return (None, "bad answer", t)
    _, v, unit = pidtable.decode(pid, data)
    if isinstance(v, (int, float)):
        return (_r(v), None, t)
    return (None, str(v), t)                 # text PIDs (MIL status, fuel system) and raw hex


def bus_value(key, sniffer, dbc, now):
    """Latest frame from the sniffer, decoded with the DBC -> (value, text, age s) or None."""
    if not (sniffer and dbc):
        return None
    _, fid_txt, sig = key.split(":", 2)
    fid, ext = int(fid_txt, 16), len(fid_txt) > 3
    with sniffer.lock:
        s = sniffer.ids.get((fid, ext))
        data, last = (s["data"], s["last"]) if s else (None, None)
    if data is None:
        return None
    for row in dbc.decode(fid, ext, data):
        if row["name"] == sig:
            return (_r(row["value"]), row.get("text"), max(0.0, now - last))
    return None
