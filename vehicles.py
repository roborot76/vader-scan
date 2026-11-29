"""
Vader-scan - vehicles.py
Vehicle history: one folder per VIN, one file per visit.

  vehicles\\<VIN>\\vehicle.json          name you give it, VIN, calibration IDs, modules seen
  vehicles\\<VIN>\\visits\\<date>.json   everything read during that visit

A visit opens when you press Connect on the OBD page and the VIN is read.
It stays open (same VIN, within 12 hours) until another vehicle connects or
you press End visit. Codes, freeze frame, clears, Mode 06, module-reader
results and recordings made during it are filed into it as you work.
Recordings stay in recordings\\ (so Replay keeps working); the visit lists them.
"""

import html
import json
import os
import threading
import time
from datetime import datetime

KEEP_OPEN_S = 12 * 3600


def _fault_codes(module_result):
    """Only codes with a failure bit (also fixes visits saved before the filter existed)."""
    from uds_tools import code_kind
    out = []
    for c in (module_result or {}).get("codes", []):
        kind = c.get("kind") or code_kind(c["status"])
        if kind:
            out.append(dict(c, kind=kind))
    return out


def _now_iso():
    return datetime.now().isoformat(timespec="seconds")


def _write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)                       # never leaves a half-written file


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _safe_vin(vin):
    v = "".join(c for c in (vin or "").upper() if c.isalnum())
    return v or "NO_VIN"


class Garage:
    def __init__(self, folder):
        self.dir = folder
        os.makedirs(folder, exist_ok=True)
        self.lock = threading.Lock()
        self.visit = None            # the open visit (dict) or None
        self.visit_path = None

    # ---------- paths ----------
    def _vdir(self, vin):
        return os.path.join(self.dir, _safe_vin(vin))

    def _vehicle_path(self, vin):
        return os.path.join(self._vdir(vin), "vehicle.json")

    # ---------- visits ----------
    def open_visit(self, info):
        """Called after Connect. info = the OBD connect result (vin, protocol, ecus...)."""
        vin = _safe_vin(info.get("vin"))
        if vin == "NO_VIN":
            cal = next(iter((info.get("calibration_ids") or {}).values()), [""])
            vin = "NO_VIN_" + "".join(c for c in (cal[0] if cal else "") if c.isalnum())[:16]
        with self.lock:
            if self.visit and self.visit["vin"] == vin and \
                    time.time() - self.visit["started_ts"] < KEEP_OPEN_S:
                self._merge_vehicle(vin, info)
                self.visit["connects"] += 1
                self._save()
                return self.summary()
            self._close()
            os.makedirs(os.path.join(self._vdir(vin), "visits"), exist_ok=True)
            self._merge_vehicle(vin, info)
            vid = datetime.now().strftime("%Y%m%d_%H%M%S")
            self.visit = {
                "id": vid, "vin": vin, "started": _now_iso(), "started_ts": time.time(),
                "ended": None, "connects": 1, "protocol": info.get("protocol", ""),
                "ecus": info.get("ecus", []), "ecu_names": info.get("ecu_names", {}),
                "calibration_ids": info.get("calibration_ids", {}),
                "codes": None, "freeze": None, "mode06": None, "events": [],
                "module_codes": {}, "module_ident": {}, "recordings": [], "notes": "",
            }
            self.visit_path = os.path.join(self._vdir(vin), "visits", vid + ".json")
            self._save()
            return self.summary()

    def _merge_vehicle(self, vin, info):
        path = self._vehicle_path(vin)
        v = _read_json(path, {}) or {}
        v.setdefault("vin", vin)
        v.setdefault("name", "")
        v.setdefault("notes", "")
        v.setdefault("first_seen", _now_iso())
        v["last_seen"] = _now_iso()
        v["protocol"] = info.get("protocol", v.get("protocol", ""))
        if info.get("vehicle"):
            v["vehicle"] = info["vehicle"]              # model year + maker, decoded from the VIN
        if info.get("calibration_ids"):
            v["calibration_ids"] = info["calibration_ids"]
        if info.get("ecu_names"):
            v["ecu_names"] = info["ecu_names"]
        v.setdefault("modules", {})
        _write_json(path, v)

    def _save(self):
        if self.visit and self.visit_path:
            _write_json(self.visit_path, self.visit)

    def _close(self):
        if self.visit:
            self.visit["ended"] = _now_iso()
            self._save()
        self.visit, self.visit_path = None, None

    def end_visit(self):
        with self.lock:
            self._close()
        return {"visit": None}

    def record(self, kind, data, key=None):
        """File a result into the open visit. Silently does nothing if no visit is open."""
        with self.lock:
            v = self.visit
            if not v:
                return
            stamp = _now_iso()
            if kind in ("codes", "freeze", "mode06"):
                v[kind] = {"at": stamp, "data": data}
            elif kind == "cleared":
                v["events"].append({"at": stamp, "what": "codes cleared", "data": data})
                v["codes_before_clear"] = v.get("codes")
            elif kind in ("module_codes", "module_ident"):
                v[kind][key] = {"at": stamp, "data": data}
                vp = self._vehicle_path(v["vin"])
                veh = _read_json(vp, {}) or {}
                mods = veh.setdefault("modules", {})
                m = mods.setdefault(key, {"first_seen": stamp})
                m["last_seen"] = stamp
                if kind == "module_ident":
                    for row in data:
                        if row.get("ok") and row.get("name"):
                            m[row["name"]] = row.get("ascii", "")
                _write_json(vp, veh)
            elif kind == "recording":
                if data not in v["recordings"]:
                    v["recordings"].append(data)
            elif kind == "event":
                v["events"].append({"at": stamp, "what": data})
            self._save()

    def set_notes(self, notes):
        with self.lock:
            if not self.visit:
                raise ValueError("No visit open - press Connect first.")
            self.visit["notes"] = notes or ""
            self._save()
        return self.summary()

    def summary(self):
        v = self.visit
        if not v:
            return None
        veh = _read_json(self._vehicle_path(v["vin"]), {}) or {}
        return {"id": v["id"], "vin": v["vin"], "name": veh.get("name", ""),
                "started": v["started"], "notes": v["notes"],
                "recordings": v["recordings"], "events": len(v["events"])}

    # ---------- gauges (per VIN) ----------
    def gauges_load(self, vin):
        """{"catalog": [...], "used": [{"key", "min", "max"}, ...], "dbc": ""} for this VIN."""
        d = _read_json(os.path.join(self._vdir(vin), "gauges.json"), {}) or {}
        return {"catalog": d.get("catalog", []), "used": d.get("used", []),
                "dbc": d.get("dbc", ""), "updated": d.get("updated", "")}

    def gauges_save(self, vin, **changes):
        os.makedirs(self._vdir(vin), exist_ok=True)
        d = self.gauges_load(vin)
        d.update(changes)
        d["updated"] = _now_iso()
        _write_json(os.path.join(self._vdir(vin), "gauges.json"), d)
        return d

    def gauges_last_vin(self):
        """The VIN whose gauge list was used most recently (for the page before Connect)."""
        best = (0, None)
        for n in os.listdir(self.dir):
            p = os.path.join(self.dir, n, "gauges.json")
            if os.path.isfile(p):
                best = max(best, (os.path.getmtime(p), n))
        return best[1]

    # ---------- vehicles ----------
    def update_vehicle(self, vin, name=None, notes=None):
        path = self._vehicle_path(vin)
        v = _read_json(path)
        if v is None:
            raise ValueError(f"Unknown vehicle {vin}")
        if name is not None:
            v["name"] = name.strip()
        if notes is not None:
            v["notes"] = notes
        _write_json(path, v)
        return v

    def _visits(self, vin):
        d = os.path.join(self._vdir(vin), "visits")
        if not os.path.isdir(d):
            return []
        out = []
        for n in sorted(os.listdir(d)):
            if n.endswith(".json"):
                v = _read_json(os.path.join(d, n))
                if v:
                    out.append(v)
        return out

    def list_vehicles(self):
        rows = []
        for n in os.listdir(self.dir):
            v = _read_json(os.path.join(self.dir, n, "vehicle.json"))
            if not v:
                continue
            visits = self._visits(n)
            last = visits[-1] if visits else {}
            codes = _code_set(last)
            rows.append({"vin": v["vin"], "name": v.get("name", ""), "vehicle": v.get("vehicle") or _vin_text(v["vin"]),
                         "visits": len(visits),
                         "last_seen": v.get("last_seen", ""), "open_codes": len(codes)})
        rows.sort(key=lambda r: r["last_seen"], reverse=True)
        return rows

    def vehicle_detail(self, vin):
        v = _read_json(self._vehicle_path(vin))
        if v is None:
            raise ValueError(f"Unknown vehicle {vin}")
        visits = self._visits(vin)
        v.setdefault("vehicle", _vin_text(vin))
        return {"vehicle": v, "visits": [_visit_brief(x) for x in visits],
                "code_timeline": _code_timeline(visits), "mode06_timeline": _m06_timeline(visits),
                "module_timeline": _module_timeline(visits),
                "open_visit": self.visit["id"] if self.visit and self.visit["vin"] == vin else None}

    def get_visit(self, vin, vid):
        p = os.path.join(self._vdir(vin), "visits", os.path.basename(vid) + ".json")
        v = _read_json(p)
        if v is None:
            raise ValueError("Visit not found")
        return v

    # ---------- printable report ----------
    def report_html(self, vin, vid):
        veh = _read_json(self._vehicle_path(vin), {}) or {}
        v = self.get_visit(vin, vid)
        e = html.escape
        out = [f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>Vehicle report {e(veh.get('name') or vin)} {e(v['started'][:10])}</title>
<style>
 body {{ font: 13px/1.45 "Segoe UI", Arial, sans-serif; color:#111; max-width:820px; margin:24px auto; padding:0 16px; }}
 h1 {{ font-size:20px; margin:0 0 2px; }} h2 {{ font-size:14px; margin:18px 0 6px; border-bottom:1px solid #999; padding-bottom:2px; }}
 table {{ width:100%; border-collapse:collapse; }} td, th {{ text-align:left; padding:3px 6px; border-bottom:1px solid #ddd; vertical-align:top; }}
 th {{ color:#555; font-weight:600; font-size:12px; }} .mono {{ font-family:Consolas, monospace; }}
 .num {{ text-align:right; font-family:Consolas, monospace; }} .bad {{ color:#b00020; font-weight:600; }}
 .dim {{ color:#666; }} .tag {{ font-size:11px; padding:0 5px; border:1px solid #999; border-radius:3px; }}
 .notes {{ white-space:pre-wrap; border:1px solid #ccc; padding:8px; min-height:30px; }}
 @media print {{ .noprint {{ display:none; }} body {{ margin:0; }} }}
</style></head><body>
<p class="noprint"><button onclick="window.print()">Print / save as PDF</button></p>
<h1>Vehicle report</h1>
<div class="dim">Vader-scan · visit {e(v['started'].replace('T', ' '))}{' – ' + e(v['ended'][11:16]) if v.get('ended') else ''}</div>
<h2>Vehicle</h2><table>
<tr><th style="width:160px">Name</th><td>{e(veh.get('name') or '-')}</td></tr>
<tr><th>VIN</th><td class="mono">{e(vin)}</td></tr>
<tr><th>Vehicle (from VIN)</th><td>{e(veh.get('vehicle') or _vin_text(vin) or '-')}</td></tr>
<tr><th>Protocol</th><td>{e(v.get('protocol', ''))}</td></tr>"""]
        for ecu, ids in (v.get("calibration_ids") or {}).items():
            nm = (v.get("ecu_names") or {}).get(ecu, "")
            out.append(f"<tr><th>ECU {e(ecu)}</th><td>{e(nm)} <span class='dim mono'>{e(', '.join(ids))}</span></td></tr>")
        out.append("</table>")

        out.append("<h2>Engine / emissions codes</h2>")
        codes = (v.get("codes") or {}).get("data")
        if codes:
            rows = []
            for ecu, kinds in codes.get("ecus", {}).items():
                mil = codes.get("mil", {}).get(ecu)
                for kind in ("stored", "pending", "permanent"):
                    for c in kinds.get(kind, []):
                        rows.append(f"<tr><td class='mono'>{e(c['code'])}</td><td><span class='tag'>{kind}</span></td>"
                                    f"<td>{e(c['text'])}</td><td class='dim'>ECU {e(ecu)}</td></tr>")
                rows.append(f"<tr><td colspan=4 class='dim'>ECU {e(ecu)}: check-engine light "
                            f"{'<span class=bad>ON</span>' if mil else 'off'}</td></tr>")
            out.append("<table>" + "".join(rows) + "</table>")
            out.append(f"<div class='dim'>read {e(v['codes']['at'].replace('T', ' '))}</div>")
        else:
            out.append("<div class='dim'>Not read during this visit.</div>")
        for ev in v.get("events", []):
            out.append(f"<div><b>{e(ev['what'])}</b> <span class='dim'>{e(ev['at'].replace('T', ' '))}</span></div>")

        fr = (v.get("freeze") or {}).get("data")
        if fr:
            out.append("<h2>Freeze frame</h2>")
            for ecu, f in fr.items():
                out.append(f"<div>ECU {e(ecu)} — stored by <b class='mono'>{e(f['cause'])}</b></div><table>")
                out += [f"<tr><td>{e(x['name'])}</td><td class='num'>{e(str(x['value']))}</td><td class='dim'>{e(x['unit'])}</td></tr>"
                        for x in f["values"]]
                out.append("</table>")

        m6 = (v.get("mode06") or {}).get("data")
        if m6:
            out.append("<h2>On-board test results (Mode 06)</h2><table><tr><th>Monitor</th><th>Test</th>"
                       "<th class=num>Value</th><th class=num>Min</th><th class=num>Max</th><th>Unit</th><th>Result</th></tr>")
            for ecu, rows in m6.items():
                for t in rows:
                    res = "pass" if t["pass"] else "<span class=bad>OUT OF LIMIT</span>"
                    out.append(f"<tr><td>{e(t['monitor'])}</td><td class=mono>{e(t['tid'])}</td><td class=num>{t['value']}</td>"
                               f"<td class=num>{t['min']}</td><td class=num>{t['max']}</td><td class=dim>{e(t['unit'])}</td><td>{res}</td></tr>")
            out.append("</table>")

        mc = v.get("module_codes") or {}
        mi = v.get("module_ident") or {}
        if mc or mi:
            out.append("<h2>Other modules</h2>")
            for key in sorted(set(mc) | set(mi)):
                ident = {r["name"]: r["ascii"] for r in (mi.get(key) or {}).get("data", []) if r.get("ok") and r.get("name")}
                title = ident.get("System name") or ident.get("Spare part number") or ""
                out.append(f"<div style='margin-top:6px'><b>Module {e(key)}</b> {e(title)}</div>")
                if ident:
                    out.append("<div class='dim'>" + " · ".join(f"{e(k)}: {e(x)}" for k, x in ident.items()) + "</div>")
                d = (mc.get(key) or {}).get("data")
                if d:
                    faults = _fault_codes(d)
                    if faults:
                        out.append("<table>" + "".join(
                            f"<tr><td class=mono>{e(c['code'])}</td><td><span class='tag'>{e(c['kind'])}</span></td>"
                            f"<td class=dim>status {e(c['status'])}</td><td>{e(c['meaning'])}</td></tr>"
                            for c in faults) + "</table>")
                    else:
                        out.append("<div class='dim'>No faults in this module.</div>")

        out.append("<h2>Notes</h2>")
        out.append(f"<div class='notes'>{e(v.get('notes') or '')}</div>")
        if v.get("recordings"):
            out.append(f"<div class='dim' style='margin-top:8px'>Recordings: {e(', '.join(v['recordings']))}</div>")
        out.append("<p class='dim' style='margin-top:20px'>Made with Vader-scan (offline). Codes and descriptions are "
                   "as reported by the vehicle; generic code descriptions per SAE J2012.</p></body></html>")
        return "".join(out)


# ---------- history helpers ----------
def _vin_text(vin):
    try:
        import vin as vinmod
        return vinmod.describe(vin)
    except Exception:
        return ""


def _code_set(visit):
    out = set()
    codes = (visit.get("codes") or {}).get("data") or {}
    for ecu, kinds in codes.get("ecus", {}).items():
        for kind in ("stored", "pending", "permanent"):
            for c in kinds.get(kind, []):
                out.add((c["code"], kind, c["text"]))
    return out


def _visit_brief(v):
    m6 = (v.get("mode06") or {}).get("data") or {}
    fails = sum(1 for rows in m6.values() for t in rows if not t["pass"])
    mods = sum(1 for x in (v.get("module_codes") or {}).values()
               for c in _fault_codes(x.get("data")) if c["kind"] == "active")
    return {"id": v["id"], "started": v["started"], "ended": v.get("ended"),
            "codes": len(_code_set(v)), "codes_read": bool(v.get("codes")),
            "cleared": any(ev["what"] == "codes cleared" for ev in v.get("events", [])),
            "mode06_fails": fails, "mode06_read": bool(m6), "module_codes": mods,
            "notes": v.get("notes", ""), "recordings": v.get("recordings", [])}


def _code_timeline(visits):
    """Rows: each code ever seen. Columns: visits. Cell: stored/pending/permanent or blank."""
    codes, text = {}, {}
    for i, v in enumerate(visits):
        if not v.get("codes"):
            continue
        for code, kind, t in _code_set(v):
            codes.setdefault(code, {})
            codes[code].setdefault(v["id"], [])
            codes[code][v["id"]].append(kind)
            text[code] = t
    read = [v["id"] for v in visits if v.get("codes")]
    return {"visits": read, "rows": [{"code": c, "text": text[c], "cells": codes[c]} for c in sorted(codes)]}


def _m06_timeline(visits):
    rows = {}
    for v in visits:
        m6 = (v.get("mode06") or {}).get("data") or {}
        for ecu, tests in m6.items():
            for t in tests:
                k = f"{t['monitor']} / {t['tid']}"
                r = rows.setdefault(k, {"test": k, "unit": t["unit"], "min": t["min"], "max": t["max"], "cells": {}})
                r["cells"][v["id"]] = {"value": t["value"], "pass": t["pass"]}
    read = [v["id"] for v in visits if v.get("mode06")]
    return {"visits": read, "rows": sorted(rows.values(), key=lambda r: r["test"])}


def _module_timeline(visits):
    rows = {}
    for v in visits:
        for key, x in (v.get("module_codes") or {}).items():
            for c in _fault_codes(x.get("data")):
                r = rows.setdefault((key, c["code"]), {"module": key, "code": c["code"], "cells": {}})
                r["cells"][v["id"]] = f'{c["status"]} {c["kind"]}'
    read = [v["id"] for v in visits if v.get("module_codes")]
    return {"visits": read, "rows": sorted(rows.values(), key=lambda r: (r["module"], r["code"]))}
