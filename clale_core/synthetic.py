"""Syntetický svět pro český pilot EED, PPWR a CBAM (SYNTHETIC, smyšlené firmy).

30 odběratelů, 12 dodavatelů, 3 předpisy, 2 záměrní dvojníci a 1 konflikt IČO, který se nesmí sloučit.
Vše deterministicky ze semínka.

    python -m clale_core.synthetic data/SYNTHETIC/world.json
"""
import json
import sys

import numpy as np

from . import rhe
from .normalize import ico_with_check, lei_with_check
from .scoring import ALL_FEATURES

REGIONS = ("Praha", "Stredocesky", "Jihomoravsky", "Moravskoslezsky", "Ustecky")
REGULATIONS = [
    {"key": "EED", "legal_reference": "Directive (EU) 2023/1791", "title": "Energy Efficiency Directive",
     "categories": ["energeticke_uspory", "mereni_energie"]},
    {"key": "PPWR", "legal_reference": "Regulation (EU) 2025/40", "title": "Packaging and Packaging Waste Regulation",
     "categories": ["recyklovatelne_obaly", "evidence_obalu"]},
    {"key": "CBAM", "legal_reference": "Regulation (EU) 2023/956", "title": "Carbon Border Adjustment Mechanism",
     "categories": ["emisni_data", "nizkoemisni_vyroba"]},
]
SOURCE = {"source_id": "SRC-SYNTHETIC", "source_url": "synthetic://clale/world", "license_status": "SYNTHETIC",
          "retrieved_at": "2026-12-12T00:00:00", "published_at": "2026-12-12T00:00:00"}


def _u(rng, lo=5.0, hi=95.0) -> float:
    return round(float(rng.uniform(lo, hi)), 1)


def _signals(rng, weights: dict) -> dict:
    return {k: _u(rng) for k in weights}


def build(seed: int = 11) -> dict:
    rng = np.random.default_rng(seed)
    categories = [c for r in REGULATIONS for c in r["categories"]]
    products = [{"key": f"P-{c}-{j}", "category": c, "name": f"{c} reseni {j}"} for c in categories for j in (1, 2)]
    entities, buyer_signals, offers = [], {}, []

    def company(key, role, i):
        e = {"key": key, "role": role, "name": f"SYNTHETIC {role.title()} {i:03d} s.r.o.",
             "ico": ico_with_check(f"{2_000_000 + i * 791 + (0 if role == 'buyer' else 500_000)}"),
             "lei": lei_with_check(f"SYN{key.replace('-', '')}".ljust(18, "0")[:18]),
             "address": f"Prumyslova {i}, {REGIONS[i % len(REGIONS)]}", "region": REGIONS[i % len(REGIONS)],
             "nace": f"C{10 + i % 23}", "parent": f"GRP-{i % 9}", "domain": f"{key.lower()}.example",
             "synthetic": 1}
        for f in ALL_FEATURES:
            e[f] = None if rng.random() < 0.1 else _u(rng)
        e.update(n_sources=int(rng.integers(0, 6)), recency=round(float(rng.uniform(0.3, 1)), 2),
                 reliability=round(float(rng.uniform(0.4, 1)), 2), consistent=bool(rng.random() > 0.2))
        return e

    def buyer_signals_for(i):
        reg = REGULATIONS[(i - 1) % 3]
        cat = reg["categories"][int(rng.integers(2))]
        flags = {"regulation_adopted": True, "scope_identified": True, "entity_likely": bool(rng.random() > 0.15),
                 "legal_conditions_met": bool(rng.random() > 0.5), "scope_evidence": bool(rng.random() > 0.6),
                 "need_verified": bool(rng.random() > 0.8)}
        value_min = int(rng.integers(1, 5)) * 1_000_000
        return {
            "regulation": reg["key"], "category": cat, "ris": _signals(rng, rhe.RIS_W), "rs_flags": flags,
            "fdi": _signals(rng, rhe.FDI_W), "months": int(rng.integers(0, 61)),
            "p_purchase_given_need": round(float(rng.uniform(0.2, 0.9)), 2), "volume": int(rng.integers(1, 20)),
            "value_min": value_min, "value_max": value_min * 3, "sns": _signals(rng, rhe.SNS_W),
            "pfs": {p["key"]: _signals(rng, rhe.PFS_W) for p in products if p["category"] == cat},
            "most": {c: (c != "legal" or rng.random() > 0.1) for c in rhe.MOST_CHECKS},
        }

    for i in range(1, 31):
        key = f"B{i:03d}"
        entities.append(company(key, "buyer", i))
        buyer_signals[key] = buyer_signals_for(i)
    for i in range(1, 13):
        key = f"S{i:03d}"
        entities.append(company(key, "supplier", i))
        for cat in (categories[(i - 1) % 6], categories[(i + 2) % 6]):
            declared = True
            references = bool(rng.random() > 0.4)
            confirmed = bool(references and rng.random() > 0.5)
            offers.append({"supplier": key, "category": cat, "capacity": int(rng.integers(2, 15)),
                           "declared": declared, "references": references, "confirmed": confirmed,
                           "regions": sorted({REGIONS[i % 5], REGIONS[(i + 1) % 5]}),
                           "scs": _signals(rng, rhe.SCS_W)})
    # dvojník 1: stejný IČO, varianta názvu → automatické sloučení
    b1 = next(e for e in entities if e["key"] == "B001")
    entities.append({**b1, "key": "B031", "name": b1["name"].replace(" s.r.o.", ", s.r.o.")})
    # dvojník 2: stejné LEI, jen jinak psaná adresa
    b2 = next(e for e in entities if e["key"] == "B002")
    entities.append({**b2, "key": "B032", "address": b2["address"].upper()})
    # konflikt: vše stejné jako B003, ale jiné IČO → nesmí se sloučit
    b3 = next(e for e in entities if e["key"] == "B003")
    entities.append({**b3, "key": "B033", "ico": ico_with_check(str(int(b3["ico"][:7]) + 1)), "lei": None})
    buyer_signals["B033"] = buyer_signals_for(33)
    for e in entities:  # DIČ právnické osoby = CZ + IČO
        e["vat"] = f"CZ{e['ico']}"
    # zásadní datový konflikt (RHE 1.1, oddíl IX): zdroje si odporují v podstatných údajích → BLOCKED
    for k, sig in buyer_signals.items():
        sig["major_data_conflict"] = k == "B007"
    return {"source": SOURCE, "regulations": REGULATIONS, "products": products, "entities": entities,
            "buyer_signals": buyer_signals, "supplier_offers": offers}


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else "data/SYNTHETIC/world.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(build(), f, ensure_ascii=False, indent=1, sort_keys=True)
