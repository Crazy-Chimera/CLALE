"""ENOE – Economic Network Optimization Engine (RHE 1.2, oddíly III–IX). Offline, deterministické.

Moduly: ENOE (MILP x_ijkt, y_ij, z_jp, cíl min Z, omezení A–F), MSO + SDI, ADO + DAgI, MOST SEI, NNV, Φ(G).
Výchozí volby [GUESS] jsou v konstantách níže a v účtence.

CLI: python -m clale_core.enoe --scenario data/SYNTHETIC/enoe_msoexample.json [--store] [--dsn ...]
     python -m clale_core.enoe --ado data/SYNTHETIC/enoe_ado_example.json
"""
import argparse
import hashlib
import json
import sys
import uuid
from collections import defaultdict

MODEL_VERSION = "enoe-1.2.0"
RE_MIN = 60.0                                      # [GUESS] zadání v4
EPS = 1e-6
# riziko dodavatele -> risk_score 0–100 [GUESS]
RISK_LEVELS = {"VERY_LOW": 5.0, "LOW": 15.0, "MEDIUM": 40.0, "HIGH": 75.0, "VERY_HIGH": 95.0}
RISK_WEIGHT = 0.4                                  # C_risk na jednotku = cena · risk/100 · RISK_WEIGHT [GUESS]
MOST_W = {"EE": 0.2, "RE": 0.2, "FE": 0.2, "OE": 0.2, "IE": 0.2}      # SEI [GUESS]
DAGI_W = {"S_d": 0.2, "C_s": 0.2, "G_c": 0.2, "T_c": 0.2, "R_c": 0.2}  # DAgI [GUESS]
ADO_LEGAL_CHECKS = ("competition_law", "public_procurement", "conflict_of_interest", "confidential_information")
DEMAND_STATUSES = ("CONFIRMED", "SCENARIO", "PREDICTED")


# --- MSO: Supplier Dependency Index ---------------------------------------------------------------------
def sdi(quantities) -> float:
    """SDI = 100 · Σ s_j² (Herfindahl podílů dodavatelů). Jeden dodavatel = 100."""
    q = [float(x) for x in quantities if float(x) > EPS]
    total = sum(q)
    if total <= 0:
        return 0.0
    return round(100.0 * sum((x / total) ** 2 for x in q), 6)


# --- MOST EQUILIBRIUM ---------------------------------------------------------------------------------------
def most_equilibrium(scores: dict, re_min: float = RE_MIN) -> dict:
    """SEI = vážený průměr EE, RE, FE, OE, IE. RE < RE_min ⇒ BLOCK vždy (invariant 11)."""
    for k in MOST_W:
        v = scores[k]
        if not 0 <= v <= 100:
            raise ValueError(f"{k} out of range 0-100: {v}")
    sei = round(sum(MOST_W[k] * scores[k] for k in MOST_W), 6)
    return {"SEI": sei, "blocked": scores["RE"] < re_min, "re_min": re_min}


# --- NNV a Φ(G) -------------------------------------------------------------------------------------------
def nnv(buyer_values, v_synergy: float, c_implementation: float, c_risk: float) -> float:
    """NNV = Σ V_i + V_synergy − C_implementation − C_risk (nediskontováno; „NPV“ z RHE 1.2)."""
    return round(sum(buyer_values) + v_synergy - c_implementation - c_risk, 6)


def phi(edge_values, synergy_values, network_value=None) -> dict:
    """Φ(G) = Σ V_e + Σ V_s + V_network bez dvojího započtení.

    Každá položka je {"key", "value"}; key označuje podkladovou úsporu nebo tržbu. Stejný key se započte
    jednou; stejný key s jinou hodnotou je chyba (nejde rozhodnout, která platí).
    """
    seen: dict[str, float] = {}
    dropped = []
    items = list(edge_values) + list(synergy_values) + ([network_value] if network_value else [])
    for it in items:
        key, val = str(it["key"]), float(it["value"])
        if key in seen:
            if abs(seen[key] - val) > EPS:
                raise ValueError(f"conflicting values for {key}: {seen[key]} vs {val}")
            dropped.append(key)
            continue
        seen[key] = val
    return {"phi": round(sum(seen.values()), 6), "double_counted_removed": sorted(dropped)}


# --- ADO: agregace poptávky -----------------------------------------------------------------------------
def _tier_price(tiers, qty: float) -> float:
    price = None
    for t in sorted(tiers, key=lambda t: t["min_qty"]):
        if qty + EPS >= t["min_qty"]:
            price = float(t["unit_price"])
    if price is None:
        raise ValueError(f"no price tier for quantity {qty}")
    return price


def _mode(values):
    counts = defaultdict(int)
    for v in values:
        counts[v] += 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0])))[0][0]


def ado(members: list[dict], tiers: list[dict]) -> dict:
    """Aggregated Demand Opportunity. Nikdy nepotvrzuje společnou objednávku (stav POTENTIAL).

    member: {"id", "category", "quantity", "region", "periods": [...], "legal_ok": bool}
    """
    if not members:
        raise ValueError("ADO needs members")
    cat = _mode(m["category"] for m in members)
    region = _mode(m["region"] for m in members)
    same = [m for m in members if m["category"] == cat]
    total = sum(float(m["quantity"]) for m in same)
    top_tier = max(float(t["min_qty"]) for t in tiers)
    periods = [set(m["periods"]) for m in members]
    union = set().union(*periods)
    f = {
        "S_d": len(same) / len(members),
        "C_s": min(1.0, total / top_tier) if top_tier > 0 else 1.0,
        "G_c": sum(m["region"] == region for m in members) / len(members),
        "T_c": len(set.intersection(*periods)) / len(union) if union else 0.0,
        "R_c": sum(bool(m.get("legal_ok")) for m in members) / len(members),
    }
    dagi = round(100.0 * sum(DAGI_W[k] * f[k] for k in DAGI_W), 6)
    individual = sum(float(m["quantity"]) * _tier_price(tiers, float(m["quantity"])) for m in same)
    agg_price = _tier_price(tiers, total)
    aggregated = total * agg_price
    savings = individual - aggregated
    orders = [{"member": m["id"], "quantity": float(m["quantity"]),
               "unit_price": agg_price, "cost": round(float(m["quantity"]) * agg_price, 6),
               "savings_share": round(savings * float(m["quantity"]) / total, 6) if total else 0.0}
              for m in sorted(same, key=lambda m: m["id"])]
    return {
        "category": cat, "members": [m["id"] for m in sorted(same, key=lambda m: m["id"])],
        "excluded_members": sorted(m["id"] for m in members if m["category"] != cat),
        "total_quantity": total, "factors": {k: round(v, 6) for k, v in f.items()}, "DAgI": dagi,
        "individual_cost": round(individual, 6), "aggregated_cost": round(aggregated, 6),
        "savings": round(savings, 6), "separate_orders": orders,
        "status": "POTENTIAL",                    # agregace ≠ společná objednávka ani společná zakázka
        "legal_review_required": True, "legal_checks": list(ADO_LEGAL_CHECKS),
    }


# --- ENOE: MILP ----------------------------------------------------------------------------------------
def _risk_score(s: dict) -> float:
    if "risk_score" in s:
        r = float(s["risk_score"])
    else:
        r = RISK_LEVELS[s["risk"]]
    if not 0 <= r <= 100:
        raise ValueError(f"risk_score out of range: {r}")
    return r


def _validate(p: dict) -> None:
    buyers = {b["id"] for b in p["buyers"]}
    sups = {s["id"] for s in p["suppliers"]}
    if buyers & sups and not p.get("allow_dual_roles", True):
        raise ValueError("dual roles not allowed")
    for d in p["demand"]:
        if d["buyer"] not in buyers:
            raise ValueError(f"unknown buyer {d['buyer']}")
        if d["status"] not in DEMAND_STATUSES:
            raise ValueError(f"unknown demand status {d['status']}")
        if float(d["quantity"]) < 0:
            raise ValueError("negative demand")
    for c in p["capacity"]:
        if c["supplier"] not in sups:
            raise ValueError(f"unknown supplier {c['supplier']}")
        if float(c["quantity"]) < 0:
            raise ValueError("negative capacity")
        if c.get("capacity_class") == "C2" and not c.get("confirmed_by_supplier"):
            raise ValueError("C2 capacity without confirmed_by_supplier")
    for l in p["links"]:
        if l["buyer"] not in buyers or l["supplier"] not in sups:
            raise ValueError(f"link with unknown party {l}")
        if l["legal"] not in (0, 1):
            raise ValueError("legal must be 0 or 1")


def solve(p: dict, include=("CONFIRMED",)) -> dict:
    """Vyřeší MILP ENOE. include = stavy poptávky v omezení A; bez PREDICTED/SCENARIO jde o potvrzenou poptávku."""
    from ortools.linear_solver import pywraplp

    _validate(p)
    include = tuple(include)
    label = "CONFIRMED_DEMAND" if set(include) <= {"CONFIRMED"} else "SCENARIO"
    sup = {s["id"]: s for s in p["suppliers"]}
    buyers = {b["id"]: b for b in p["buyers"]}
    price = {(r["supplier"], r["category"]): float(r["unit_price"]) for r in p["prices"]}
    cap = {(c["supplier"], c["category"], c["period"]): float(c["quantity"]) for c in p["capacity"]}
    cap_class = {(c["supplier"], c["category"], c["period"]): c.get("capacity_class", "C0") for c in p["capacity"]}
    link = {(l["buyer"], l["supplier"]): l for l in p["links"]}
    D = defaultdict(float)
    excluded = defaultdict(float)
    for d in p["demand"]:
        key = (d["buyer"], d["category"], d["period"])
        if d["status"] in include:
            D[key] += float(d["quantity"])
        else:
            excluded[d["status"]] += float(d["quantity"])
    risk = {j: _risk_score(s) for j, s in sup.items()}
    risk_w = float(p.get("risk_weight", RISK_WEIGHT))
    min_lot = float(p.get("min_lot", 1.0))
    budget = p.get("budget")
    shortfall_penalty = p.get("shortfall_penalty")       # C_capacity; None = omezení A je tvrdé

    solver = pywraplp.Solver.CreateSolver("SCIP")
    solver.SetNumThreads(1)
    pairs = sorted(link)
    y, x, short = {}, {}, {}
    for (i, j) in pairs:
        l = link[(i, j)]
        # D: y_ij ≤ L_ij jako tvrdá mez proměnné (právní zákaz se nepenalizuje, vylučuje)
        y[(i, j)] = solver.IntVar(0, 1 if l["legal"] == 1 else 0, f"y|{i}|{j}")
    for (i, k, t), dem in sorted(D.items()):
        for (ii, j) in pairs:
            if ii != i or (j, k) not in price or (j, k, t) not in cap:
                continue
            # C: x ≤ M·y, M = min(D, C)
            m = min(dem, cap[(j, k, t)])
            x[(i, j, k, t)] = solver.NumVar(0, m, f"x|{i}|{j}|{k}|{t}")
            solver.Add(x[(i, j, k, t)] <= m * y[(i, j)])
        if shortfall_penalty is not None:
            short[(i, k, t)] = solver.NumVar(0, dem, f"u|{i}|{k}|{t}")
    # A: pokrytí potvrzené (nebo scénářové) poptávky
    for (i, k, t), dem in D.items():
        terms = [v for (ii, j, kk, tt), v in x.items() if (ii, kk, tt) == (i, k, t)]
        solver.Add(sum(terms) + short.get((i, k, t), 0) >= dem)
    # B: kapacita dodavatele
    for (j, k, t), c in cap.items():
        terms = [v for (i, jj, kk, tt), v in x.items() if (jj, kk, tt) == (j, k, t)]
        if terms:
            solver.Add(sum(terms) <= c)
    # min. dodávka aktivního vztahu a strop podílu jednoho dodavatele (MSO)
    for (i, j) in pairs:
        flow = [v for (ii, jj, _, _), v in x.items() if (ii, jj) == (i, j)]
        solver.Add(sum(flow) >= min_lot * y[(i, j)])
        share = buyers[i].get("max_supplier_share")
        if share is not None:
            tot = sum(dem for (ii, _, _), dem in D.items() if ii == i)
            solver.Add(sum(flow) <= float(share) * tot)
    # E: minimální diverzifikace
    for i, b in buyers.items():
        n = int(b.get("min_suppliers", 0))
        if n and any(ii == i for (ii, _, _) in D):
            solver.Add(sum(y[(ii, j)] for (ii, j) in pairs if ii == i) >= n)
    # projekty: z_jp ≤ y_ij pro každého odběratele projektu
    z = {}
    for pr in p.get("projects", []):
        for j, v in sorted(pr.get("synergy_value", {}).items()):
            z[(j, pr["id"])] = solver.IntVar(0, 1, f"z|{j}|{pr['id']}")
            for i in pr["buyers"]:
                solver.Add(z[(j, pr["id"])] <= (y[(i, j)] if (i, j) in y else 0))
    syn_val = {(j, pr["id"]): float(v) for pr in p.get("projects", []) for j, v in pr.get("synergy_value", {}).items()}

    def unit_cost(i, j, k):
        return price[(j, k)] + float(link[(i, j)].get("transport_cost_per_unit", 0.0))

    c_purchase = sum(price[(j, k)] * v for (i, j, k, t), v in x.items())
    c_transport = sum(float(link[(i, j)].get("transport_cost_per_unit", 0.0)) * v for (i, j, k, t), v in x.items())
    c_activation = sum(float(link[p_].get("activation_cost", 0.0)) * y[p_] for p_ in pairs)
    c_regulatory = sum(float(link[p_].get("regulatory_cost", 0.0)) * y[p_] for p_ in pairs)
    c_risk = sum(price[(j, k)] * risk[j] / 100.0 * risk_w * v for (i, j, k, t), v in x.items())
    c_capacity = sum(float(shortfall_penalty) * u for u in short.values()) if short else 0
    c_synergy = sum(syn_val[key] * v for key, v in z.items())
    # F: rozpočet
    if budget is not None:
        solver.Add(c_purchase + c_transport + c_activation + c_regulatory <= float(budget))
    solver.Minimize(c_purchase + c_transport + c_activation + c_risk + c_capacity + c_regulatory - c_synergy)
    status = solver.Solve()
    base = {"model_version": MODEL_VERSION, "label": label, "included_demand": list(include),
            "excluded_demand": dict(sorted(excluded.items())), "total_demand": round(sum(D.values()), 6),
            "supplier_risk": {j: {"level": sup[j].get("risk"), "risk_score": risk[j]} for j in sorted(sup)}}
    if status not in (pywraplp.Solver.OPTIMAL, pywraplp.Solver.FEASIBLE):
        return {**base, "status": "INFEASIBLE", "allocations": [], "active_links": [], "projects": []}

    def val(e):
        return float(e.solution_value()) if hasattr(e, "solution_value") else float(e)

    allocs = []
    for (i, j, k, t), v in sorted(x.items()):
        q = round(v.solution_value(), 6)
        if q > EPS:
            allocs.append({"buyer": i, "supplier": j, "category": k, "period": t, "quantity": q,
                           "unit_cost": unit_cost(i, j, k), "estimated_cost": round(q * unit_cost(i, j, k), 6),
                           "risk_score": risk[j], "capacity_class": cap_class[(j, k, t)]})
    active = sorted([list(pk) for pk, v in y.items() if v.solution_value() > 0.5])
    projects = sorted([{"supplier": j, "project": pid} for (j, pid), v in z.items() if v.solution_value() > 0.5],
                      key=lambda d: (d["project"], d["supplier"]))
    per_buyer = defaultdict(lambda: defaultdict(float))
    for a in allocs:
        per_buyer[a["buyer"]][a["supplier"]] += a["quantity"]
    net_sup = defaultdict(float)
    for a in allocs:
        net_sup[a["supplier"]] += a["quantity"]
    costs = {"C_purchase": val(c_purchase), "C_transport": val(c_transport), "C_activation": val(c_activation),
             "C_risk": val(c_risk), "C_capacity": val(c_capacity), "C_regulatory": val(c_regulatory),
             "C_synergy": val(c_synergy)}
    costs = {k: round(v, 6) for k, v in costs.items()}
    shortfall = {f"{i}|{k}|{t}": round(u.solution_value(), 6) for (i, k, t), u in sorted(short.items())
                 if u.solution_value() > EPS}
    res = {**base, "status": "OPTIMAL" if status == pywraplp.Solver.OPTIMAL else "FEASIBLE",
           "objective": round(solver.Objective().Value(), 6), "costs": costs,
           "allocations": allocs, "active_links": active, "projects": projects, "shortfall": shortfall,
           "sdi": {"network": sdi(net_sup.values()),
                   "buyers": {i: sdi(v.values()) for i, v in sorted(per_buyer.items())}}}
    verify(p, res)
    return res


def verify(p: dict, res: dict) -> None:
    """Nezávislá kontrola výsledku (invariant 10): žádná dodávka přes L_ij = 0 ani nad C_jkt."""
    link = {(l["buyer"], l["supplier"]): l for l in p["links"]}
    cap = {(c["supplier"], c["category"], c["period"]): float(c["quantity"]) for c in p["capacity"]}
    used = defaultdict(float)
    for a in res["allocations"]:
        l = link.get((a["buyer"], a["supplier"]))
        if l is None or l["legal"] != 1:
            raise AssertionError(f"allocation over forbidden or missing link {a['supplier']}->{a['buyer']}")
        if a["quantity"] <= 0:
            raise AssertionError("non-positive allocation")
        used[(a["supplier"], a["category"], a["period"])] += a["quantity"]
    for key, q in used.items():
        if key not in cap or q > cap[key] + 1e-6:
            raise AssertionError(f"capacity exceeded for {key}: {q} > {cap.get(key)}")


# --- hodnocení sítě -------------------------------------------------------------------------------------
def evaluate(p: dict, res: dict, re_min: float = RE_MIN) -> dict:
    """MOST (EE, RE, FE, OE, IE → SEI), NNV, Φ a stav sítě. RE < RE_min ⇒ BLOCK bez ohledu na NNV."""
    if res["status"] == "INFEASIBLE":
        return {"status": "INFEASIBLE", "scores": None, "SEI": None, "NNV": None, "phi": None, "re_min": re_min}
    link = {(l["buyer"], l["supplier"]): l for l in p["links"]}
    buyers = {b["id"]: b for b in p["buyers"]}
    active = [tuple(a) for a in res["active_links"]]
    allocs = res["allocations"]
    total_q = sum(a["quantity"] for a in allocs)
    # V_i: hodnota pro odběratele = množství · value_per_unit
    v_i = defaultdict(float)
    for a in allocs:
        v_i[a["buyer"]] += a["quantity"] * float(buyers[a["buyer"]].get("value_per_unit", 0.0))
    c = res["costs"]
    c_impl = c["C_purchase"] + c["C_transport"] + c["C_activation"] + c["C_regulatory"]
    value = nnv(v_i.values(), c["C_synergy"], c_impl, c["C_risk"])
    gross = sum(v_i.values()) + c["C_synergy"]
    legal_scores = [float(link[pk].get("legal_score", 100.0)) for pk in active]
    conf = [float(link[pk].get("confidence", 50.0)) for pk in active]
    c2_q = sum(a["quantity"] for a in allocs if a["capacity_class"] == "C2")
    financing = p.get("financing_available")
    scores = {
        "EE": round(max(0.0, min(100.0, 100.0 * value / gross)) if gross > 0 else 0.0, 6),
        # RE: nejslabší aktivní vztah (právní přípustnost se nesčítá, rozhoduje nejhorší článek)
        "RE": round(min(legal_scores) if legal_scores else 100.0, 6),
        "FE": round(100.0 if financing is None or c_impl <= 0 else min(100.0, 100.0 * float(financing) / c_impl), 6),
        "OE": round(100.0 * c2_q / total_q if total_q > 0 else 0.0, 6),
        "IE": round(sum(conf) / len(conf) if conf else 0.0, 6),
    }
    m = most_equilibrium(scores, re_min)
    if m["blocked"]:
        status = "BLOCK"
    elif res["label"] != "CONFIRMED_DEMAND" or scores["OE"] < 100.0 or res.get("shortfall"):
        status = "PROPOSED_UNVERIFIED"
    else:
        status = "PROPOSED"
    edges = []
    for (i, j) in active:
        q = sum(a["quantity"] for a in allocs if (a["buyer"], a["supplier"]) == (i, j))
        cost = sum(a["estimated_cost"] for a in allocs if (a["buyer"], a["supplier"]) == (i, j))
        edges.append({"key": f"pair:{i}:{j}", "value": round(q * float(buyers[i].get("value_per_unit", 0.0)) - cost, 6)})
    syn = [{"key": f"project:{d['project']}:{d['supplier']}",
            "value": next(float(pr["synergy_value"][d["supplier"]]) for pr in p.get("projects", [])
                          if pr["id"] == d["project"])} for d in res["projects"]]
    nv = p.get("network_value")
    ph = phi(edges, syn, {"key": nv["key"], "value": nv["value"]} if nv else None)
    return {"status": status, "scores": scores, "SEI": m["SEI"], "NNV": value, "phi": ph["phi"],
            "phi_double_counted_removed": ph["double_counted_removed"], "re_min": re_min}


def input_hash(p: dict) -> str:
    return hashlib.sha256(json.dumps(p, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def run(p: dict, include=("CONFIRMED",), re_min: float = RE_MIN) -> dict:
    res = solve(p, include)
    ev = evaluate(p, res, re_min)
    return {"network": p.get("name", "unnamed"), "synthetic": bool(p.get("synthetic")),
            "input_sha256": input_hash(p), **res, "evaluation": ev}


# --- uložení do PostgreSQL ------------------------------------------------------------------------------
NS = uuid.UUID("6f1c2d1e-8a7b-4c55-9d3e-c1a1e0000012")


def _uid(*parts) -> uuid.UUID:
    return uuid.uuid5(NS, "|".join(str(x) for x in parts))


def store(con, p: dict, out: dict) -> uuid.UUID:
    """Zapíše síť do tabulek z migrace 002. Stejný vstup = stejná ID, opakovaný běh nic nezdvojí."""
    h = out["input_sha256"]
    ev = out["evaluation"]
    nid = _uid("network", h, out["label"], ev["re_min"])
    sc = ev["scores"] or {}
    ins = "ON CONFLICT (id) DO NOTHING"
    con.execute(
        "INSERT INTO economic_networks (id, network_name, region, sector, status, label, total_demand, "
        "estimated_value, phi_value, equilibrium_score, ee_score, re_score, fe_score, oe_score, ie_score, re_min, "
        f"sdi, synthetic, input_sha256, model_version) VALUES ({','.join(['%s'] * 20)}) {ins}",
        (nid, out["network"], p.get("region"), p.get("sector"), ev["status"], out["label"], out["total_demand"],
         ev["NNV"], ev["phi"], ev["SEI"], sc.get("EE"), sc.get("RE"), sc.get("FE"), sc.get("OE"), sc.get("IE"),
         ev["re_min"], (out.get("sdi") or {}).get("network"), out["synthetic"], h, MODEL_VERSION))
    node = {}
    roles = defaultdict(set)
    for b in p["buyers"]:
        roles[b["id"]].add("B")
    for s in p["suppliers"]:
        roles[s["id"]].add("S")
    for ext in sorted(roles):
        node[ext] = _uid("node", nid, ext)
        r = sorted(roles[ext])
        con.execute(f"INSERT INTO network_nodes (id, network_id, external_ref, node_type, roles, evidence_status) "
                    f"VALUES (%s,%s,%s,%s,%s,%s) {ins}", (node[ext], nid, ext, r[0], r, "UNVERIFIED"))
    for l in sorted(p["links"], key=lambda l: (l["buyer"], l["supplier"])):
        con.execute(
            "INSERT INTO network_edges (id, network_id, source_node, target_node, relationship_type, estimated_value, "
            "confidence_score, legal_status, evidence_status, source, valid_from) "
            f"VALUES (%s,%s,%s,%s,'SUPPLIES',NULL,%s,%s,%s,%s,%s) {ins}",
            (_uid("edge", nid, l["supplier"], l["buyer"]), nid, node[l["supplier"]], node[l["buyer"]],
             float(l.get("confidence", 50.0)), "ALLOWED" if l["legal"] == 1 else "FORBIDDEN",
             l.get("evidence_status", "UNVERIFIED"), l.get("source", "scenario:" + h[:12]),
             p.get("valid_from", "2026-01-01T00:00:00+00:00")))
    for d in p["demand"]:
        con.execute(f"INSERT INTO network_demands (id, network_id, buyer_id, technology_category, demand_quantity, "
                    f"demand_status, time_period) VALUES (%s,%s,%s,%s,%s,%s,%s) {ins}",
                    (_uid("demand", nid, d["buyer"], d["category"], d["period"], d["status"]), nid, node[d["buyer"]],
                     d["category"], float(d["quantity"]), d["status"], d["period"]))
    for c in p["capacity"]:
        con.execute(f"INSERT INTO network_capacities (id, network_id, supplier_id, product_category, time_period, "
                    f"capacity, capacity_class, confirmed_by_supplier) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) {ins}",
                    (_uid("cap", nid, c["supplier"], c["category"], c["period"]), nid, node[c["supplier"]],
                     c["category"], c["period"], float(c["quantity"]), c.get("capacity_class", "C0"),
                     bool(c.get("confirmed_by_supplier"))))
    for a in out["allocations"]:
        con.execute(f"INSERT INTO network_allocations (id, network_id, buyer_id, supplier_id, product_category, "
                    f"time_period, allocated_quantity, estimated_cost, risk_score) "
                    f"VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) {ins}",
                    (_uid("alloc", nid, a["buyer"], a["supplier"], a["category"], a["period"]), nid, node[a["buyer"]],
                     node[a["supplier"]], a["category"], a["period"], a["quantity"], a["estimated_cost"],
                     a["risk_score"]))
    con.commit()
    return nid


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="CLALE ENOE (RHE 1.2), offline")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--scenario", help="JSON se sítí (odběratelé, dodavatelé, kapacity, vztahy)")
    g.add_argument("--ado", help="JSON s členy a cenovými pásmy pro agregaci poptávky")
    ap.add_argument("--include", default="CONFIRMED",
                    help="stavy poptávky v omezení A, čárkou (CONFIRMED, SCENARIO, PREDICTED)")
    ap.add_argument("--re-min", type=float, default=RE_MIN)
    ap.add_argument("--store", action="store_true", help="uložit síť do PostgreSQL")
    ap.add_argument("--dsn")
    a = ap.parse_args(argv)
    if a.ado:
        with open(a.ado, encoding="utf-8") as f:
            d = json.load(f)
        out = ado(d["members"], d["tiers"])
        out["synthetic"] = bool(d.get("synthetic"))
    else:
        with open(a.scenario, encoding="utf-8") as f:
            p = json.load(f)
        inc = tuple(s.strip() for s in a.include.split(",") if s.strip())
        for s in inc:
            if s not in DEMAND_STATUSES:
                ap.error(f"unknown demand status {s}")
        out = run(p, inc, a.re_min)
        if a.store:
            from clale_core import pg
            with pg.connect(a.dsn) as con:
                pg.migrate(con)
                out["stored_network_id"] = str(store(con, p, out))
    json.dump(out, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
