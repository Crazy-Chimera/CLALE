"""CLALE RHE 1.4: ENAP (Economic Network Activation Protocol), offline.

Stavový automat aktivačního případu, OVI, PRI, ESN, AAG, EAV a ETF, CV a DCI, EAC-P/V/S, EAI, KPI a koncept
zprávy (EAE). Tento modul NIC NEODESÍLÁ a neobsahuje žádnou odesílací funkci: připraví jen koncept zprávy.
Odeslání zapisuje do databáze člověk, který zprávu skutečně odeslal (událost SENT_BY_HUMAN s odkazem).

Spuštění: python -m clale_core.enap --pilot data/SYNTHETIC/pilot_30.json [--store]
"""
import argparse
import hashlib
import json
import math
import sys
import uuid
from decimal import ROUND_FLOOR, Decimal

METHODOLOGY = "enap-1.4.0"
MAIN = ["DISCOVERED", "VALIDATING", "QUALIFIED", "MATCHING", "CONTACT_PENDING", "CONTACTED", "INTERESTED",
        "PARTICIPATION_CONFIRMED", "STRUCTURED", "DUE_DILIGENCE", "FINANCING_PREPARATION", "CONTRACT_PENDING",
        "APPROVED", "ACTIVE", "VERIFYING", "SETTLED", "CLOSED"]
SPECIAL = ["REJECTED", "WITHDRAWN", "SUSPENDED", "EXPIRED", "DISPUTED"]
OVI_MIN = 60.0                    # QUALIFIED jen s OVI ≥ 60 [GUESS]
OVI_PARTS = ("DQ", "EV", "CV", "DV", "LV")
PRI_INPUTS = ("economic_compatibility", "available_capacity", "geographic_compatibility", "financial_readiness",
              "technical_readiness", "information_credibility", "regulatory_eligibility")
PRI_UNKNOWN = 50.0                # chybějící veřejná informace = neutrální, ne negativní (RHE 1.4, fáze 2)
ESN_CRITERIA = ("price", "time", "responsibility", "risk", "flexibility", "dependency", "benefit")
AAG_CHECKS = ("regulatory", "participants_verified", "consents", "contract_ready", "financing_ready",
              "technical_feasibility", "most_equilibrium", "evidence", "execution_risk")
AAG_HARD = ("regulatory", "participants_verified", "consents", "contract_ready", "most_equilibrium")  # [GUESS]
MOST_DIMS = ("Economic", "Regulatory", "Operational", "Network", "Capital", "Information", "Incentive")
FRICTION_TYPES = ("CERTIFICATION", "CAPACITY", "PAYMENT_TERMS", "WORKING_CAPITAL", "INSURANCE",
                  "MISSING_INTEGRATOR", "COORDINATION_COST", "TRUST", "REGULATORY")
NS = uuid.UUID("6f1c2d1e-8a7b-4c55-9d3e-c1a1e0000014")


def transitions() -> set[tuple[str, str]]:
    """Povolené přechody; stejná tabulka je v migraci 007 (test ověřuje shodu)."""
    t = {(a, b) for a, b in zip(MAIN, MAIN[1:])}
    t.add(("VALIDATING", "DISCOVERED"))
    for s in MAIN[:13]:
        for x in ("REJECTED", "WITHDRAWN", "SUSPENDED", "EXPIRED"):
            t.add((s, x))
    t |= {("ACTIVE", "SUSPENDED"), ("ACTIVE", "DISPUTED"), ("VERIFYING", "DISPUTED"), ("SETTLED", "DISPUTED"),
          ("DISPUTED", "VERIFYING"), ("DISPUTED", "CLOSED"), ("REJECTED", "CLOSED"), ("WITHDRAWN", "CLOSED"),
          ("EXPIRED", "CLOSED"), ("SUSPENDED", "WITHDRAWN"), ("SUSPENDED", "EXPIRED")}
    t |= {("SUSPENDED", s) for s in MAIN[:14]}
    return t


TRANSITIONS = transitions()


def _num(v, what, lo=None, hi=None):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
        raise ValueError(f"{what}: not a finite number: {v!r}")
    if lo is not None and v < lo:
        raise ValueError(f"{what}: below {lo}: {v!r}")
    if hi is not None and v > hi:
        raise ValueError(f"{what}: above {hi}: {v!r}")
    return float(v)


def _floor(x: float, places: int = 2) -> float:
    q = Decimal(1).scaleb(-places)
    return float(Decimal(repr(float(x))).quantize(q, rounding=ROUND_FLOOR))


# --- indexy ------------------------------------------------------------------------------------------------
def ovi(evidence: dict) -> float:
    """OVI = průměr DQ, EV, CV, DV, LV (0–100), stejné váhy [GUESS]. Analytické hodnocení důkazů, ne právní."""
    return round(sum(_num(evidence[k], f"OVI {k}", 0, 100) for k in OVI_PARTS) / len(OVI_PARTS), 6)


def pri(inputs: dict) -> float:
    """PRI = průměr 7 vstupů; chybějící informace se počítá neutrálně (50), nikdy jako negativní."""
    vals = [PRI_UNKNOWN if inputs.get(k) is None else _num(inputs[k], f"PRI {k}", 0, 100) for k in PRI_INPUTS]
    return round(sum(vals) / len(vals), 6)


def esn(variants: dict) -> dict:
    """ESN: porovná varianty A/B/C (přímá, integrovaná, koordinovaná) v 7 kritériích. Jen návrh, žádný závazek."""
    names = {"A": "Prima spoluprace", "B": "Integrovana spoluprace", "C": "Koordinovana sit"}
    out = {}
    for k in ("A", "B", "C"):
        v = variants[k]
        sc = {c: _num(v[c], f"ESN {k}.{c}", 0, 100) for c in ESN_CRITERIA}
        out[k] = {"name": names[k], "criteria": sc, "score": round(sum(sc.values()) / len(sc), 6)}
    best = max(out, key=lambda k: (out[k]["score"], k == "B", k))
    return {"variants": out, "recommended": best, "binding": False,
            "note": "navrh ke schvaleni opravnenymi zastupci ucastniku, ne pravni zavazek"}


def aag(checks: dict) -> dict:
    """AAG: 9 kontrol. Nesplněná nepřekročitelná kontrola = BLOCKED, jiná nesplněná = CONDITIONAL_PASS."""
    missing = [c for c in AAG_CHECKS if c not in checks]
    if missing:
        raise ValueError(f"AAG: missing checks {missing}")
    unmet = [c for c in AAG_CHECKS if checks[c] is not True]
    if any(c in AAG_HARD for c in unmet):
        status = "BLOCKED"
    elif unmet:
        status = "CONDITIONAL_PASS"
    else:
        status = "PASS"
    return {"status": status, "checks": {c: checks[c] is True for c in AAG_CHECKS}, "unmet_conditions": unmet}


def eav(o: dict) -> dict:
    """EAV = V_realized − V_counterfactual − C_incremental; EAV_activation = V_realized − C_act − C_fric − V_cf."""
    r = _num(o["realized"], "realized")
    cf = _num(o["counterfactual"], "counterfactual")
    inc = _num(o["incremental_cost"], "incremental_cost", 0)
    act = _num(o.get("activation_cost", 0), "activation_cost", 0)
    fr = _num(o.get("friction_cost", 0), "friction_cost", 0)
    return {"EAV": round(r - cf - inc, 6), "EAV_activation": round(r - act - fr - cf, 6)}


def cv(c: dict) -> float:
    """CV_i = f(MC, EV, R, E), stejné váhy [GUESS]: peněžní základ (MC⁺ + EV)/2 × kvalita (R + E)/200."""
    mc = _num(c["MC"], "MC")
    ev = _num(c["EV"], "EV", 0)
    r = _num(c["R"], "R", 0, 100)
    e = _num(c["E"], "E", 0, 100)
    return (max(mc, 0.0) + ev) / 2.0 * (r + e) / 200.0


def dci(contribs: list[dict], eav_value: float) -> list[dict]:
    """DCI: příspěvky k jednomu výsledku dohromady nikdy nepřekročí EAV⁺; stejný účastník a typ jen jednou."""
    keys = [(c["participant"], c["type"]) for c in contribs]
    if len(keys) != len(set(keys)):
        raise ValueError("DCI: the same participant and contribution type twice")
    raw = [cv(c) for c in contribs]
    cap = max(eav_value, 0.0)
    total = sum(raw)
    scale = cap / total if total > cap else 1.0
    return [dict(c, CV=_floor(x * scale), scaled=scale < 1.0) for c, x in zip(contribs, raw)]


def eai(most: dict, blockers: dict) -> dict:
    """EAI: blokující podmínky (právní nepřípustnost, chybějící souhlas, konflikt důkazů) mimo průměr."""
    dims = {d: _num(most[d], f"MOST {d}", 0, 100) for d in MOST_DIMS}
    blocked = sorted(k for k, v in blockers.items() if v)
    return {"dimensions": dims, "blocking": blocked, "EAI": 0.0 if blocked else round(sum(dims.values()) / 7, 6),
            "status": "BLOCKED" if blocked else "OK"}


def eae_draft(pilot: dict, case: dict, participant: dict, ovi_value: float) -> dict:
    """Koncept zprávy (EAE) se všemi 7 náležitostmi. Jen text ke kontrole člověkem; nic se neodesílá."""
    ev = case["evidence"]
    verified = [k for k in OVI_PARTS if ev[k] >= 75]
    return {"prepared_by": "CLALE ENAP (koncept, neodeslano)",
            "why_contacted": f"role {participant['role']} v pripadu {case['name']}",
            "data_used": ["verejne a opravnene poskytnute udaje", f"OVI {ovi_value}"],
            "verified": verified,
            "assumptions": [k for k in OVI_PARTS if k not in verified] + ["ocekavana hodnota je odhad"],
            "expected_cooperation": f"provereni moznosti spoluprace v roli {participant['role']}",
            "how_to_respond": "odpovedi zajem / nezajem; bez odpovedi se nic nedeje a nic neplati",
            "status": "DRAFT_NOT_SENT"}


def friction_code(year: int, case_key: str, i: int) -> str:
    return f"FRICTION-{year:04d}-{hashlib.sha256(f'{case_key}|{i}'.encode()).hexdigest()[:8].upper()}"


def etf(pilot: dict, case: dict) -> list[dict]:
    out = []
    for i, f in enumerate(case.get("frictions", [])):
        if f["type"] not in FRICTION_TYPES:
            raise ValueError(f"unknown friction type {f['type']}")
        cost = _num(f["cost"], "friction cost", 0)
        rem = _num(f["removal_cost"], "removal cost", 0)
        out.append({"friction_id": friction_code(pilot["year"], case["key"], i), "type": f["type"],
                    "friction_cost": cost, "removal_cost": rem, "status": f["status"],
                    "worth_removing": rem < cost})
    return out


# --- průchod případu -----------------------------------------------------------------------------------------
def _check_transition(path: list[str], to: str) -> None:
    if (path[-1], to) not in TRANSITIONS:
        raise ValueError(f"transition {path[-1]} -> {to} is not allowed")


def simulate(pilot: dict, case: dict) -> dict:
    """Projde případ stavovým automatem podle syntetických událostí. Kde chybí podmínka, případ se zastaví."""
    allp = {p["id"]: p for p in pilot["participants"]}
    path, stop = ["DISCOVERED"], None

    def go(to):
        _check_transition(path, to)
        path.append(to)

    o = ovi(case["evidence"])
    go("VALIDATING")
    if o < OVI_MIN:
        return {"path": path, "stopped_before": "QUALIFIED", "reason": f"OVI {o} < {OVI_MIN}", "OVI": o}
    for s in ("QUALIFIED", "MATCHING", "CONTACT_PENDING"):
        go(s)
    parts = case["participants"]
    pri_vals = {p["id"]: pri(allp[p["id"]]["pri_inputs"]) for p in parts}
    drafts = {p["id"]: eae_draft(pilot, case, p, o) for p in parts}
    sent = [e for e in case["engagement"] if e.get("sent_by_human") and e.get("communication_reference")]
    res = {"OVI": o, "PRI": pri_vals, "drafts": drafts, "ESN": esn(case["esn"]), "ETF": etf(pilot, case)}
    if not sent:
        return dict(res, path=path, stopped_before="CONTACTED", reason="no message sent by a human")
    go("CONTACTED")
    sent_to = {e["participant"] for e in sent}
    if not any(e.get("response") == "INTERESTED" and e.get("response_reference") and e["participant"] in sent_to
               for e in case["engagement"]):
        return dict(res, path=path, stopped_before="INTERESTED", reason="no interested response")
    go("INTERESTED")
    if not any(p["confirmed"] for p in parts):
        return dict(res, path=path, stopped_before="PARTICIPATION_CONFIRMED", reason="nobody confirmed")
    for s in ("PARTICIPATION_CONFIRMED", "STRUCTURED", "DUE_DILIGENCE", "FINANCING_PREPARATION", "CONTRACT_PENDING"):
        go(s)
    if not any(c["status"] == "SIGNED" for c in case["contracts"]):
        return dict(res, path=path, stopped_before="APPROVED", reason="no signed contract")
    go("APPROVED")
    essential = [p for p in parts if p["essential"]]
    consents_ok = bool(essential) and all(p["consent_reference"] and p["confirmed"] for p in essential)
    checks = dict(case["aag"], consents=consents_ok,
                  contract_ready=any(c["status"] == "SIGNED" for c in case["contracts"]))
    gate = aag(checks)
    integrity = eai(case["most"], {"legal_inadmissibility": not checks["regulatory"],
                                   "missing_consent": not consents_ok,
                                   "evidence_conflict": not checks["evidence"]})
    res.update(AAG=gate, EAI=integrity)
    if gate["status"] != "PASS":
        return dict(res, path=path, stopped_before="ACTIVE",
                    reason=f"AAG {gate['status']}: {', '.join(gate['unmet_conditions'])}")
    go("ACTIVE")
    out = case.get("outcome")
    if not out:
        return dict(res, path=path, stopped_before="VERIFYING", reason="no outcome yet")
    go("VERIFYING")
    friction_cost = sum(f["friction_cost"] for f in res["ETF"])
    values = eav(dict(out, friction_cost=friction_cost))
    res.update(outcome=dict(out, friction_cost=friction_cost, **values))
    # kredity jen z ověřeného výsledku a jen za ověřené příspěvky (invariant 14)
    if out.get("verification_status") != "VERIFIED" or not out.get("verified_by") \
            or not out.get("verification_reference"):
        return dict(res, contributions=[], credits=[], path=path, stopped_before="SETTLED",
                    reason=f"outcome not verified ({out.get('verification_status')})")
    contribs = dci(case["contributions"], values["EAV"])
    credits = [{"participant": c["participant"], "type": c["type"], "EAC-P": c["CV"], "EAC-V": c["CV"]}
               for c in contribs if c.get("verification_status") == "VERIFIED"]
    res.update(contributions=contribs, credits=credits)
    if not case.get("settle"):
        return dict(res, path=path, stopped_before="SETTLED", reason="not settled")
    go("SETTLED")
    go("CLOSED")
    return dict(res, path=path, stopped_before=None, reason=None)


def kpi(results: list[dict]) -> dict:
    """KPI z oddílu XII nad případy pilotu (podíly 0–100)."""
    def reached(r, s):
        return s in r["path"]

    def share(a, b):
        return round(100.0 * a / b, 6) if b else None
    n = len(results)
    contacted = sum(reached(r, "CONTACTED") for r in results)
    interested = sum(reached(r, "INTERESTED") for r in results)
    confirmed = sum(reached(r, "PARTICIPATION_CONFIRMED") for r in results)
    structured = sum(reached(r, "STRUCTURED") for r in results)
    active = sum(reached(r, "ACTIVE") for r in results)
    verified = sum(1 for r in results if (r.get("outcome") or {}).get("verification_status") == "VERIFIED")
    pris = [v for r in results for v in r.get("PRI", {}).values()]
    return {"OVI": round(sum(r["OVI"] for r in results) / n, 6) if n else None,
            "PRI": round(sum(pris) / len(pris), 6) if pris else None,
            "EAE": share(interested, contacted), "ENR": share(confirmed, interested),
            "SCR": share(structured, confirmed), "ACR": share(active, n), "EVR": share(verified, active),
            "EAV": round(sum(r["outcome"]["EAV"] for r in results if r.get("outcome")), 6),
            "phase_steps": {r["key"]: len(r["path"]) - 1 for r in results}}


def validate(pilot: dict) -> None:
    ids = [p["id"] for p in pilot["participants"]]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate participant id")
    if pilot.get("synthetic") is not True:
        raise ValueError("T-001 runs only on data marked synthetic")
    known = set(ids)
    keys = [c["key"] for c in pilot["cases"]]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate case key")
    for c in pilot["cases"]:
        cp = [p["id"] for p in c["participants"]]
        if len(cp) != len(set(cp)) or not set(cp) <= known:
            raise ValueError(f"{c['key']}: unknown or duplicate participant")
        for e in c["engagement"]:
            if e["participant"] not in cp:
                raise ValueError(f"{c['key']}: engagement with a non-participant {e['participant']}")
        for x in c.get("contributions", []):
            if x["participant"] not in cp:
                raise ValueError(f"{c['key']}: contribution of a non-participant {x['participant']}")


def run(pilot: dict) -> dict:
    validate(pilot)
    results = [dict(simulate(pilot, c), key=c["key"], name=c["name"]) for c in pilot["cases"]]
    return {"model_version": METHODOLOGY, "synthetic": True, "cases": results, "KPI": kpi(results),
            "input_sha256": hashlib.sha256(json.dumps(pilot, sort_keys=True, ensure_ascii=False).encode())
            .hexdigest()}


# --- databáze -------------------------------------------------------------------------------------------------
def _uid(*parts) -> uuid.UUID:
    return uuid.uuid5(NS, json.dumps([str(x) for x in parts], ensure_ascii=False))


def _d(x):
    return None if x is None else Decimal(repr(float(x)))


def _actor(con, actor: str, reason: str = "") -> None:
    con.execute("SELECT set_config('clale.actor', %s, true), set_config('clale.reason', %s, true)", (actor, reason))


def transition(con, case_id, to: str, actor: str, reason: str = "") -> None:
    """Jediná cesta ke změně stavu: databáze přechod ověří a zapíše do auditní historie."""
    _actor(con, actor, reason)
    con.execute("UPDATE activation_cases SET status = %s WHERE id = %s", (to, case_id))


def store(con, pilot: dict, out: dict, actor: str = "clale-enap (SYNTHETIC pilot)") -> dict:
    """Projde případy v databázi stejnými kroky jako simulate(). Databáze sama hlídá invarianty 16–19."""
    from psycopg.types.json import Jsonb
    allp = {p["id"]: p for p in pilot["participants"]}
    h = out["input_sha256"]
    mv = pilot.get("methodology_version", METHODOLOGY)
    ids = {}
    for case, r in zip(pilot["cases"], out["cases"]):
        cid = _uid("case", h, case["key"])
        if con.execute("SELECT 1 FROM activation_cases WHERE id = %s", (cid,)).fetchone():
            ids[case["key"]] = cid
            continue
        _actor(con, actor, "case created")
        con.execute("INSERT INTO activation_cases (id, opportunity_id, case_name, expected_value, currency, "
                    "methodology_version, synthetic) VALUES (%s,%s,%s,%s,%s,%s,TRUE)",
                    (cid, _uid("opportunity", h, case["key"]), case["name"], _d(case["expected_value"]),
                     case["currency"], mv))
        path = r["path"]
        pid = {}

        def go(to, why=""):
            transition(con, cid, to, actor, why)

        go("VALIDATING", "opportunity validation")
        con.execute("UPDATE activation_cases SET validation_score = %s WHERE id = %s", (_d(r["OVI"]), cid))
        if "QUALIFIED" not in path:
            ids[case["key"]] = cid
            continue
        for s in ("QUALIFIED", "MATCHING"):
            go(s)
        for p in case["participants"]:
            pid[p["id"]] = _uid("participant", cid, p["id"])
            con.execute("INSERT INTO enap_participants (id, activation_case_id, entity_id, external_ref, "
                        "economic_role, essential) VALUES (%s,%s,%s,%s,%s,%s)",
                        (pid[p["id"]], cid, _uid("entity", p["id"]), p["id"], p["role"], p["essential"]))
        go("CONTACT_PENDING")
        for p in case["participants"]:
            con.execute("INSERT INTO engagement_events (activation_case_id, participant_id, event_type, draft) "
                        "VALUES (%s,%s,'DRAFT_PREPARED',%s)", (cid, pid[p["id"]], Jsonb(r["drafts"][p["id"]])))
        for f in r["ETF"]:
            con.execute("INSERT INTO activation_frictions (friction_code, activation_case_id, friction_type, "
                        "friction_cost, removal_cost, currency, status) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                        (f["friction_id"], cid, f["type"], _d(f["friction_cost"]), _d(f["removal_cost"]),
                         case["currency"], f["status"]))
        if "CONTACTED" in path:
            # syntetické záznamy o odeslání člověkem: v pilotu nikdo nic neodeslal (odkaz synthetic:…)
            # záznam o odeslání zapisuje ten člověk, který zprávu poslal (actor = sent_by), nikdy kód
            sent_to = set()
            for e in case["engagement"]:
                if not (e.get("sent_by_human") and e.get("communication_reference")):
                    continue              # bez údajů o odeslání se nic nezapisuje
                sent_to.add(e["participant"])
                _actor(con, e["sent_by_human"], "message sent by a human (SYNTHETIC record)")
                con.execute("INSERT INTO engagement_events (activation_case_id, participant_id, event_type, sent_by, "
                            "communication_reference) VALUES (%s,%s,'SENT_BY_HUMAN',%s,%s)",
                            (cid, pid[e["participant"]], e["sent_by_human"], e["communication_reference"]))
            go("CONTACTED", "messages sent by a human (SYNTHETIC record)")
        if "INTERESTED" in path:
            for e in case["engagement"]:
                if e["participant"] not in sent_to or not (e.get("response") and e.get("response_reference")):
                    continue              # odpověď jen od toho, komu člověk zprávu poslal, a jen s odkazem
                con.execute("INSERT INTO engagement_events (activation_case_id, participant_id, event_type, "
                            "response_status, communication_reference) VALUES (%s,%s,'RESPONSE_RECORDED',%s,%s)",
                            (cid, pid[e["participant"]], e["response"], e["response_reference"]))
            go("INTERESTED")
        if "PARTICIPATION_CONFIRMED" in path:
            _actor(con, actor, "participation and consent")
            for p in case["participants"]:
                con.execute("UPDATE enap_participants SET engagement_status = 'INTERESTED', "
                            "participation_status = %s, consent_status = %s, consent_reference = %s WHERE id = %s",
                            ("CONFIRMED" if p["confirmed"] else "CANDIDATE",
                             "GRANTED" if p["consent_reference"] else "NONE", p["consent_reference"], pid[p["id"]]))
            for s in ("PARTICIPATION_CONFIRMED", "STRUCTURED", "DUE_DILIGENCE", "FINANCING_PREPARATION",
                      "CONTRACT_PENDING"):
                go(s)
        for c in case["contracts"] if "CONTRACT_PENDING" in path else []:
            con.execute("INSERT INTO contractual_records (activation_case_id, contract_type, parties, subject, "
                        "document_reference, contract_status, signed_by, jurisdiction, effective_date) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        (cid, c["type"], c["parties"], c["subject"], c["reference"], c["status"], c.get("signed_by"),
                         c["jurisdiction"], c.get("effective_date")))
        if "APPROVED" in path:
            go("APPROVED")
            g = r["AAG"]
            con.execute("INSERT INTO enap_approvals (activation_case_id, approval_type, status, checks, "
                        "unmet_conditions, methodology_version) VALUES (%s,'AAG',%s,%s,%s,%s)",
                        (cid, g["status"], Jsonb(g["checks"]), g["unmet_conditions"], mv))
        if "ACTIVE" in path:
            go("ACTIVE", "AAG PASS and consents")
        if r.get("outcome"):
            go("VERIFYING")
            o = r["outcome"]
            oid = _uid("outcome", cid)
            ok = o.get("verification_status") == "VERIFIED"
            con.execute("INSERT INTO economic_outcomes (id, activation_case_id, outcome_type, realized_value, "
                        "counterfactual_value, incremental_cost, activation_cost, friction_cost, currency, unit, "
                        "valuation_method, methodology_version, verification_status, verified_by, "
                        "verification_reference, verified_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,"
                        "%s,%s,%s,CASE WHEN %s THEN NOW() END)",
                        (oid, cid, o["type"], _d(o["realized"]), _d(o["counterfactual"]), _d(o["incremental_cost"]),
                         _d(o["activation_cost"]), _d(o["friction_cost"]), case["currency"], o["unit"],
                         o["valuation"], mv, o.get("verification_status"), o.get("verified_by"),
                         o.get("verification_reference"), ok))
        if r.get("outcome") and r.get("credits") is not None and r.get("contributions"):
            o = r["outcome"]
            oid = _uid("outcome", cid)
            con.execute("INSERT INTO enap_approvals (activation_case_id, approval_type, status, "
                        "evidence_reference, methodology_version) VALUES (%s,'VERIFICATION','APPROVED',%s,%s)",
                        (cid, o["verification_reference"], mv))
            for c in r["contributions"]:
                kid = _uid("contribution", oid, c["participant"], c["type"])
                con.execute("INSERT INTO outcome_contributions (id, activation_case_id, economic_outcome_id, "
                            "participant_id, contribution_type, marginal_contribution, evidenced_impact, "
                            "responsibility_risk, evidence_quality, measured_contribution, evidence_reference, "
                            "verification_status, methodology_version) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                            (kid, cid, oid, pid[c["participant"]], c["type"], _d(c["MC"]), _d(c["EV"]), _d(c["R"]),
                             _d(c["E"]), _d(c["CV"]), o["verification_reference"], c.get("verification_status", "UNVERIFIED"), mv))
                if c.get("verification_status") != "VERIFIED":
                    continue
                for t, st in (("EAC-P", "PROVISIONAL"), ("EAC-V", "VERIFIED")):
                    con.execute("INSERT INTO enap_credits (id, contribution_id, credit_type, "
                                "credit_amount, credit_status, methodology_version) VALUES (%s,%s,%s,%s,%s,%s)",
                                (_uid("credit", kid, t), kid, t, _d(c["CV"]), st, mv))
                if case.get("settle"):
                    con.execute("INSERT INTO settlement_records (credit_id, settlement_type, settlement_reference, "
                                "settlement_status, settled_at) VALUES (%s,'INTERNAL_RECORD',%s,'COMPLETED',NOW())",
                                (_uid("credit", kid, "EAC-V"), f"synthetic:settlement-{case['key'].lower()}"))
                    con.execute("INSERT INTO enap_credits (id, contribution_id, credit_type, "
                                "credit_amount, credit_status, methodology_version) "
                                "VALUES (%s,%s,'EAC-S',%s,'SETTLED',%s)",
                                (_uid("credit", kid, "EAC-S"), kid, _d(c["CV"]), mv))
        for s in ("SETTLED", "CLOSED"):
            if s in path:
                go(s)
        ids[case["key"]] = cid
    con.commit()
    return ids


def audit(con, case_id) -> list[dict]:
    return [{"from": r["from_status"], "to": r["to_status"], "actor": r["actor"], "reason": r["reason"]}
            for r in con.execute("SELECT from_status, to_status, actor, reason FROM activation_case_history "
                                 "WHERE activation_case_id = %s ORDER BY id", (case_id,)).fetchall()]


PHASES = (("DISCOVERED", "CONTACTED"), ("CONTACTED", "INTERESTED"), ("INTERESTED", "STRUCTURED"),
          ("STRUCTURED", "APPROVED"), ("APPROVED", "ACTIVE"), ("ACTIVE", "SETTLED"))


def phase_durations(con, case_id) -> dict:
    """Doba mezi fázemi (oddíl XII) v sekundách z auditní historie; None, když fáze nenastala."""
    first = {}
    for r in con.execute("SELECT to_status, min(changed_at) AS t FROM activation_case_history "
                         "WHERE activation_case_id = %s GROUP BY to_status", (case_id,)).fetchall():
        first[r["to_status"]] = r["t"]
    return {f"{a}->{b}": (first[b] - first[a]).total_seconds() if a in first and b in first else None
            for a, b in PHASES}


def eac_export(con, case_id) -> list[dict]:
    """Export kreditů jen přes pohled eac_report: EAC-P nikdy nenese ověřenou hodnotu (inv. 19)."""
    return [{"type": r["credit_type"], "label": r["label"],
             "verified_amount": None if r["verified_amount"] is None else float(r["verified_amount"]),
             "provisional_amount": None if r["provisional_amount"] is None else float(r["provisional_amount"])}
            for r in con.execute("SELECT credit_type, label, verified_amount, provisional_amount FROM eac_report "
                                 "WHERE activation_case_id = %s ORDER BY credit_type, id", (case_id,)).fetchall()]


def report(out: dict) -> dict:
    """Výstup pro člověka: EAC-P je vždy označený jako předběžný, nikdy jako ověřená hodnota."""
    cases = []
    for r in out["cases"]:
        c = {k: r.get(k) for k in ("key", "name", "path", "stopped_before", "reason", "OVI", "AAG", "EAI", "ESN",
                                   "ETF", "outcome")}
        c["contributions"] = r.get("contributions", [])
        # auditní stopa i bez databáze: každý přechod s aktérem a důvodem (bez --store se nic neukládá)
        c["audit"] = [{"from": f, "to": t, "actor": "clale-enap (SYNTHETIC simulation, not stored)",
                       "reason": "simulated transition"} for f, t in zip(r["path"], r["path"][1:])]
        if r.get("stopped_before"):
            c["audit"].append({"from": r["path"][-1], "to": r["stopped_before"], "actor": None,
                               "reason": f"blocked: {r.get('reason')}"})
        c["credits"] = [{"participant": x["participant"], "type": x["type"],
                         "EAC-P": {"amount": x["EAC-P"], "label": "PROVISIONAL – NOT A VERIFIED ECONOMIC VALUE"},
                         "EAC-V": {"amount": x["EAC-V"], "label": "VERIFIED"}} for x in r.get("credits", [])]
        cases.append(c)
    return {"model_version": out["model_version"], "synthetic": True, "cases": cases, "KPI": out["KPI"],
            "note": "nic nebylo odeslano; zpravy jsou jen koncepty, odeslani zapisuje clovek"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="CLALE ENAP (RHE 1.4), offline – nic neodesílá")
    ap.add_argument("--pilot", required=True)
    ap.add_argument("--store", action="store_true")
    ap.add_argument("--dsn")
    a = ap.parse_args(argv)
    with open(a.pilot, encoding="utf-8") as f:
        pilot = json.load(f)
    out = run(pilot)
    rep = report(out)
    if a.store:
        from clale_core import pg
        with pg.connect(a.dsn) as con:
            pg.migrate(con)
            ids = store(con, pilot, out)
            for c in rep["cases"]:
                c["audit"] = audit(con, ids[c["key"]])
                c["eac_export"] = eac_export(con, ids[c["key"]])
                c["phase_durations_s"] = phase_durations(con, ids[c["key"]])
    json.dump(rep, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
