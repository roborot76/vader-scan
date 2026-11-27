"""
Vader-scan - dtc_codes.py
Descriptions for generic (SAE) trouble codes.

Codes with 0 as the second character (P0xxx, P2xxx, U0xxx ...) are generic:
same meaning on every vehicle. Codes with 1 or 3 (P1xxx, P3xxx ...) are
manufacturer-specific and need the maker's documentation.

The built-in list covers common generic codes. To add your own, put lines
in dtc_codes_extra.csv next to this file:   P0420,Catalyst efficiency below threshold B1
Lines in that file win over the built-in list.
"""

import csv
import os

BUILT_IN = {
    "P0100": "Mass or volume air flow circuit",
    "P0101": "Mass or volume air flow circuit range/performance",
    "P0102": "Mass or volume air flow circuit low",
    "P0103": "Mass or volume air flow circuit high",
    "P0105": "Manifold absolute pressure / barometric pressure circuit",
    "P0106": "MAP / barometric pressure circuit range/performance",
    "P0110": "Intake air temperature circuit",
    "P0115": "Engine coolant temperature circuit",
    "P0116": "Engine coolant temperature circuit range/performance",
    "P0117": "Engine coolant temperature circuit low",
    "P0118": "Engine coolant temperature circuit high",
    "P0120": "Throttle/pedal position sensor A circuit",
    "P0128": "Coolant thermostat (coolant temp below regulating temperature)",
    "P0130": "O2 sensor circuit bank 1 sensor 1",
    "P0171": "System too lean bank 1",
    "P0172": "System too rich bank 1",
    "P0174": "System too lean bank 2",
    "P0175": "System too rich bank 2",
    "P0190": "Fuel rail pressure sensor circuit",
    "P0191": "Fuel rail pressure sensor circuit range/performance",
    "P0200": "Injector circuit",
    "P0201": "Injector circuit cylinder 1",
    "P0202": "Injector circuit cylinder 2",
    "P0203": "Injector circuit cylinder 3",
    "P0204": "Injector circuit cylinder 4",
    "P0205": "Injector circuit cylinder 5",
    "P0206": "Injector circuit cylinder 6",
    "P0234": "Turbocharger/supercharger overboost condition",
    "P0299": "Turbocharger/supercharger underboost",
    "P0300": "Random/multiple cylinder misfire detected",
    "P0301": "Cylinder 1 misfire detected",
    "P0302": "Cylinder 2 misfire detected",
    "P0303": "Cylinder 3 misfire detected",
    "P0304": "Cylinder 4 misfire detected",
    "P0305": "Cylinder 5 misfire detected",
    "P0306": "Cylinder 6 misfire detected",
    "P0325": "Knock sensor 1 circuit bank 1",
    "P0335": "Crankshaft position sensor A circuit",
    "P0340": "Camshaft position sensor A circuit bank 1",
    "P0380": "Glow plug/heater circuit A",
    "P0400": "Exhaust gas recirculation flow",
    "P0401": "Exhaust gas recirculation flow insufficient",
    "P0402": "Exhaust gas recirculation flow excessive",
    "P0420": "Catalyst system efficiency below threshold bank 1",
    "P0430": "Catalyst system efficiency below threshold bank 2",
    "P0440": "Evaporative emission system",
    "P0442": "Evaporative emission system leak detected (small leak)",
    "P0455": "Evaporative emission system leak detected (large leak)",
    "P0456": "Evaporative emission system leak detected (very small leak)",
    "P0500": "Vehicle speed sensor A",
    "P0506": "Idle control system RPM lower than expected",
    "P0507": "Idle control system RPM higher than expected",
    "P0562": "System voltage low",
    "P0563": "System voltage high",
    "P0600": "Serial communication link",
    "P0601": "Internal control module memory checksum error",
    "P0602": "Control module programming error",
    "P0603": "Internal control module keep alive memory (KAM) error",
    "P0604": "Internal control module RAM error",
    "P0605": "Internal control module ROM error",
    "P0606": "Control module processor",
    "P0700": "Transmission control system (MIL request)",
    "P0715": "Input/turbine speed sensor A circuit",
    "P0720": "Output speed sensor circuit",
    "P0730": "Incorrect gear ratio",
    "P0741": "Torque converter clutch circuit performance/stuck off",
    "P2002": "Diesel particulate filter efficiency below threshold bank 1",
    "P2032": "Exhaust gas temperature sensor circuit low bank 1 sensor 2",
    "P2033": "Exhaust gas temperature sensor circuit high bank 1 sensor 2",
    "P2BAD": "NOx exceedence - root cause unknown",
    "P20EE": "SCR NOx catalyst efficiency below threshold bank 1",
    "P203F": "Reductant level too low",
    "P2047": "Reductant injector circuit/open bank 1 unit 1",
    "P2200": "NOx sensor circuit bank 1",
    "P2201": "NOx sensor circuit range/performance bank 1",
    "P2453": "Diesel particulate filter differential pressure sensor circuit range/performance",
    "P2463": "Diesel particulate filter restriction - soot accumulation",
    "U0001": "High speed CAN communication bus",
    "U0073": "Control module communication bus A off",
    "U0100": "Lost communication with ECM/PCM A",
    "U0101": "Lost communication with TCM",
    "U0121": "Lost communication with anti-lock brake system (ABS) control module",
    "U0140": "Lost communication with body control module",
    "U0155": "Lost communication with instrument panel cluster (IPC) control module",
}


def _load_extra():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dtc_codes_extra.csv")
    extra = {}
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.reader(f):
                if len(row) >= 2 and row[0].strip():
                    extra[row[0].strip().upper()] = row[1].strip()
    return extra


def describe(code):
    extra = _load_extra()
    if code in extra:
        return extra[code]
    if code in BUILT_IN:
        return BUILT_IN[code]
    if len(code) == 5 and code[1] in "13":
        return "Manufacturer-specific code (not in list - add to dtc_codes_extra.csv)"
    return "Generic code not in list (add to dtc_codes_extra.csv)"
