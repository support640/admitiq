#!/usr/bin/env python3
"""
Generate synthetic SNF/ALF referral PDF packets (facility-tuneable)

Usage:
  python gen_referral_pdfs.py --config facility.json --n 200 --out out_packets --seed 42

Outputs:
  out_packets/
    packets/
      packet_001.pdf ... packet_200.pdf
    referrals.jsonl           (same data used to render PDFs)
    summary.json              (counts + top decline reasons)

Notes:
- No PHI: all data is synthetic.
- Facility config is your structure:
    {
      "facility_id": "...",
      "facility_name": "...",
      "address": "...",
      "capabilities": {...},
      "geo": {...},
      "financial": {...}
    }
"""

from __future__ import annotations

import argparse
import json
import os
import random
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Dict, List, Tuple

# ReportLab
from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
    PageBreak,
)

# ---------------------------
# Helpers
# ---------------------------

def ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)

def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))

def pick_weighted(rng: random.Random, items: List[Tuple[str, float]]) -> str:
    total = sum(w for _, w in items)
    r = rng.random() * total
    acc = 0.0
    for v, w in items:
        acc += w
        if r <= acc:
            return v
    return items[-1][0]

def dob_from_age(rng: random.Random, age: int) -> str:
    today = date.today()
    year = today.year - age
    month = rng.randint(1, 12)
    day = rng.randint(1, 28)
    return date(year, month, day).isoformat()

# ---------------------------
# Facility config normalization (minimal, non-crashy)
# ---------------------------

DEFAULT_FACILITY: Dict[str, Any] = {
    "facility_id": "unknown_facility",
    "facility_name": "Unknown Facility",
    "address": "",
    "capabilities": {
        "max_oxygen_lpm_nc": 5.0,
        "allowed_oxygen_delivery_methods": ["nasal_cannula"],
        "allow_cpap": False,
        "allow_bipap": False,
        "allow_trach": False,
        # optional keys your app may start using
        "allow_vent": False,
        "allow_high_flow": False,
        "allow_iv_abx": False,
        "allow_picc": False,
        "allow_wound_vac": False,
        "allow_tube_feeds": True,
        "ng_allowed": False,
        "max_assist_level": "2_assist",
        "max_behavior_level": "mild",
        "isolation_allowed": ["contact", "droplet"],
    },
    "geo": {"max_miles": 25.0, "allow_family_override": False},
    "financial": {"high_cost_threshold_monthly_usd": 3500.0},
}

METHOD_ALIASES = {
    "nc": "nasal_cannula",
    "nasal-cannula": "nasal_cannula",
    "nasal cannula": "nasal_cannula",
    "n/c": "nasal_cannula",
    "high flow": "high_flow",
    "highflow": "high_flow",
    "hf": "high_flow",
    "trach collar": "trach_collar",
    "trach-collar": "trach_collar",
}

def deep_merge(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out

def normalize_facility(raw: Dict[str, Any]) -> Dict[str, Any]:
    cfg = json.loads(json.dumps(DEFAULT_FACILITY))  # deep copy
    if isinstance(raw, dict):
        cfg = deep_merge(cfg, raw)

    # Normalize method names
    methods = cfg["capabilities"].get("allowed_oxygen_delivery_methods", [])
    if isinstance(methods, str):
        methods = [methods]
    norm_methods: List[str] = []
    if isinstance(methods, list):
        for m in methods:
            if not isinstance(m, str):
                continue
            s = m.strip().lower().replace("-", "_")
            s = METHOD_ALIASES.get(s, s)
            norm_methods.append(s)
    # de-dupe
    seen = set()
    dedup = []
    for m in norm_methods:
        if m not in seen:
            dedup.append(m)
            seen.add(m)
    cfg["capabilities"]["allowed_oxygen_delivery_methods"] = dedup or ["nasal_cannula"]

    # Derive allow_high_flow / allow_vent if not explicit
    if "allow_high_flow" not in cfg["capabilities"]:
        cfg["capabilities"]["allow_high_flow"] = "high_flow" in cfg["capabilities"]["allowed_oxygen_delivery_methods"]

    return cfg

# ---------------------------
# Synthetic data generation
# ---------------------------

ASSIST_LEVEL_ORDER = {
    "independent": 0,
    "supervision": 1,
    "1_assist": 2,
    "2_assist": 3,
    "mechanical_lift": 4,
}
BEHAVIOR_LEVEL_ORDER = {
    "none": 0,
    "mild": 1,
    "moderate": 2,
    "one_to_one": 3,
}

FIRST_NAMES = [
    "James","Mary","John","Patricia","Robert","Jennifer","Michael","Linda","William","Elizabeth",
    "David","Barbara","Richard","Susan","Joseph","Jessica","Thomas","Sarah","Charles","Karen",
    "Daniel","Nancy","Matthew","Lisa","Anthony","Betty","Mark","Dorothy","Donald","Sandra"
]
LAST_NAMES = [
    "Smith","Johnson","Williams","Brown","Jones","Garcia","Miller","Davis","Rodriguez","Martinez",
    "Hernandez","Lopez","Gonzalez","Wilson","Anderson","Thomas","Taylor","Moore","Jackson","Martin"
]
CITIES = [("Fullerton","CA"), ("Anaheim","CA"), ("Brea","CA"), ("Garden Grove","CA"), ("Santa Ana","CA")]

ARCHETYPES = [
    ("hip_fracture_rehab", 1.2),
    ("knee_replacement_rehab", 0.9),
    ("chf_exacerbation", 1.1),
    ("copd_exacerbation", 1.1),
    ("stroke_dysphagia", 0.9),
    ("uti_delirium", 0.8),
    ("dementia_wandering", 0.7),
    ("complex_wounds", 0.7),
    ("esrd_dialysis", 0.5),
    ("cancer_on_chemo", 0.4),
]

MED_TEMPLATES_COMMON = [
    ("Acetaminophen", "650 mg", "PO", "q6h PRN", False),
    ("Atorvastatin", "40 mg", "PO", "qHS", False),
    ("Lisinopril", "10 mg", "PO", "daily", False),
    ("Metoprolol tartrate", "25 mg", "PO", "BID", False),
    ("Furosemide", "20 mg", "PO", "daily", False),
    ("Pantoprazole", "40 mg", "PO", "daily", False),
    ("Senna-docusate", "1 tab", "PO", "BID", False),
    ("Polyethylene glycol", "17 g", "PO", "daily", False),
    ("Gabapentin", "300 mg", "PO", "TID", False),
    ("Melatonin", "3 mg", "PO", "qHS", False),
    ("Ondansetron", "4 mg", "PO", "q6h PRN", False),
]

MED_TEMPLATES_BY_ARCHETYPE = {
    "hip_fracture_rehab": [
        ("Oxycodone", "5 mg", "PO", "q6h PRN", False),
        ("Enoxaparin", "40 mg", "SC", "daily", False),
        ("Calcium carbonate", "500 mg", "PO", "BID", False),
    ],
    "knee_replacement_rehab": [
        ("Celecoxib", "100 mg", "PO", "BID", False),
        ("Enoxaparin", "40 mg", "SC", "daily", False),
        ("Oxycodone", "5 mg", "PO", "q6h PRN", False),
    ],
    "chf_exacerbation": [
        ("Spironolactone", "25 mg", "PO", "daily", False),
        ("Sacubitril/valsartan", "24/26 mg", "PO", "BID", False),
    ],
    "copd_exacerbation": [
        ("Albuterol", "2 puffs", "INH", "q4h PRN", False),
        ("Tiotropium", "1 puff", "INH", "daily", False),
        ("Prednisone", "40 mg", "PO", "daily x5d", False),
    ],
    "stroke_dysphagia": [
        ("Aspirin", "81 mg", "PO", "daily", False),
        ("Clopidogrel", "75 mg", "PO", "daily", False),
    ],
    "uti_delirium": [
        ("Ceftriaxone", "1 g", "IV", "daily", False),
    ],
    "dementia_wandering": [
        ("Donepezil", "10 mg", "PO", "qHS", False),
    ],
    "complex_wounds": [
        ("Vancomycin", "1 g", "IV", "q12h", False),
        ("Cefazolin", "1 g", "IV", "q8h", False),
    ],
    "esrd_dialysis": [
        ("Sevelamer", "800 mg", "PO", "TID with meals", False),
        ("Epoetin alfa", "10000 units", "IV", "3x/week", True),
    ],
    "cancer_on_chemo": [
        ("Pembrolizumab", "200 mg", "IV", "q3 weeks", True),
        ("Dexamethasone", "4 mg", "PO", "BID", False),
        ("Ondansetron", "8 mg", "PO", "q8h PRN", False),
    ],
}

ANTICOAGULANT_TEMPLATES = [
    ("Apixaban", "5 mg", "PO", "BID", False),
    ("Warfarin", "5 mg", "PO", "daily", False),
    ("Enoxaparin", "40 mg", "SC", "daily", False),
]
INSULIN_TEMPLATES = [
    ("Insulin glargine", "20 units", "SC", "qHS", False),
    ("Insulin lispro", "5 units", "SC", "TID AC", False),
]
ANTIPSYCHOTIC_TEMPLATES = [
    ("Quetiapine", "25 mg", "PO", "qHS", False),
    ("Haloperidol", "0.5 mg", "PO", "BID", False),
]
EDGE_HIGH_COST_TEMPLATES = [
    ("Daptomycin", "500 mg", "IV", "daily", True),
    ("Linezolid", "600 mg", "PO", "BID", True),
]

def _pick_from(rng: random.Random, items: List[Tuple[str, str, str, str, bool]]) -> Tuple[str, str, str, str, bool]:
    return items[rng.randrange(len(items))]

def gen_medications(
    rng: random.Random,
    archetype: str,
    med_flags: Dict[str, Any],
    edge: bool,
) -> List[Dict[str, Any]]:
    meds: List[Dict[str, Any]] = []
    seen: set[str] = set()

    def add_med(template: Tuple[str, str, str, str, bool]) -> None:
        name, dose, route, frequency, high_cost = template
        key = name.strip().lower()
        if not key or key in seen:
            return
        meds.append(
            {
                "name": name,
                "dose": dose,
                "route": route,
                "frequency": frequency,
                "high_cost": bool(high_cost),
            }
        )
        seen.add(key)

    # Archetype-specific meds first
    specific = list(MED_TEMPLATES_BY_ARCHETYPE.get(archetype, []))
    if archetype == "cancer_on_chemo" and not med_flags.get("chemotherapy"):
        specific = [t for t in specific if not t[4]]
    rng.shuffle(specific)
    for tmpl in specific:
        add_med(tmpl)

    # Flags -> add corresponding meds
    if med_flags.get("anticoagulant"):
        add_med(_pick_from(rng, ANTICOAGULANT_TEMPLATES))
    if med_flags.get("insulin"):
        add_med(_pick_from(rng, INSULIN_TEMPLATES))
    if med_flags.get("antipsychotic"):
        add_med(_pick_from(rng, ANTIPSYCHOTIC_TEMPLATES))

    # Common meds fill-out
    target = rng.randint(6, 10)
    common = list(MED_TEMPLATES_COMMON)
    rng.shuffle(common)
    for tmpl in common:
        if len(meds) >= target:
            break
        add_med(tmpl)

    # Rare high-cost edge med if none already
    if edge and not any(m["high_cost"] for m in meds) and rng.random() < 0.2:
        add_med(_pick_from(rng, EDGE_HIGH_COST_TEMPLATES))

    return meds

def gen_demographics(rng: random.Random) -> Dict[str, Any]:
    age = int(clamp(rng.gauss(74, 12), 22, 98))
    dob = dob_from_age(rng, age)
    weight = int(clamp(rng.gauss(165, 35), 90, 340))
    sex = rng.choice(["F", "M"])
    first = rng.choice(FIRST_NAMES)
    last = rng.choice(LAST_NAMES)
    city, st = rng.choice(CITIES)
    addr_num = rng.randint(100, 9999)
    street = rng.choice(["N Harbor Dr", "E Chapman Ave", "S State College Blvd", "W Orangethorpe Ave", "E Commonwealth Ave"])
    address = f"{addr_num} {street}, {city} {st}"

    # “Identifiers” (synthetic)
    mrn = f"{rng.randint(1000000, 9999999)}"
    return {
        "first_name": first,
        "last_name": last,
        "sex": sex,
        "age": age,
        "dob": dob,
        "weight_lb": weight,
        "address": address,
        "mrn": mrn,
    }

def gen_payer(rng: random.Random, age: int) -> Dict[str, str]:
    medicare_advantage = [
        "UnitedHealthcare Medicare Advantage",
        "Humana Medicare Advantage",
        "Aetna Medicare Advantage",
        "Blue Cross Blue Shield Medicare Advantage",
        "Kaiser Permanente Medicare Advantage",
        "Cigna Medicare Advantage",
        "Wellcare Medicare Advantage",
    ]
    commercial = [
        "Blue Cross Blue Shield",
        "UnitedHealthcare",
        "Aetna",
        "Cigna",
        "Humana",
        "Kaiser Permanente",
    ]
    medicaid_mco = [
        "Molina Healthcare (Medicaid)",
        "Centene / Ambetter (Medicaid)",
        "UnitedHealthcare Community Plan",
        "Aetna Better Health",
        "Anthem Medicaid",
    ]
    if age >= 65:
        primary = pick_weighted(rng, [
            ("Medicare", 0.45),
            ("Medicare Advantage", 0.40),
            ("Medicaid", 0.10),
            ("Commercial", 0.05),
        ])
    else:
        primary = pick_weighted(rng, [
            ("Medicaid", 0.55),
            ("Commercial", 0.35),
            ("Medicare", 0.05),
            ("Medicare Advantage", 0.05),
        ])
    secondary = pick_weighted(rng, [("None", 0.60), ("Medicaid", 0.25), ("Commercial", 0.15)])
    if primary == "Medicaid":
        secondary = "None"

    def resolve(label: str) -> str:
        if label == "Medicare Advantage":
            return rng.choice(medicare_advantage)
        if label == "Commercial":
            return rng.choice(commercial)
        if label == "Medicaid":
            return rng.choice(medicaid_mco)
        return label

    return {"primary": resolve(primary), "secondary": resolve(secondary)}

def diagnoses_for(archetype: str) -> Tuple[str, List[str]]:
    if archetype == "hip_fracture_rehab":
        return "Status post hip fracture repair", ["Fall risk", "HTN", "Osteoporosis"]
    if archetype == "knee_replacement_rehab":
        return "Status post total knee arthroplasty", ["OA knee", "Pain", "HTN"]
    if archetype == "chf_exacerbation":
        return "CHF exacerbation", ["CHF", "HTN", "CKD", "Atrial fibrillation"]
    if archetype == "copd_exacerbation":
        return "COPD exacerbation", ["COPD", "CHF", "HTN", "Tobacco use disorder"]
    if archetype == "stroke_dysphagia":
        return "CVA with dysphagia", ["CVA", "Dysphagia", "HTN", "Hyperlipidemia"]
    if archetype == "uti_delirium":
        return "UTI with delirium", ["UTI", "Acute encephalopathy", "Dehydration", "HTN"]
    if archetype == "dementia_wandering":
        return "Dementia with behavioral disturbance", ["Dementia", "Fall risk", "Insomnia"]
    if archetype == "complex_wounds":
        return "Complex wound care needs", ["Pressure injury", "DM2", "Poor nutrition"]
    if archetype == "esrd_dialysis":
        return "ESRD on hemodialysis", ["ESRD", "Anemia of CKD", "HTN", "DM2"]
    if archetype == "cancer_on_chemo":
        return "Cancer on active treatment", ["Malignancy", "Chemo-related fatigue", "Immunosuppression risk"]
    return "General debility", ["HTN"]

def gen_vitals(rng: random.Random, archetype: str, o2_spo2: int) -> Dict[str, Any]:
    temp = round(clamp(rng.gauss(98.6, 0.6), 96.8, 102.5), 1)
    hr = int(clamp(rng.gauss(88, 15), 55, 140))
    rr = int(clamp(rng.gauss(18, 4), 10, 34))
    sbp = int(clamp(rng.gauss(130, 20), 85, 210))
    dbp = int(clamp(rng.gauss(75, 12), 45, 120))

    if archetype in ("copd_exacerbation", "chf_exacerbation"):
        rr = int(clamp(rng.gauss(22, 5), 12, 34))
        hr = int(clamp(rng.gauss(95, 18), 60, 140))
    if archetype == "uti_delirium":
        temp = round(clamp(rng.gauss(99.6, 1.1), 97.0, 103.0), 1)

    height_in = int(clamp(rng.gauss(66, 4), 56, 78))
    return {
        "temp_f": temp,
        "hr": hr,
        "rr": rr,
        "bp": f"{sbp}/{dbp}",
        "spo2": o2_spo2,
        "height_in": height_in,
    }

def gen_labs(rng: random.Random, archetype: str) -> Dict[str, Any]:
    # CBC + CMP-ish
    wbc = round(clamp(rng.gauss(8.5, 3.0), 2.0, 22.0), 1)
    hgb = round(clamp(rng.gauss(11.8, 1.6), 7.0, 16.5), 1)
    plt = int(clamp(rng.gauss(250, 90), 70, 550))
    na = int(clamp(rng.gauss(137, 4), 124, 150))
    k = round(clamp(rng.gauss(4.1, 0.5), 2.8, 6.2), 1)
    co2 = int(clamp(rng.gauss(25, 4), 14, 36))
    bun = int(clamp(rng.gauss(22, 12), 6, 90))
    cr = round(clamp(rng.gauss(1.2, 0.7), 0.4, 7.5), 1)
    glucose = int(clamp(rng.gauss(130, 45), 60, 420))
    albumin = round(clamp(rng.gauss(3.4, 0.5), 2.0, 4.6), 1)

    if archetype == "uti_delirium":
        wbc = round(clamp(rng.gauss(12.5, 4.0), 4.0, 22.0), 1)
    if archetype == "esrd_dialysis":
        bun = int(clamp(rng.gauss(55, 18), 25, 90))
        cr = round(clamp(rng.gauss(5.5, 1.2), 3.0, 7.5), 1)
        k = round(clamp(rng.gauss(5.0, 0.6), 3.8, 6.2), 1)
    if archetype == "cancer_on_chemo":
        wbc = round(clamp(rng.gauss(4.8, 2.0), 1.5, 14.0), 1)

    return {
        "cbc": {"WBC": wbc, "Hgb": hgb, "Plt": plt},
        "cmp": {"Na": na, "K": k, "CO2": co2, "BUN": bun, "Cr": cr, "Glucose": glucose, "Albumin": albumin},
    }

def gen_o2(rng: random.Random, archetype: str, facility: Dict[str, Any], edge: bool) -> Dict[str, Any]:
    caps = facility["capabilities"]
    allowed = set(caps.get("allowed_oxygen_delivery_methods", ["nasal_cannula"]))
    max_nc = float(caps.get("max_oxygen_lpm_nc", 5.0))

    delivery = "room_air"
    lpm = 0.0
    continuous = False
    spo2 = int(clamp(rng.gauss(95, 2), 88, 100))

    if archetype in ("copd_exacerbation", "chf_exacerbation"):
        # Prefer nasal cannula if allowed
        if "nasal_cannula" in allowed:
            delivery = "nasal_cannula"
            continuous = rng.random() < 0.75
            base = rng.choice([2.0, 3.0, 4.0, 5.0])
            if edge:
                base = max_nc + rng.choice([-1.0, 0.0, 1.0, 2.0])
            lpm = float(clamp(base, 1.0, 15.0))
            spo2 = int(clamp(rng.gauss(92, 3), 85, 98))
        else:
            # If NC not allowed, keep room air but slightly lower spo2 (still synthetic)
            delivery = "room_air"
            spo2 = int(clamp(rng.gauss(93, 3), 86, 98))

        # Sometimes generate high-flow/trach even if not allowed (edge cases)
        if edge and rng.random() < 0.15:
            if rng.random() < 0.5:
                delivery = "high_flow"
                lpm = float(clamp(rng.gauss(30, 10), 20, 60))
                spo2 = int(clamp(rng.gauss(90, 4), 82, 96))
            else:
                delivery = "trach_collar"
                lpm = float(clamp(rng.gauss(10, 3), 6, 15))
                spo2 = int(clamp(rng.gauss(91, 4), 82, 96))

    return {"delivery": delivery, "lpm": lpm, "continuous": continuous, "spo2": spo2}

def gen_therapy(rng: random.Random, archetype: str) -> Dict[str, Any]:
    # 0 none, 1 low, 2 moderate, 3 high
    if archetype in ("hip_fracture_rehab", "knee_replacement_rehab"):
        return {"PT": rng.choice([2, 3]), "OT": rng.choice([1, 2]), "ST": 0}
    if archetype == "stroke_dysphagia":
        return {"PT": rng.choice([1, 2]), "OT": rng.choice([1, 2]), "ST": rng.choice([2, 3])}
    if archetype in ("chf_exacerbation", "copd_exacerbation"):
        return {"PT": rng.choice([1, 2]), "OT": rng.choice([1, 2]), "ST": rng.choice([0, 1])}
    if archetype == "dementia_wandering":
        return {"PT": rng.choice([0, 1, 2]), "OT": rng.choice([0, 1, 2]), "ST": rng.choice([0, 1])}
    return {"PT": rng.choice([0, 1, 2]), "OT": rng.choice([0, 1, 2]), "ST": rng.choice([0, 1, 2])}

def gen_therapy_details(rng: random.Random, therapy: Dict[str, int]) -> Dict[str, Any]:
    def participation_for(level: int) -> str:
        if level == 0:
            return "not participating"
        if level == 1:
            return rng.choice(["limited", "fair"])
        if level == 2:
            return rng.choice(["good", "fair"])
        return rng.choice(["good", "excellent"])

    def function_level_for(level: int) -> str:
        return ["none", "low", "moderate", "high"][level]

    return {
        "pt_function_level": function_level_for(therapy["PT"]),
        "pt_participation": participation_for(therapy["PT"]),
        "ot_function_level": function_level_for(therapy["OT"]),
        "ot_participation": participation_for(therapy["OT"]),
        "st_function_level": function_level_for(therapy["ST"]),
        "st_participation": participation_for(therapy["ST"]),
    }

def gen_function(rng: random.Random, archetype: str, facility: Dict[str, Any], edge: bool) -> Dict[str, Any]:
    caps = facility["capabilities"]
    max_assist = caps.get("max_assist_level", "2_assist")
    max_beh = caps.get("max_behavior_level", "mild")

    if archetype in ("hip_fracture_rehab", "knee_replacement_rehab"):
        amb = int(clamp(rng.gauss(60, 40), 0, 220))
    elif archetype in ("chf_exacerbation", "copd_exacerbation"):
        amb = int(clamp(rng.gauss(40, 35), 0, 180))
    elif archetype == "stroke_dysphagia":
        amb = int(clamp(rng.gauss(30, 30), 0, 160))
    elif archetype == "dementia_wandering":
        amb = int(clamp(rng.gauss(80, 60), 0, 280))
    else:
        amb = int(clamp(rng.gauss(50, 45), 0, 220))

    if edge:
        max_num = ASSIST_LEVEL_ORDER.get(max_assist, 3)
        assist_num = int(clamp(max_num + rng.choice([-1, 0, 1]), 0, 4))
        assist = [k for k, v in ASSIST_LEVEL_ORDER.items() if v == assist_num][0]
    else:
        assist = pick_weighted(rng, [
            ("independent", 0.10),
            ("supervision", 0.15),
            ("1_assist", 0.35),
            ("2_assist", 0.30),
            ("mechanical_lift", 0.10),
        ])

    if archetype == "uti_delirium":
        cognition = pick_weighted(rng, [("Delirium/Fluctuating", 0.60), ("A&O x2", 0.25), ("A&O x3", 0.15)])
    elif archetype == "dementia_wandering":
        cognition = pick_weighted(rng, [("A&O x1", 0.35), ("A&O x2", 0.35), ("Not oriented", 0.20), ("A&O x3", 0.10)])
    elif archetype == "stroke_dysphagia":
        cognition = pick_weighted(rng, [("A&O x2", 0.35), ("A&O x3", 0.45), ("A&O x4", 0.20)])
    else:
        cognition = pick_weighted(rng, [("A&O x4", 0.30), ("A&O x3", 0.45), ("A&O x2", 0.20), ("A&O x1", 0.05)])

    fall_risk = rng.random() < (0.65 if archetype in ("hip_fracture_rehab", "uti_delirium", "dementia_wandering") else 0.35)
    hx_falls = bool(fall_risk and rng.random() < 0.55)
    falls_last_3_months = rng.randint(1, 3) if hx_falls else 0
    fall_injury = bool(hx_falls and rng.random() < 0.35)
    injury_desc = rng.choice(["contusion", "laceration", "sprain"]) if fall_injury else "none"
    assistive_device = pick_weighted(rng, [
        ("none", 0.25),
        ("cane", 0.20),
        ("walker", 0.35),
        ("wheelchair", 0.20),
    ])

    if archetype == "dementia_wandering":
        behavior = pick_weighted(rng, [("mild", 0.40), ("moderate", 0.35), ("one_to_one", 0.15), ("none", 0.10)])
    else:
        behavior = pick_weighted(rng, [("none", 0.70), ("mild", 0.20), ("moderate", 0.08), ("one_to_one", 0.02)])

    if edge and rng.random() < 0.50:
        max_num = BEHAVIOR_LEVEL_ORDER.get(max_beh, 1)
        beh_num = int(clamp(max_num + rng.choice([-1, 0, 1]), 0, 3))
        behavior = [k for k, v in BEHAVIOR_LEVEL_ORDER.items() if v == beh_num][0]

    return {
        "ambulation_ft": amb,
        "assist_level": assist,
        "cognition": cognition,
        "behavior_level": behavior,
        "fall_risk": bool(fall_risk),
        "history_of_falls": hx_falls,
        "falls_last_3_months": falls_last_3_months,
        "fall_injury": fall_injury,
        "fall_injury_details": injury_desc,
        "assistive_device": assistive_device,
    }

def gen_diet(rng: random.Random, archetype: str) -> Dict[str, Any]:
    if archetype == "stroke_dysphagia":
        texture = pick_weighted(rng, [("Pureed", 0.35), ("Mechanical Soft", 0.35), ("Soft", 0.20), ("NPO", 0.10)])
        assist = pick_weighted(rng, [("1:1 Assist", 0.35), ("Total Assist", 0.25), ("Setup", 0.25), ("Independent", 0.15)])
    elif archetype in ("uti_delirium", "dementia_wandering"):
        texture = pick_weighted(rng, [("Regular", 0.50), ("Soft", 0.25), ("Mechanical Soft", 0.20), ("Pureed", 0.05)])
        assist = pick_weighted(rng, [("Setup", 0.35), ("1:1 Assist", 0.25), ("Independent", 0.25), ("Total Assist", 0.15)])
    else:
        texture = pick_weighted(rng, [("Regular", 0.65), ("Soft", 0.20), ("Mechanical Soft", 0.10), ("Pureed", 0.05)])
        assist = pick_weighted(rng, [("Independent", 0.45), ("Setup", 0.35), ("1:1 Assist", 0.15), ("Total Assist", 0.05)])
    return {"diet_texture": texture, "feeding_assistance": assist}

def gen_lines_tubes_meds(rng: random.Random, archetype: str, facility: Dict[str, Any], edge: bool) -> Dict[str, Any]:
    picc = False
    iv_abx = False
    wound_vac = False
    gastric_tube = "none"  # none/PEG/NG/OG
    dialysis = (archetype == "esrd_dialysis")

    if archetype == "complex_wounds":
        wound_vac = rng.random() < (0.35 if not edge else 0.55)
    if archetype == "stroke_dysphagia":
        if rng.random() < 0.35:
            gastric_tube = "PEG"
        elif rng.random() < 0.25:
            gastric_tube = "NG"
        elif rng.random() < 0.08:
            gastric_tube = "OG"
    if archetype == "uti_delirium":
        if rng.random() < 0.25:
            picc = True
            iv_abx = True

    # Edge stressors
    if edge:
        if rng.random() < 0.30:
            picc = True
            iv_abx = True
        if rng.random() < 0.20:
            wound_vac = True
        if rng.random() < 0.12:
            gastric_tube = "NG"

    # Med flags
    cancer = (archetype == "cancer_on_chemo")
    chemo = bool(cancer and rng.random() < 0.75)
    radiation = bool(cancer and rng.random() < 0.35)
    antipsychotic = bool(rng.random() < (0.25 if archetype == "dementia_wandering" else 0.08))
    anticoagulant = bool(rng.random() < 0.35)
    insulin = bool(rng.random() < 0.22)

    med_flags = {
        "anticoagulant": anticoagulant,
        "insulin": insulin,
        "antipsychotic": antipsychotic,
        "cancer": cancer,
        "chemotherapy": chemo,
        "radiation": radiation,
    }
    medications = gen_medications(rng, archetype, med_flags, edge)
    for med in medications:
        if med.get("route") == "IV":
            med["duration_days"] = rng.choice([3, 5, 7, 10, 14])
        if med.get("high_cost"):
            med["monthly_cost_usd"] = round(rng.uniform(3600, 12000), 2)
    med_names = " ".join(m["name"].lower() for m in medications)
    med_flags["anticoagulant"] = any(
        k in med_names for k in ("apixaban", "warfarin", "enoxaparin", "heparin", "rivaroxaban")
    )
    med_flags["insulin"] = "insulin" in med_names
    med_flags["antipsychotic"] = any(
        k in med_names for k in ("quetiapine", "haloperidol", "risperidone", "olanzapine")
    )
    high_cost = any(m["high_cost"] for m in medications)

    dialysis_details = {
        "requires_dialysis": bool(dialysis),
        "route": rng.choice(["HD", "PD"]) if dialysis else "none",
        "frequency": rng.choice(["3x/week", "MWF", "TTS"]) if dialysis else "none",
    }
    wound_details = {
        "active_wounds": bool(wound_vac or rng.random() < 0.20),
        "pressure_ulcers": bool(wound_vac or rng.random() < 0.15),
        "pressure_ulcer_stages": rng.sample(["stage_1", "stage_2", "stage_3", "stage_4"], k=1) if wound_vac else [],
        "lal_recommendation": bool(wound_vac or rng.random() < 0.20),
        "notes": "wound vac in place" if wound_vac else "none",
    }
    return {
        "lines_tubes": {
            "picc": bool(picc),
            "iv_abx": bool(iv_abx),
            "wound_vac": bool(wound_vac),
            "gastric_tube": gastric_tube,
            "dialysis": bool(dialysis),
        },
        "dialysis_details": dialysis_details,
        "wound_management": wound_details,
        "med_flags": {
            **med_flags,
            "high_cost_med_flag": bool(high_cost),
        },
        "medications": medications,
    }

def gen_medicare_qualifying_stay(rng: random.Random, archetype: str) -> Dict[str, Any]:
    qualifying = rng.random() < 0.85
    midnights = rng.choice([2, 3, 4, 5]) if qualifying else rng.choice([0, 1, 2])
    return {
        "qualifying_stay": qualifying,
        "inpatient_midnights": midnights,
        "notes": "Meets 3-midnight rule" if qualifying and midnights >= 3 else "May not meet 3-midnight rule",
    }

def gen_mental_status(rng: random.Random, archetype: str) -> str:
    if archetype in ("uti_delirium", "dementia_wandering"):
        return rng.choice(["confused", "delirious", "disoriented"])
    if archetype == "stroke_dysphagia":
        return rng.choice(["alert", "mildly confused"])
    return rng.choice(["alert and oriented", "alert", "oriented"])

def gen_decision_making(rng: random.Random, cognition: str) -> Dict[str, Any]:
    capacity = "impaired" if cognition in ("Delirium/Fluctuating", "Not oriented", "A&O x1") else "intact"
    dpoa_present = rng.random() < (0.45 if capacity == "impaired" else 0.20)
    decision_maker = rng.choice(["patient", "spouse", "adult_child", "guardian"])
    if capacity == "intact":
        decision_maker = "patient"
    return {
        "capacity": capacity,
        "dpoa_present": bool(dpoa_present),
        "decision_maker": decision_maker,
    }

def gen_oncology(rng: random.Random, med_flags: Dict[str, Any], medications: List[Dict[str, Any]]) -> Dict[str, Any]:
    history = bool(med_flags.get("cancer"))
    chemo = bool(med_flags.get("chemotherapy"))
    radiation = bool(med_flags.get("radiation"))
    onco_meds = [m["name"] for m in medications if m.get("high_cost") or "pl" in m.get("name", "").lower()]
    return {
        "history_of_cancer": history,
        "active_chemo": chemo,
        "active_radiation": radiation,
        "oncology_medications": onco_meds,
    }

def gen_recent_surgery(rng: random.Random, archetype: str) -> Dict[str, Any]:
    had = rng.random() < 0.45
    if archetype in ("hip_fracture_rehab", "knee_replacement_rehab"):
        had = True
    years_ago = rng.uniform(0.1, 3.0) if had else 0.0
    return {
        "surgery_within_3_years": bool(had),
        "procedure": rng.choice(["hip repair", "knee arthroplasty", "cholecystectomy", "cataract surgery"]) if had else "none",
        "years_ago": round(years_ago, 1) if had else 0.0,
    }

def gen_dme(rng: random.Random, assistive_device: str) -> List[str]:
    items = []
    if assistive_device != "none":
        items.append(assistive_device)
    if rng.random() < 0.25:
        items.append(rng.choice(["oxygen concentrator", "hospital bed", "commode", "shower chair"]))
    return items

def gen_polst(rng: random.Random, decision_maker: str) -> Dict[str, Any]:
    code_status = rng.choice(["Full Code", "DNR", "DNI"])
    polst_present = rng.random() < 0.55
    advance_directive = rng.random() < 0.50
    return {
        "code_status": code_status,
        "polst_present": bool(polst_present),
        "advance_directive": bool(advance_directive),
        "healthcare_decision_maker": decision_maker,
    }

def gen_missing_info_questions(rng: random.Random, edge: bool) -> List[str]:
    if not edge and rng.random() < 0.65:
        return []
    pool = [
        "Clarify baseline cognitive status",
        "Confirm last dialysis session",
        "Verify recent fall injuries",
        "Provide updated medication list",
        "Confirm code status/POLST availability",
        "Clarify wound staging and treatment plan",
    ]
    rng.shuffle(pool)
    return pool[: rng.randint(1, 3)]

def evaluate_facility(patient: Dict[str, Any], facility: Dict[str, Any]) -> Tuple[str, List[str]]:
    caps = facility["capabilities"]
    reasons: List[str] = []

    max_nc = float(caps.get("max_oxygen_lpm_nc", 5.0))
    allowed_methods = set(caps.get("allowed_oxygen_delivery_methods", ["nasal_cannula"]))
    allow_trach = bool(caps.get("allow_trach", False))
    allow_cpap = bool(caps.get("allow_cpap", False))
    allow_bipap = bool(caps.get("allow_bipap", False))

    # Optional newer keys (safe defaults)
    allow_high_flow = bool(caps.get("allow_high_flow", False))
    allow_vent = bool(caps.get("allow_vent", False))
    allow_iv_abx = bool(caps.get("allow_iv_abx", False))
    allow_picc = bool(caps.get("allow_picc", False))
    allow_wound_vac = bool(caps.get("allow_wound_vac", False))
    allow_tube_feeds = bool(caps.get("allow_tube_feeds", True))
    ng_allowed = bool(caps.get("ng_allowed", False))
    max_assist = caps.get("max_assist_level", "2_assist")
    max_beh = caps.get("max_behavior_level", "mild")

    # Oxygen logic
    o2 = patient["clinical"]["o2"]
    delivery = o2["delivery"]
    if delivery == "nasal_cannula":
        if "nasal_cannula" not in allowed_methods:
            reasons.append("O2_METHOD_NC_NOT_ALLOWED")
        if o2["lpm"] > max_nc:
            reasons.append("O2_EXCEEDS_MAX_NC_LPM")
    elif delivery == "high_flow":
        if "high_flow" not in allowed_methods and not allow_high_flow:
            reasons.append("HIGH_FLOW_NOT_ALLOWED")
    elif delivery == "trach_collar":
        if not allow_trach:
            reasons.append("TRACH_NOT_ALLOWED")
    elif delivery == "vent":
        if not allow_vent:
            reasons.append("VENT_NOT_ALLOWED")

    # CPAP/BiPAP: only flag if generated (we keep as rare)
    if patient["clinical"].get("pap") == "cpap" and not allow_cpap:
        reasons.append("CPAP_NOT_ALLOWED")
    if patient["clinical"].get("pap") == "bipap" and not allow_bipap:
        reasons.append("BIPAP_NOT_ALLOWED")

    # Lines/tubes/therapies
    lt = patient["clinical"]["lines_tubes"]
    if lt.get("picc") and not allow_picc:
        reasons.append("PICC_NOT_ALLOWED")
    if lt.get("iv_abx") and not allow_iv_abx:
        reasons.append("IV_ABX_NOT_ALLOWED")
    if lt.get("wound_vac") and not allow_wound_vac:
        reasons.append("WOUND_VAC_NOT_ALLOWED")

    tube = lt.get("gastric_tube", "none")
    if tube != "none" and not allow_tube_feeds:
        reasons.append("TUBE_FEEDS_NOT_ALLOWED")
    if tube == "NG" and not ng_allowed:
        reasons.append("NG_TUBE_NOT_ALLOWED")

    # Functional / behavior
    assist = patient["function"]["assist_level"]
    if ASSIST_LEVEL_ORDER.get(assist, 99) > ASSIST_LEVEL_ORDER.get(max_assist, 99):
        reasons.append("ASSIST_LEVEL_TOO_HIGH")

    beh = patient["function"]["behavior_level"]
    if BEHAVIOR_LEVEL_ORDER.get(beh, 99) > BEHAVIOR_LEVEL_ORDER.get(max_beh, 99):
        reasons.append("BEHAVIOR_LEVEL_TOO_HIGH")

    # Financial high-cost meds threshold (your config)
    if patient["clinical"]["med_flags"]["high_cost_med_flag"]:
        reasons.append("HIGH_COST_MED_ABOVE_THRESHOLD")

    if reasons:
        return "DECLINE", reasons

    # Otherwise: REVIEW if complex
    review_flags = 0
    if patient["function"]["fall_risk"]:
        review_flags += 1
    if patient["function"]["cognition"] in ("Delirium/Fluctuating", "Not oriented", "A&O x1"):
        review_flags += 1
    if assist in ("2_assist", "mechanical_lift"):
        review_flags += 1
    if delivery != "room_air" and o2["spo2"] < 92:
        review_flags += 1

    if review_flags >= 2:
        return "REVIEW", ["COMPLEXITY_REVIEW"]

    return "ACCEPT", []

def generate_case(rng: random.Random, facility: Dict[str, Any], edge_rate: float) -> Dict[str, Any]:
    archetype = pick_weighted(rng, ARCHETYPES)
    edge = rng.random() < edge_rate

    demo = gen_demographics(rng)
    payer = gen_payer(rng, demo["age"])
    primary_dx, secondary_dx = diagnoses_for(archetype)
    qualifying_stay = gen_medicare_qualifying_stay(rng, archetype)
    mental_status = gen_mental_status(rng, archetype)

    o2 = gen_o2(rng, archetype, facility, edge)
    vitals = gen_vitals(rng, archetype, o2["spo2"])
    labs = gen_labs(rng, archetype)
    therapy = gen_therapy(rng, archetype)
    therapy_details = gen_therapy_details(rng, therapy)
    func = gen_function(rng, archetype, facility, edge)
    diet = gen_diet(rng, archetype)
    lt_meds = gen_lines_tubes_meds(rng, archetype, facility, edge)
    decision_making = gen_decision_making(rng, func["cognition"])
    oncology = gen_oncology(rng, lt_meds["med_flags"], lt_meds["medications"])
    surgery = gen_recent_surgery(rng, archetype)
    dme = gen_dme(rng, func["assistive_device"])
    polst = gen_polst(rng, decision_making["decision_maker"])
    missing_questions = gen_missing_info_questions(rng, edge)

    # Rare PAP use (cpap/bipap) as an edge stressor
    pap = "none"
    if edge and rng.random() < 0.08:
        pap = rng.choice(["cpap", "bipap"])

    record: Dict[str, Any] = {
        "meta": {
            "synthetic": True,
            "archetype": archetype,
            "edge_case": edge,
            "generated_at": datetime.utcnow().isoformat() + "Z",
        },
        "patient": demo,
        "payer": payer,
        "clinical": {
            "medicare_qualifying_stay": qualifying_stay,
            "reason_for_hospital": primary_dx,
            "diagnoses": {"primary": primary_dx, "secondary": secondary_dx},
            "vitals": vitals,
            "o2": o2,
            "labs": labs,
            "pap": pap,
            "mental_status": mental_status,
        },
        "therapy": therapy,
        "therapy_details": therapy_details,
        "function": func,
        "diet": diet,
        "social": {"barriers": []},
    }

    record["clinical"].update(lt_meds)

    # Social/discharge barriers (more common on edge)
    barriers = []
    if rng.random() < 0.22:
        barriers.append("lives_alone")
    if rng.random() < 0.10:
        barriers.append("limited_caregiver_support")
    if edge and rng.random() < 0.25:
        barriers.append(rng.choice(["homelessness", "hoarding", "APS_involved", "unsafe_home"]))
    record["social"]["barriers"] = barriers
    record["social"]["homelessness"] = "homelessness" in barriers
    record["social"]["hoarding"] = "hoarding" in barriers
    record["social"]["caregiver_support"] = "limited" if "limited_caregiver_support" in barriers else "adequate"
    record["social"]["home_safety_concerns"] = "unsafe_home" in barriers
    record["social"]["aps_open_case"] = "APS_involved" in barriers

    record["clinical"]["decision_making"] = decision_making
    record["clinical"]["oncology"] = oncology
    record["clinical"]["recent_surgical_history"] = surgery
    record["clinical"]["dme"] = dme
    record["clinical"]["polst"] = polst
    record["clinical"]["missing_information_questions"] = missing_questions

    decision, reasons = evaluate_facility(record, facility)
    record["ground_truth"] = {"decision": decision, "reasons": reasons}

    return record

# ---------------------------
# PDF rendering
# ---------------------------

def _table(data: List[List[Any]], col_widths: List[float]) -> Table:
    t = Table(data, colWidths=col_widths, hAlign="LEFT")
    t.setStyle(TableStyle([
        ("FONTNAME", (0,0), (-1,-1), "Helvetica"),
        ("FONTSIZE", (0,0), (-1,-1), 9),
        ("VALIGN", (0,0), (-1,-1), "TOP"),
        ("LINEABOVE", (0,0), (-1,0), 1, colors.black),
        ("LINEBELOW", (0,0), (-1,0), 1, colors.black),
        ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.whitesmoke, colors.lightgrey]),
        ("GRID", (0,0), (-1,-1), 0.25, colors.grey),
        ("LEFTPADDING", (0,0), (-1,-1), 4),
        ("RIGHTPADDING", (0,0), (-1,-1), 4),
        ("TOPPADDING", (0,0), (-1,-1), 3),
        ("BOTTOMPADDING", (0,0), (-1,-1), 3),
    ]))
    return t

def build_pdf(packet: Dict[str, Any], facility: Dict[str, Any], out_path: str) -> None:
    styles = getSampleStyleSheet()
    H = ParagraphStyle("H", parent=styles["Heading2"], fontName="Helvetica-Bold", fontSize=12, spaceAfter=6)
    H3 = ParagraphStyle("H3", parent=styles["Heading3"], fontName="Helvetica-Bold", fontSize=10, spaceAfter=4)
    N = ParagraphStyle("N", parent=styles["BodyText"], fontName="Helvetica", fontSize=9, leading=11)

    doc = SimpleDocTemplate(
        out_path,
        pagesize=LETTER,
        leftMargin=0.6 * inch,
        rightMargin=0.6 * inch,
        topMargin=0.6 * inch,
        bottomMargin=0.6 * inch,
        title="Referral Packet (Synthetic)",
        author="Synthetic Generator",
    )

    elems: List[Any] = []

    # Header
    facility_name = facility.get("facility_name", "Facility")
    facility_id = facility.get("facility_id", "")
    facility_addr = facility.get("address", "")

    p = packet["patient"]
    payer = packet["payer"]
    clin = packet["clinical"]
    func = packet["function"]
    therapy = packet["therapy"]
    diet = packet["diet"]
    social = packet["social"]
    gt = packet["ground_truth"]

    title = f"{facility_name} — Referral Packet (Synthetic)"
    elems.append(Paragraph(title, ParagraphStyle("T", parent=styles["Title"], fontName="Helvetica-Bold", fontSize=16)))
    elems.append(Spacer(1, 6))
    elems.append(Paragraph(f"Facility ID: {facility_id} &nbsp;&nbsp;|&nbsp;&nbsp; Facility Address: {facility_addr}", N))
    elems.append(Paragraph(f"Generated: {packet['meta']['generated_at']} &nbsp;&nbsp;|&nbsp;&nbsp; Archetype: {packet['meta']['archetype']} &nbsp;&nbsp;|&nbsp;&nbsp; Edge case: {packet['meta']['edge_case']}", N))
    elems.append(Spacer(1, 10))

    # Patient Demographics
    elems.append(Paragraph("Patient Demographics", H))
    demo_tbl = [
        ["Patient", "MRN", "DOB", "Age", "Sex", "Weight"],
        [f"{p['first_name']} {p['last_name']}", p["mrn"], p["dob"], str(p["age"]), p["sex"], f"{p['weight_lb']} lb"],
        ["Address", "", "", "", "", ""],
        [p["address"], "", "", "", "", ""],
    ]
    elems.append(_table(demo_tbl, [2.2*inch, 1.1*inch, 1.1*inch, 0.6*inch, 0.5*inch, 0.9*inch]))
    elems.append(Spacer(1, 10))

    # Medicare Qualifying Stay
    qual = clin.get("medicare_qualifying_stay", {})
    qual_tbl = [
        ["Qualifying Stay", "Inpatient Midnights", "Notes"],
        [str(qual.get("qualifying_stay", False)), str(qual.get("inpatient_midnights", "")), qual.get("notes", "")],
    ]
    elems.append(Paragraph("Medicare Qualifying Stay", H))
    elems.append(_table(qual_tbl, [1.6*inch, 1.6*inch, 2.8*inch]))
    elems.append(Spacer(1, 10))

    # Coverage
    elems.append(Paragraph("Insurance / Coverage", H))
    cov_tbl = [
        ["Primary Payer", "Secondary Payer"],
        [payer["primary"], payer["secondary"]],
    ]
    elems.append(_table(cov_tbl, [3.0*inch, 3.0*inch]))
    elems.append(Spacer(1, 10))

    # Clinical Summary
    elems.append(Paragraph("Clinical Summary", H))
    dx_primary = clin["diagnoses"]["primary"]
    dx_secondary = clin["diagnoses"]["secondary"]
    elems.append(Paragraph(f"<b>Reason for Hospitalization:</b> {clin['reason_for_hospital']}", N))
    elems.append(Paragraph(f"<b>Primary Diagnosis:</b> {dx_primary}", N))
    elems.append(Paragraph(f"<b>Secondary Diagnoses:</b> {', '.join(dx_secondary)}", N))
    elems.append(Paragraph(f"<b>Mental Status:</b> {clin.get('mental_status', 'unknown')}", N))
    elems.append(Spacer(1, 8))

    # Vitals + Oxygen
    vit = clin["vitals"]
    o2 = clin["o2"]
    pap = clin.get("pap", "none")
    vit_tbl = [
        ["Temp (F)", "HR", "RR", "BP", "SpO2", "Ht", "Wt", "BMI (est)"],
    ]
    height_in = vit.get("height_in", 66)
    weight_lb = p["weight_lb"]
    bmi = (weight_lb / (height_in**2) * 703.0) if height_in else 0
    vit_tbl.append([
        str(vit["temp_f"]), str(vit["hr"]), str(vit["rr"]), vit["bp"], f"{o2['spo2']}%",
        f"{height_in} in", f"{weight_lb} lb", f"{bmi:.1f}"
    ])
    elems.append(Paragraph("Vitals", H3))
    elems.append(_table(vit_tbl, [0.9*inch, 0.6*inch, 0.6*inch, 1.0*inch, 0.7*inch, 0.6*inch, 0.7*inch, 0.8*inch]))
    elems.append(Spacer(1, 6))

    o2_desc = "Room air"
    if o2["delivery"] != "room_air":
        o2_desc = f"{o2['delivery']} @ {o2['lpm']:.1f} LPM ({'Continuous' if o2['continuous'] else 'PRN'})"
    pap_desc = "None" if pap == "none" else pap.upper()
    o2_tbl = [
        ["Oxygen", "PAP (CPAP/BiPAP)"],
        [o2_desc, pap_desc],
    ]
    elems.append(_table(o2_tbl, [4.1*inch, 1.9*inch]))
    elems.append(Spacer(1, 10))

    # Lines/Tubes
    elems.append(Paragraph("Lines / Tubes", H))
    lt = clin["lines_tubes"]

    lt_tbl = [
        ["PICC", "IV Antibiotics", "Wound VAC", "Gastric Tube", "Dialysis"],
        [str(lt["picc"]), str(lt["iv_abx"]), str(lt["wound_vac"]), lt["gastric_tube"], str(lt["dialysis"])],
    ]
    elems.append(_table(lt_tbl, [0.9*inch, 1.1*inch, 0.9*inch, 1.2*inch, 0.9*inch]))
    elems.append(Spacer(1, 6))

    # Dialysis / Wounds
    dialysis = clin.get("dialysis_details", {})
    dial_tbl = [
        ["Dialysis", "Route", "Frequency"],
        [str(dialysis.get("requires_dialysis", False)), dialysis.get("route", "none"), dialysis.get("frequency", "none")],
    ]
    elems.append(_table(dial_tbl, [1.6*inch, 1.6*inch, 2.8*inch]))
    elems.append(Spacer(1, 6))

    wound = clin.get("wound_management", {})
    wound_tbl = [
        ["Active Wounds", "Pressure Ulcers", "Stages", "LAL Recommendation"],
        [
            str(wound.get("active_wounds", False)),
            str(wound.get("pressure_ulcers", False)),
            ", ".join(wound.get("pressure_ulcer_stages", [])) or "none",
            str(wound.get("lal_recommendation", False)),
        ],
    ]
    elems.append(_table(wound_tbl, [1.4*inch, 1.4*inch, 1.6*inch, 1.6*inch]))
    elems.append(Spacer(1, 10))

    # Medications
    elems.append(Paragraph("Medications", H))
    meds = clin.get("medications", [])
    if meds:
        med_tbl = [["Name", "Dose", "Route", "Frequency"]]
        for m in meds:
            med_tbl.append([m["name"], m["dose"], m["route"], m["frequency"]])
        elems.append(_table(med_tbl, [2.5*inch, 1.0*inch, 0.8*inch, 1.2*inch]))
    else:
        elems.append(Paragraph("None listed", N))
    elems.append(Spacer(1, 10))

    # High Cost / IV Medications
    high_cost_meds = [m for m in meds if m.get("high_cost")]
    iv_meds = [m for m in meds if m.get("route") == "IV"]
    elems.append(Paragraph("High Cost Medications", H3))
    if high_cost_meds:
        hc_tbl = [["Name", "Monthly Cost (USD)"]]
        for m in high_cost_meds:
            hc_tbl.append([m["name"], f"{m.get('monthly_cost_usd', 0):,.2f}"])
        elems.append(_table(hc_tbl, [3.0*inch, 3.0*inch]))
    else:
        elems.append(Paragraph("None listed", N))
    elems.append(Spacer(1, 6))

    elems.append(Paragraph("IV Medications", H3))
    if iv_meds:
        iv_tbl = [["Name", "Frequency", "Duration (days)"]]
        for m in iv_meds:
            iv_tbl.append([m["name"], m["frequency"], str(m.get("duration_days", ""))])
        elems.append(_table(iv_tbl, [2.5*inch, 2.0*inch, 1.5*inch]))
    else:
        elems.append(Paragraph("None listed", N))
    elems.append(Spacer(1, 10))

    # Labs
    elems.append(Paragraph("Recent Labs", H))
    labs = clin["labs"]
    cbc = labs["cbc"]
    cmp = labs["cmp"]

    cbc_tbl = [
        ["CBC", "WBC", "Hgb", "Plt"],
        ["", str(cbc["WBC"]), str(cbc["Hgb"]), str(cbc["Plt"])],
    ]
    elems.append(Paragraph("CBC", H3))
    elems.append(_table(cbc_tbl, [1.3*inch, 1.2*inch, 1.2*inch, 1.2*inch]))
    elems.append(Spacer(1, 6))

    cmp_tbl = [
        ["CMP", "Na", "K", "CO2", "BUN", "Cr", "Glucose", "Albumin"],
        ["", str(cmp["Na"]), str(cmp["K"]), str(cmp["CO2"]), str(cmp["BUN"]), str(cmp["Cr"]), str(cmp["Glucose"]), str(cmp["Albumin"])],
    ]
    elems.append(Paragraph("CMP", H3))
    elems.append(_table(cmp_tbl, [1.0*inch, 0.7*inch, 0.7*inch, 0.7*inch, 0.7*inch, 0.7*inch, 1.0*inch, 1.0*inch]))
    elems.append(Spacer(1, 10))

    # Therapy / Function
    elems.append(Paragraph("Therapy & Functional Status", H))
    therapy_tbl = [
        ["PT Level (0-3)", "OT Level (0-3)", "ST Level (0-3)", "Ambulation (ft)", "Assist Level"],
        [str(therapy["PT"]), str(therapy["OT"]), str(therapy["ST"]), str(func["ambulation_ft"]), func["assist_level"]],
    ]
    elems.append(_table(therapy_tbl, [1.1*inch, 1.1*inch, 1.1*inch, 1.1*inch, 1.6*inch]))
    elems.append(Spacer(1, 6))

    cog_tbl = [
        ["Cognition", "Behavior", "Fall Risk", "Hx Falls"],
        [func["cognition"], func["behavior_level"], str(func["fall_risk"]), str(func["history_of_falls"])],
    ]
    elems.append(_table(cog_tbl, [2.6*inch, 1.4*inch, 1.0*inch, 1.0*inch]))
    elems.append(Spacer(1, 10))

    therapy_details = packet.get("therapy_details", {})
    therapy_det_tbl = [
        ["PT Function", "PT Participation", "OT Function", "OT Participation", "ST Function", "ST Participation"],
        [
            therapy_details.get("pt_function_level", "unknown"),
            therapy_details.get("pt_participation", "unknown"),
            therapy_details.get("ot_function_level", "unknown"),
            therapy_details.get("ot_participation", "unknown"),
            therapy_details.get("st_function_level", "unknown"),
            therapy_details.get("st_participation", "unknown"),
        ],
    ]
    elems.append(_table(therapy_det_tbl, [1.1*inch, 1.1*inch, 1.1*inch, 1.1*inch, 1.1*inch, 1.1*inch]))
    elems.append(Spacer(1, 6))

    fall_tbl = [
        ["Assistive Device", "Falls (last 3 months)", "Fall Injury", "Injury Details"],
        [func["assistive_device"], str(func["falls_last_3_months"]), str(func["fall_injury"]), func["fall_injury_details"]],
    ]
    elems.append(_table(fall_tbl, [1.6*inch, 1.6*inch, 1.2*inch, 1.6*inch]))
    elems.append(Spacer(1, 10))

    # Cognition / Decision-making
    dm = clin.get("decision_making", {})
    dm_tbl = [
        ["Capacity", "DPOA Present", "Decision Maker"],
        [dm.get("capacity", "unknown"), str(dm.get("dpoa_present", False)), dm.get("decision_maker", "unknown")],
    ]
    elems.append(Paragraph("Decision-Making", H))
    elems.append(_table(dm_tbl, [2.0*inch, 2.0*inch, 2.0*inch]))
    elems.append(Spacer(1, 10))

    # Diet
    elems.append(Paragraph("Diet / Swallow / Feeding", H))
    diet_tbl = [
        ["Diet Texture", "Feeding Assistance"],
        [diet["diet_texture"], diet["feeding_assistance"]],
    ]
    elems.append(_table(diet_tbl, [3.0*inch, 3.0*inch]))
    elems.append(Spacer(1, 10))

    # Social / Discharge barriers
    elems.append(Paragraph("Social / Discharge Barriers", H))
    barriers = social.get("barriers", [])
    barrier_text = "None reported" if not barriers else ", ".join(barriers)
    elems.append(Paragraph(barrier_text, N))
    elems.append(Spacer(1, 10))

    social_tbl = [
        ["Homeless", "Hoarding", "Caregiver Support", "Home Safety", "APS Open Case"],
        [
            str(social.get("homelessness", False)),
            str(social.get("hoarding", False)),
            social.get("caregiver_support", "unknown"),
            str(social.get("home_safety_concerns", False)),
            str(social.get("aps_open_case", False)),
        ],
    ]
    elems.append(_table(social_tbl, [1.2*inch, 1.2*inch, 1.6*inch, 1.2*inch, 1.6*inch]))
    elems.append(Spacer(1, 10))

    # Oncology
    onc = clin.get("oncology", {})
    onc_tbl = [
        ["History of Cancer", "Active Chemo", "Active Radiation", "Oncology Meds"],
        [
            str(onc.get("history_of_cancer", False)),
            str(onc.get("active_chemo", False)),
            str(onc.get("active_radiation", False)),
            ", ".join(onc.get("oncology_medications", [])) or "none",
        ],
    ]
    elems.append(Paragraph("Oncology", H))
    elems.append(_table(onc_tbl, [1.4*inch, 1.4*inch, 1.4*inch, 1.8*inch]))
    elems.append(Spacer(1, 10))

    # Recent Surgical History
    surg = clin.get("recent_surgical_history", {})
    surg_tbl = [
        ["Surgery <3 Years", "Procedure", "Years Ago"],
        [str(surg.get("surgery_within_3_years", False)), surg.get("procedure", "none"), str(surg.get("years_ago", 0.0))],
    ]
    elems.append(Paragraph("Recent Surgical History", H))
    elems.append(_table(surg_tbl, [1.6*inch, 2.6*inch, 1.8*inch]))
    elems.append(Spacer(1, 10))

    # DME
    dme_list = clin.get("dme", [])
    dme_text = "None listed" if not dme_list else ", ".join(dme_list)
    elems.append(Paragraph("DME", H))
    elems.append(Paragraph(dme_text, N))
    elems.append(Spacer(1, 10))

    # POLST / Code Status
    polst = clin.get("polst", {})
    polst_tbl = [
        ["Code Status", "POLST Present", "Advance Directive", "Decision Maker"],
        [
            polst.get("code_status", "unknown"),
            str(polst.get("polst_present", False)),
            str(polst.get("advance_directive", False)),
            polst.get("healthcare_decision_maker", "unknown"),
        ],
    ]
    elems.append(Paragraph("POLST / Code Status", H))
    elems.append(_table(polst_tbl, [1.5*inch, 1.5*inch, 1.5*inch, 1.5*inch]))
    elems.append(Spacer(1, 10))

    # Facility screen decision
    elems.append(Paragraph("Facility Screening (Synthetic Ground Truth)", H))
    reasons = gt["reasons"]
    decision_tbl = [
        ["Decision", "Reasons"],
        [gt["decision"], "None" if not reasons else ", ".join(reasons)],
    ]
    t = _table(decision_tbl, [1.2*inch, 4.8*inch])
    # highlight decision row background
    t.setStyle(TableStyle([
        ("BACKGROUND", (0,1), (-1,1),
         colors.lightgreen if gt["decision"] == "ACCEPT" else colors.salmon if gt["decision"] == "DECLINE" else colors.khaki),
        ("FONTNAME", (0,1), (-1,1), "Helvetica-Bold"),
    ]))
    elems.append(t)
    elems.append(Spacer(1, 10))

    # Missing Information Questions
    missing = clin.get("missing_information_questions", [])
    elems.append(Paragraph("Missing Information Questions", H))
    if not missing:
        elems.append(Paragraph("None", N))
    else:
        elems.append(Paragraph(", ".join(missing), N))

    doc.build(elems)

# ---------------------------
# Main
# ---------------------------

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True, help="Path to facility config JSON")
    ap.add_argument("--n", type=int, default=200, help="Number of packets")
    ap.add_argument("--out", default="out_packets", help="Output directory")
    ap.add_argument("--seed", type=int, default=42, help="Random seed")
    ap.add_argument("--edge-rate", type=float, default=0.25, help="Edge case fraction (0-1)")
    args = ap.parse_args()

    with open(args.config, "r", encoding="utf-8") as f:
        raw_facility = json.load(f)
    facility = normalize_facility(raw_facility)

    rng = random.Random(args.seed)

    ensure_dir(args.out)
    packets_dir = os.path.join(args.out, "packets")
    ensure_dir(packets_dir)

    jsonl_path = os.path.join(args.out, "referrals.jsonl")
    summary_path = os.path.join(args.out, "summary.json")

    counts = {"ACCEPT": 0, "DECLINE": 0, "REVIEW": 0}
    reasons_counter: Dict[str, int] = {}

    with open(jsonl_path, "w", encoding="utf-8") as jf:
        for i in range(1, args.n + 1):
            packet = generate_case(rng, facility, args.edge_rate)

            # Save JSONL row (what was used to render the PDF)
            jf.write(json.dumps(packet, ensure_ascii=False) + "\n")

            # Render PDF
            pdf_path = os.path.join(packets_dir, f"packet_{i:03d}.pdf")
            build_pdf(packet, facility, pdf_path)

            d = packet["ground_truth"]["decision"]
            counts[d] += 1
            for r in packet["ground_truth"]["reasons"]:
                reasons_counter[r] = reasons_counter.get(r, 0) + 1

    summary = {
        "facility_id": facility["facility_id"],
        "facility_name": facility["facility_name"],
        "n": args.n,
        "seed": args.seed,
        "edge_rate": args.edge_rate,
        "decision_counts": counts,
        "top_reasons": sorted(reasons_counter.items(), key=lambda kv: kv[1], reverse=True)[:15],
        "outputs": {"packets_dir": packets_dir, "jsonl": jsonl_path, "summary": summary_path},
    }
    with open(summary_path, "w", encoding="utf-8") as sf:
        json.dump(summary, sf, indent=2)

    print("Done.")
    print(f"- Packets: {packets_dir}")
    print(f"- JSONL:   {jsonl_path}")
    print(f"- Summary: {summary_path}")
    print("Decision counts:", counts)


if __name__ == "__main__":
    main()
