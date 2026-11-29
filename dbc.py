"""
Vader-scan - dbc.py
Reads and writes DBC files: the standard way to describe which bits of a
CAN frame are which signal.

A DBC message line:   BO_ 416 BRAKE_DEMO: 8 Vector__XXX
A DBC signal line:     SG_ Pressure : 39|16@0+ (1,0) [0|65535] "kPa" Vector__XXX
                              name    start|length@order sign (scale,offset) [min|max] "unit"
    order  @1 = Intel (little-endian), start = lowest bit
           @0 = Motorola (big-endian), start = most significant bit
    sign   + unsigned, - signed
Bit numbering: bit 0 = lowest bit of byte 0, bit 7 = highest bit of byte 0,
bit 8 = lowest bit of byte 1, and so on.
Multiplexed signals are read but only plain (non-multiplexed) ones are decoded.
"""

import os
import re

SG_RE = re.compile(r'^\s*SG_\s+(\w+)\s*(\S*)\s*:\s*(\d+)\|(\d+)@([01])([+-])\s*'
                   r'\(([-\d.eE+]+),([-\d.eE+]+)\)\s*\[([-\d.eE+]+)\|([-\d.eE+]+)\]\s*"([^"]*)"')
BO_RE = re.compile(r'^\s*BO_\s+(\d+)\s+(\w+)\s*:\s*(\d+)')
VAL_RE = re.compile(r'^\s*VAL_\s+(\d+)\s+(\w+)\s+(.*);')


class Dbc:
    def __init__(self, name=""):
        self.name = name
        self.messages = {}            # (id, ext) -> {"name", "dlc", "signals": [...]}

    def signals_for(self, fid, ext):
        m = self.messages.get((fid, ext))
        return m["signals"] if m else []

    def decode(self, fid, ext, data):
        out = []
        for s in self.signals_for(fid, ext):
            if s["mux"]:
                continue
            v = extract(data, s)
            if v is not None:
                row = {"name": s["name"], "value": v, "unit": s["unit"]}
                names = s.get("values")
                if names and v in names:
                    row["text"] = names[v]          # VAL_ table: 104 -> "P"
                out.append(row)
        return out

    def listing(self):
        rows = []
        for (fid, ext), m in sorted(self.messages.items()):
            for s in m["signals"]:
                rows.append({"id": f"{fid:08X}" if ext else f"{fid:03X}", "message": m["name"],
                             "signal": s["name"], "unit": s["unit"], "mux": bool(s["mux"]),
                             "min": s["min"], "max": s["max"], "idnum": fid, "ext": ext})
        return rows


def load(path):
    d = Dbc(os.path.basename(path))
    current = None
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            m = BO_RE.match(line)
            if m:
                raw = int(m.group(1))
                ext = bool(raw & 0x80000000)
                fid = raw & 0x1FFFFFFF
                current = (fid, ext)
                d.messages[current] = {"name": m.group(2), "dlc": int(m.group(3)), "signals": []}
                continue
            m = SG_RE.match(line)
            if m and current:
                d.messages[current]["signals"].append({
                    "name": m.group(1), "mux": m.group(2), "start": int(m.group(3)),
                    "length": int(m.group(4)), "little": m.group(5) == "1",
                    "signed": m.group(6) == "-", "scale": float(m.group(7)),
                    "offset": float(m.group(8)), "min": float(m.group(9)),
                    "max": float(m.group(10)), "unit": m.group(11)})
                continue
            m = VAL_RE.match(line)
            if m:                                   # value names, e.g. VAL_ 174 Gear 104 "P" 89 "R" ;
                raw = int(m.group(1))
                key = (raw & 0x1FFFFFFF, bool(raw & 0x80000000))
                pairs = re.findall(r'(-?\d+)\s+"([^"]*)"', m.group(3))
                for sig in d.messages.get(key, {}).get("signals", []):
                    if sig["name"] == m.group(2):
                        sig["values"] = {float(k): t for k, t in pairs}
    return d


def extract(data, s):
    """Pull one signal's value out of the frame bytes."""
    n, length = len(data), s["length"]
    if s["little"]:
        if s["start"] + length > n * 8:
            return None
        raw = (int.from_bytes(data, "little") >> s["start"]) & ((1 << length) - 1)
    else:
        msb_byte, msb_bit = divmod(s["start"], 8)
        msb_lin = msb_byte * 8 + (7 - msb_bit)        # position counted from the top of byte 0
        lsb_lin = msb_lin + length - 1
        if lsb_lin >= n * 8:
            return None
        raw = (int.from_bytes(data, "big") >> (n * 8 - 1 - lsb_lin)) & ((1 << length) - 1)
    if s["signed"] and raw & (1 << (length - 1)):
        raw -= 1 << length
    value = raw * s["scale"] + s["offset"]
    return round(value, 6)


def signal_from_bytes(name, start_byte, nbytes, order, signed, bit, scale, offset, unit=""):
    """Turn a Graph-tab byte signal into DBC terms (start bit, length, byte order)."""
    if bit not in (None, ""):
        return {"name": name, "start": start_byte * 8 + int(bit), "length": 1, "little": True,
                "signed": False, "scale": scale, "offset": offset, "unit": unit}
    if order == "le" or nbytes == 1:
        return {"name": name, "start": start_byte * 8, "length": nbytes * 8, "little": True,
                "signed": signed, "scale": scale, "offset": offset, "unit": unit}
    return {"name": name, "start": start_byte * 8 + 7, "length": nbytes * 8, "little": False,
            "signed": signed, "scale": scale, "offset": offset, "unit": unit}


def append_signal(path, fid, ext, sig, dlc=8):
    """Add a signal to a DBC file (made if missing). Adds the message if it isn't there.
    Returns the signal name actually written (made unique if needed)."""
    name = re.sub(r"\W", "_", sig["name"]).strip("_") or "SIGNAL"
    if name[0].isdigit():
        name = "S_" + name
    existing = load(path) if os.path.exists(path) else Dbc()
    taken = {s["name"] for s in existing.signals_for(fid, ext)}
    base, k = name, 2
    while name in taken:
        name, k = f"{base}_{k}", k + 1
    sg = (f' SG_ {name} : {sig["start"]}|{sig["length"]}@{"1" if sig["little"] else "0"}'
          f'{"-" if sig["signed"] else "+"} ({float(sig["scale"]):g},{float(sig["offset"]):g}) [0|0] '
          f'"{sig.get("unit", "")}" Vector__XXX\n')
    raw_id = fid | (0x80000000 if ext else 0)
    lines = []
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    else:
        lines = ['VERSION ""\n', "\n", "NS_ :\n", "\n", "BS_:\n", "\n", "BU_:\n", "\n"]
    idx = None
    for i, line in enumerate(lines):
        m = BO_RE.match(line)
        if m and int(m.group(1)) == raw_id:
            idx = i
            break
    if idx is None:
        lines += ["\n", f"BO_ {raw_id} MSG_{fid:X}: {dlc} Vector__XXX\n", sg]
    else:
        j = idx + 1
        while j < len(lines) and lines[j].strip().startswith("SG_"):
            j += 1
        lines.insert(j, sg)
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(lines)
    return name
