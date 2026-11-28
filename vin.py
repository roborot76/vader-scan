"""
Vader-scan - vin.py
What a VIN says without looking anything up:
  characters 1-3   WMI - who made it (world manufacturer identifier)
  character 10     model year (letters and digits in a 30-year cycle)
  character 7      in North America: a letter means the 2010-2039 cycle, a digit 1980-2009
"""

from datetime import date

YEAR_CODES = "ABCDEFGHJKLMNPRSTVWXY123456789"     # no I, O, Q, U, Z, 0

# Common makers (first 3 characters, or first 2 when the third varies)
WMI = {
    "WVW": "Volkswagen", "WVG": "Volkswagen (SUV)", "WV1": "Volkswagen Commercial",
    "WV2": "Volkswagen (van)", "1VW": "Volkswagen (USA)", "3VW": "Volkswagen (Mexico)",
    "WAU": "Audi", "WA1": "Audi (SUV)", "TRU": "Audi (Hungary)",
    "W1Y": "Mercedes-Benz van (Sprinter)", "W1V": "Mercedes-Benz van", "W1N": "Mercedes-Benz SUV",
    "W1K": "Mercedes-Benz", "WDB": "Mercedes-Benz", "WDD": "Mercedes-Benz", "WD3": "Mercedes-Benz (Sprinter)",
    "WD4": "Mercedes-Benz (van)", "8BR": "Mercedes-Benz (van)", "4JG": "Mercedes-Benz (USA)",
    "WBA": "BMW", "WBS": "BMW M", "5UX": "BMW (USA)", "WMW": "MINI",
    "JHM": "Honda (Japan)", "1HG": "Honda (USA)", "2HG": "Honda (Canada)", "5J6": "Honda (USA, SUV)",
    "5FN": "Honda (USA, SUV/van)", "19X": "Honda (USA)", "2HK": "Honda (Canada, SUV)",
    "JHL": "Honda (Japan, SUV)", "19U": "Acura (USA)", "JH4": "Acura",
    "JT": "Toyota (Japan)", "4T": "Toyota (USA)", "5T": "Toyota (USA, truck)", "2T": "Toyota (Canada)",
    "JTH": "Lexus", "2T2": "Lexus (Canada)",
    "1FA": "Ford", "1FT": "Ford (truck)", "1FM": "Ford (SUV)", "1FD": "Ford (truck/van)",
    "3FA": "Ford (Mexico)", "1G1": "Chevrolet", "1GC": "Chevrolet (truck)", "1GN": "Chevrolet (SUV)",
    "3GC": "Chevrolet (Mexico)", "1GT": "GMC (truck)", "1GK": "GMC (SUV)", "2G1": "Chevrolet (Canada)",
    "1C4": "Chrysler / Jeep / Dodge", "1C6": "Ram", "3C6": "Ram (Mexico)", "2C3": "Chrysler / Dodge (Canada)",
    "1N4": "Nissan (USA)", "1N6": "Nissan (truck)", "JN1": "Nissan (Japan)", "5N1": "Nissan (USA, SUV)",
    "KM8": "Hyundai", "5NP": "Hyundai (USA)", "KNA": "Kia", "KND": "Kia (SUV)", "5XY": "Kia (USA)",
    "JF1": "Subaru", "JF2": "Subaru (SUV)", "4S3": "Subaru (USA)", "4S4": "Subaru (USA, SUV)",
    "JM1": "Mazda", "JM3": "Mazda (SUV)", "3MZ": "Mazda (Mexico)",
    "5YJ": "Tesla", "7SA": "Tesla", "LRW": "Tesla (China)", "YV1": "Volvo", "YV4": "Volvo (SUV)",
    "ZFA": "Fiat", "SAL": "Land Rover", "SAJ": "Jaguar",
}


def maker(vin):
    v = (vin or "").upper()
    return WMI.get(v[:3]) or WMI.get(v[:2]) or ""


def model_year(vin):
    """Model year, or None. Picks the 30-year cycle that isn't in the future."""
    v = (vin or "").upper()
    if len(v) != 17 or v[9] not in YEAR_CODES:
        return None
    base = 1980 + YEAR_CODES.index(v[9])
    newest = date.today().year + 1
    if v[6].isalpha() and v[0] in "12345":          # North American rule for character 7
        base += 30
    while base + 30 <= newest:
        base += 30
    return base


def describe(vin):
    y, m = model_year(vin), maker(vin)
    return " ".join(x for x in (str(y) if y else "", m) if x)
