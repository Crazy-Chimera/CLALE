"""Syntetické scénáře ENOE (SYNTHETIC, smyšlené firmy), deterministicky.

    python -m clale_core.enoe_synthetic data/SYNTHETIC/

Vytvoří:
  enoe_msoexample.json  – příklad z RHE 1.2, oddíl V (odběratel 100 jednotek, dodavatelé A–D)
  enoe_ado_example.json – příklad z RHE 1.2, oddíl IV (firmy A–E, celkem 100 jednotek)
  enoe_network.json     – síť 30 odběratelů × 12 dodavatelů, 3 kategorie, 2 období, zakázané vztahy
"""
import json
import sys
from pathlib import Path

import numpy as np

CAT = "energeticka_technologie"


def mso_example() -> dict:
    sup = [("A", 60, 100, "LOW"), ("B", 50, 105, "LOW"), ("C", 100, 90, "HIGH"), ("D", 40, 110, "VERY_LOW")]
    return {
        "name": "MSO priklad A-D (RHE 1.2, oddil V)", "synthetic": True, "region": "CZ", "sector": "energy",
        "buyers": [{"id": "FIRMA", "min_suppliers": 3, "max_supplier_share": 0.5, "value_per_unit": 130}],
        "suppliers": [{"id": j, "risk": r} for j, _, _, r in sup],
        "prices": [{"supplier": j, "category": CAT, "unit_price": p} for j, _, p, _ in sup],
        "capacity": [{"supplier": j, "category": CAT, "period": "2027", "quantity": c, "capacity_class": "C2",
                      "confirmed_by_supplier": True} for j, c, _, _ in sup],
        "demand": [{"buyer": "FIRMA", "category": CAT, "period": "2027", "quantity": 100, "status": "CONFIRMED"}],
        "links": [{"buyer": "FIRMA", "supplier": j, "legal": 1, "legal_score": 100, "confidence": 80}
                  for j, _, _, _ in sup],
        "min_lot": 20,
    }


def ado_example() -> dict:
    members = [("Firma A", 20), ("Firma B", 15), ("Firma C", 30), ("Firma D", 10), ("Firma E", 25)]
    return {
        "name": "ADO priklad A-E (RHE 1.2, oddil IV)", "synthetic": True,
        "members": [{"id": m, "category": CAT, "quantity": q, "region": "Moravskoslezsky",
                     "periods": ["2027"], "legal_ok": True} for m, q in members],
        "tiers": [{"min_qty": 0, "unit_price": 110}, {"min_qty": 50, "unit_price": 100},
                  {"min_qty": 100, "unit_price": 92}],
    }


def network(seed: int = 20261212) -> dict:
    rng = np.random.default_rng(seed)
    cats = ["energeticke_uspory", "recyklovatelne_obaly", "emisni_data"]
    periods = ["2027H1", "2027H2"]
    buyers = [f"B{i:03d}" for i in range(1, 31)]
    sups = [f"S{j:03d}" for j in range(1, 13)]
    levels = ["VERY_LOW", "LOW", "MEDIUM", "HIGH", "VERY_HIGH"]
    p = {"name": "Syntheticka sit CZ 30x12", "synthetic": True, "region": "CZ", "sector": "mixed",
         "buyers": [], "suppliers": [], "prices": [], "capacity": [], "demand": [], "links": [],
         "projects": [], "min_lot": 1}
    for b in buyers:
        p["buyers"].append({"id": b, "min_suppliers": int(rng.integers(1, 3)), "value_per_unit": 140})
    for j, s in enumerate(sups):
        p["suppliers"].append({"id": s, "risk": levels[int(rng.integers(0, 5))]})
        for k in cats:
            p["prices"].append({"supplier": s, "category": k, "unit_price": int(rng.integers(80, 121))})
            for t in periods:
                cls = ["C0", "C1", "C2"][int(rng.integers(0, 3))]
                p["capacity"].append({"supplier": s, "category": k, "period": t,
                                      "quantity": int(rng.integers(60, 140)), "capacity_class": cls,
                                      "confirmed_by_supplier": cls == "C2"})
    total = {}
    for b in buyers:
        for k in cats:
            for t in periods:
                st = ["CONFIRMED", "CONFIRMED", "CONFIRMED", "PREDICTED"][int(rng.integers(0, 4))]
                q = int(rng.integers(0, 25))
                if q:
                    p["demand"].append({"buyer": b, "category": k, "period": t, "quantity": q, "status": st})
                    total[(k, t)] = total.get((k, t), 0) + q
        for s in sups:
            legal = 0 if rng.random() < 0.15 else 1
            p["links"].append({"buyer": b, "supplier": s, "legal": legal,
                               "legal_score": 100 if legal else 0,
                               "confidence": int(rng.integers(40, 96)),
                               "transport_cost_per_unit": int(rng.integers(0, 15)),
                               "activation_cost": int(rng.integers(0, 200))})
    # nejlevnější dodavatel S001 má zakázaný vztah s B001 (test: zákaz se neobchází penalizací)
    for l in p["links"]:
        if (l["buyer"], l["supplier"]) == ("B001", "S001"):
            l["legal"], l["legal_score"] = 0, 0
    for r in p["prices"]:
        if r["supplier"] == "S001":
            r["unit_price"] = 50
    p["projects"] = [{"id": "P1", "buyers": ["B002", "B003", "B004"], "synergy_value": {"S002": 400, "S003": 250}}]
    return p


def write_all(out_dir: str) -> None:
    d = Path(out_dir)
    d.mkdir(parents=True, exist_ok=True)
    for name, obj in (("enoe_msoexample.json", mso_example()), ("enoe_ado_example.json", ado_example()),
                      ("enoe_network.json", network())):
        (d / name).write_text(json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    write_all(sys.argv[1] if len(sys.argv) > 1 else "data/SYNTHETIC/")
