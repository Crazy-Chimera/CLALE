"""Syntetický pilot RHE 1.4, oddíl XI: 30 smyšlených českých podniků (SYNTHETIC), 2 aktivační případy.

Případ 1 projde od DISCOVERED po SETTLED. Případu 2 chybí souhlas nezbytného účastníka, takže skončí před ACTIVE.
Všechna „odeslání“ a „odpovědi“ jsou smyšlené záznamy s odkazem synthetic:…; nic se nikam neposílá.
Spuštění: python -m clale_core.enap_synthetic data/SYNTHETIC/pilot_30.json
"""
import json
import random
import sys

KINDS = [("manufacturer", "M", 20), ("tech_supplier", "T", 4), ("energy_specialist", "S", 2),
         ("integrator", "I", 2), ("finance", "F", 1), ("verifier", "V", 1)]
REGIONS = ["Moravskoslezsky", "Jihomoravsky", "Ustecky"]


def build(seed: int = 14) -> dict:
    rng = random.Random(seed)
    participants = []
    for kind, pre, n in KINDS:
        for i in range(1, n + 1):
            participants.append({
                "id": f"{pre}{i:02d}", "name": f"SYNTHETIC {kind} {i:02d}", "kind": kind,
                "region": REGIONS[(i - 1) % 3],
                "pri_inputs": {  # 0–100; None = veřejně nedostupné (nesmí se brát jako negativní)
                    "economic_compatibility": rng.randint(55, 95), "available_capacity": rng.randint(50, 95),
                    "geographic_compatibility": rng.randint(50, 100), "financial_readiness": rng.randint(45, 95),
                    "technical_readiness": rng.randint(50, 95),
                    "information_credibility": None if i % 7 == 0 else rng.randint(50, 95),
                    "regulatory_eligibility": rng.randint(70, 100)}})
    sent = "SYNTHETIC operator (no real message)"

    def engagement(ids, interested=True):
        return [{"participant": p, "sent_by_human": sent, "communication_reference": f"synthetic:msg-{p.lower()}",
                 "response": "INTERESTED" if interested else "NOT_INTERESTED",
                 "response_reference": f"synthetic:reply-{p.lower()}"} for p in ids]

    case1 = ["M01", "M02", "M03", "M04", "M05", "T01", "I01", "F01", "V01"]
    case2 = ["M06", "M07", "M08", "T02", "I02", "F01"]
    cases = [
        {"key": "CASE-1", "name": "Energeticke uspory, Moravskoslezsky kraj (SYNTHETIC)", "currency": "EUR",
         "expected_value": 260000,
         "evidence": {"DQ": 82, "EV": 78, "CV": 85, "DV": 80, "LV": 90},
         "participants": [{"id": p, "role": next(x["kind"] for x in participants if x["id"] == p),
                           "essential": p in ("M01", "T01", "I01", "F01"),
                           "consent_reference": f"synthetic:consent-{p.lower()}", "confirmed": True} for p in case1],
         "engagement": engagement(case1),
         "esn": {"A": {"price": 70, "time": 60, "responsibility": 55, "risk": 60, "flexibility": 75, "dependency": 70,
                       "benefit": 62},
                 "B": {"price": 65, "time": 75, "responsibility": 80, "risk": 72, "flexibility": 60, "dependency": 55,
                       "benefit": 78},
                 "C": {"price": 60, "time": 55, "responsibility": 65, "risk": 65, "flexibility": 85, "dependency": 80,
                       "benefit": 70}},
         "contracts": [{"type": "COOPERATION", "parties": ["M01", "T01", "I01"], "subject": "energeticka modernizace",
                        "reference": "synthetic:contract-c1-coop", "status": "SIGNED", "signed_by": sent,
                        "jurisdiction": "CZ", "effective_date": "2027-01-15"},
                       {"type": "FINANCING", "parties": ["F01", "M01"], "subject": "financovani projektu",
                        "reference": "synthetic:contract-c1-fin", "status": "SIGNED", "signed_by": sent,
                        "jurisdiction": "CZ", "effective_date": "2027-01-20"}],
         "aag": {"regulatory": True, "participants_verified": True, "technical_feasibility": True,
                 "financing_ready": True, "most_equilibrium": True, "evidence": True, "execution_risk": True},
         "most": {"Economic": 82, "Regulatory": 90, "Operational": 75, "Network": 78, "Capital": 72,
                  "Information": 80, "Incentive": 76},
         "frictions": [{"type": "CERTIFICATION", "cost": 20000, "removal_cost": 8000, "status": "REMOVED"}],
         "outcome": {"type": "ENERGY_SAVINGS", "unit": "EUR/rok", "valuation": "IPMVP option C, normalizace na "
                     "produkci a denostupne (SYNTHETIC)", "realized": 400000, "counterfactual": 120000,
                     "incremental_cost": 80000, "activation_cost": 30000, "verified_by": "V01 (SYNTHETIC)",
                     "verification_reference": "synthetic:verification-c1", "verification_status": "VERIFIED"},
         "contributions": [
             {"participant": "M01", "type": "SUPPLY", "MC": 70000, "EV": 60000, "R": 70, "E": 85},
             {"participant": "T01", "type": "TECHNOLOGY", "MC": 60000, "EV": 50000, "R": 60, "E": 80},
             {"participant": "I01", "type": "INTEGRATION", "MC": 40000, "EV": 30000, "R": 55, "E": 75},
             {"participant": "F01", "type": "FINANCING", "MC": 30000, "EV": 20000, "R": 65, "E": 80}],
         "settle": True},
        {"key": "CASE-2", "name": "Sdilena technologie, Jihomoravsky kraj (SYNTHETIC)", "currency": "EUR",
         "expected_value": 150000,
         "evidence": {"DQ": 75, "EV": 70, "CV": 72, "DV": 68, "LV": 85},
         "participants": [{"id": p, "role": next(x["kind"] for x in participants if x["id"] == p),
                           "essential": p in ("M06", "T02", "I02"),
                           # T02 souhlas nedal: případ nesmí do ACTIVE
                           "consent_reference": None if p == "T02" else f"synthetic:consent2-{p.lower()}",
                           "confirmed": p != "T02"} for p in case2],
         "engagement": engagement(case2),
         "esn": {"A": {"price": 72, "time": 65, "responsibility": 50, "risk": 58, "flexibility": 70, "dependency": 72,
                       "benefit": 60},
                 "B": {"price": 60, "time": 70, "responsibility": 78, "risk": 70, "flexibility": 55, "dependency": 50,
                       "benefit": 74},
                 "C": {"price": 58, "time": 50, "responsibility": 62, "risk": 62, "flexibility": 82, "dependency": 78,
                       "benefit": 66}},
         "contracts": [{"type": "COOPERATION", "parties": ["M06", "I02"], "subject": "sdilena technologie",
                        "reference": "synthetic:contract-c2-coop", "status": "SIGNED", "signed_by": sent,
                        "jurisdiction": "CZ", "effective_date": "2027-02-01"}],
         "aag": {"regulatory": True, "participants_verified": True, "technical_feasibility": True,
                 "financing_ready": True, "most_equilibrium": True, "evidence": True, "execution_risk": True},
         "most": {"Economic": 74, "Regulatory": 85, "Operational": 70, "Network": 66, "Capital": 68,
                  "Information": 72, "Incentive": 60},
         "frictions": [{"type": "TRUST", "cost": 15000, "removal_cost": 25000, "status": "IDENTIFIED"}],
         "outcome": None, "contributions": [], "settle": False}]
    # V01 výsledek ověřuje, proto k němu sám nepřispívá (nezávislé ověření)
    for c in cases:
        for x in c["contributions"]:
            x["verification_status"] = "VERIFIED"
    return {"name": "ENAP pilot 30 (SYNTHETIC)", "synthetic": True, "methodology_version": "enap-1.4.0",
            "year": 2027, "participants": participants, "cases": cases}


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    path = argv[0] if argv else "data/SYNTHETIC/pilot_30.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(build(), f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
