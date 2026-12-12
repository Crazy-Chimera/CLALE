"""Syntetický pilot AENF z RHE 1.3, oddíl XIV (SYNTHETIC, smyšlené subjekty), deterministicky.

50 účastníků: 30 výrobních podniků, 8 dodavatelů technologií, 4 energetičtí specialisté, 3 integrátoři,
3 finanční partneři, 2 ověřovatelé; 3 regiony. Dva podniky jsou jen predikované (PREDICTED).
Jedna zakázaná dvojice (střet zájmů): finanční partner F03 a ověřovatel V02.

    python -m clale_core.aenf_synthetic data/SYNTHETIC/pilot_50.json
"""
import json
import sys

import numpy as np

REGIONS = ("Moravskoslezsky", "Ustecky", "Jihomoravsky")


def pilot(seed: int = 20261213) -> dict:
    rng = np.random.default_rng(seed)
    ps = []

    def q(lo, hi):
        return int(rng.integers(lo, hi + 1))

    for i in range(1, 31):
        inv = q(80, 400) * 1000
        ps.append({"id": f"M{i:02d}", "kind": "manufacturer", "region": REGIONS[(i - 1) % 3],
                   "saving": round(inv * q(18, 35) / 100.0, 2), "investment": inv,
                   "unused_capacity": q(0, 3) * 10 if i % 4 == 0 else 0,
                   "has": {"production_capacity": 1} if i % 4 == 0 else {},
                   "needs": {"energy_tech": 1, "integration": 1, "energy_audit": 1, "verification": 1, "finance": 1},
                   "evidence_status": "PREDICTED" if i in (29, 30) else "VERIFIED",
                   "evidence_quality": q(55, 95), "risk": q(10, 40), "legal_ok": True, "outside_option": 0})
    for j in range(1, 9):
        ps.append({"id": f"T{j:02d}", "kind": "tech_supplier", "region": REGIONS[(j - 1) % 3],
                   "capacity": q(4, 7), "margin": q(6, 12) * 1000, "has": {"energy_tech": 5},
                   "needs": {"customers": 5}, "evidence_status": "VERIFIED", "evidence_quality": q(60, 95),
                   "risk": q(10, 50), "legal_ok": True, "outside_option": q(0, 5) * 1000})
    for j in range(1, 5):
        ps.append({"id": f"S{j:02d}", "kind": "energy_specialist", "region": REGIONS[(j - 1) % 3],
                   "capacity": q(7, 10), "fee": q(3, 5) * 1000, "has": {"energy_audit": 8},
                   "needs": {"customers": 8}, "evidence_status": "VERIFIED", "evidence_quality": q(60, 95),
                   "risk": q(10, 40), "legal_ok": True, "outside_option": 0})
    for j in range(1, 4):
        ps.append({"id": f"I{j:02d}", "kind": "integrator", "region": REGIONS[j - 1],
                   "capacity": q(10, 14), "fee": q(6, 10) * 1000, "has": {"integration": 12},
                   "needs": {"customers": 12, "energy_tech": 2}, "evidence_status": "VERIFIED",
                   "evidence_quality": q(65, 95), "risk": q(10, 45), "legal_ok": True, "outside_option": 0})
    for j in range(1, 4):
        ps.append({"id": f"F{j:02d}", "kind": "finance", "region": REGIONS[j - 1],
                   "capital": (3000 + 1000 * j) * 1000, "margin": 0.03, "has": {"finance": 10},
                   "needs": {"projects": 10}, "evidence_status": "VERIFIED", "evidence_quality": q(70, 95),
                   "risk": q(5, 25), "legal_ok": True, "outside_option": 0})
    for j in range(1, 3):
        ps.append({"id": f"V{j:02d}", "kind": "verifier", "region": REGIONS[j - 1],
                   "capacity": 15, "fee": q(2, 4) * 1000, "has": {"verification": 15},
                   "needs": {"customers": 15}, "evidence_status": "VERIFIED", "evidence_quality": q(70, 95),
                   "risk": q(5, 20), "legal_ok": True, "outside_option": 0})
    return {"name": "Pilot energeticke uspory CZ (RHE 1.3, oddil XIV)", "synthetic": True, "region": "CZ",
            "sector": "energy_efficiency", "structure_type": "ENN", "valid_from": "2026-12-12T00:00:00+00:00",
            "valid_until": "2027-12-31T00:00:00", "participants": ps, "forbidden_pairs": [["F03", "V02"]]}


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else "data/SYNTHETIC/pilot_50.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(pilot(), f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
