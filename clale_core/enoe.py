"""ENOE – Economic Network Optimization Engine (RHE 1.2, oddíly III–IX). Offline, deterministické.

Moduly: ENOE (MILP x_ijkt, y_ij, z_jp, cíl min Z, omezení A–F), MSO + SDI, ADO + DAgI, MOST SEI, NNV, Φ(G).
Výchozí volby [GUESS] jsou v konstantách níže a v účtence.

CLI: python -m clale_core.enoe --scenario data/SYNTHETIC/enoe_msoexample.json [--store] [--dsn ...]
     python -m clale_core.enoe --ado data/SYNTHETIC/enoe_ado_example.json
"""
import argparse
import hashlib
import json
import math
import sys
import uuid
from collections import defaultdict
from decimal import ROUND_FLOOR, Decimal, localcontext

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
    """SEI = vážený průměr EE, RE, FE, OE, IE. RE < RE_min ⇒ BLOCK vždy (invariant 11).

    RE_min je 60 podle zadání; přísnější hodnota (do 100) je dovolená, mírnější ne.
    """
    re_min = _num(re_min, "re_min", RE_MIN, 100.0)
    if _floor6(re_min) != re_min:
        raise ValueError(f"re_min must have at most 6 decimal places: {re_min!r}")
    for k in MOST_W:
        _num(scores[k], k, 0.0, 100.0)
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
    _unique((m["id"] for m in members), "ADO member")
    for m in members:
        _num(m["quantity"], f"ADO quantity {m['id']}")
        if not isinstance(m.get("legal_ok"), bool):
            raise ValueError(f"legal_ok must be true/false for {m['id']}")
    for t in tiers:
        _num(t["min_qty"], "tier min_qty")
        _num(t["unit_price"], "tier unit_price")
    cat = _mode(m["category"] for m in members)
    region = _mode(m["region"] for m in members)
    # do agregace jdou jen členové se stejnou kategorií a bez právní překážky
    same = [m for m in members if m["category"] == cat and m["legal_ok"] is True]
    total = sum(float(m["quantity"]) for m in same)
    top_tier = max(float(t["min_qty"]) for t in tiers)
    periods = [set(m["periods"]) for m in members]
    union = set().union(*periods)
    f = {
        "S_d": sum(m["category"] == cat for m in members) / len(members),
        "C_s": min(1.0, total / top_tier) if top_tier > 0 else 1.0,
        "G_c": sum(m["region"] == region for m in members) / len(members),
        "T_c": len(set.intersection(*periods)) / len(union) if union else 0.0,
        "R_c": sum(m["legal_ok"] is True for m in members) / len(members),
    }
    dagi = round(100.0 * sum(DAGI_W[k] * f[k] for k in DAGI_W), 6)
    excluded = sorted([{"member": m["id"], "reason": "category" if m["category"] != cat else "legal"}
                       for m in members if m not in same], key=lambda d: d["member"])
    base = {"category": cat, "factors": {k: round(v, 6) for k, v in f.items()}, "DAgI": dagi,
            "excluded_members": excluded, "legal_review_required": True, "legal_checks": list(ADO_LEGAL_CHECKS)}
    if len(same) < 2:
        # agregace potřebuje aspoň dva přípustné členy
        return {**base, "members": [m["id"] for m in same], "total_quantity": total, "individual_cost": None,
                "aggregated_cost": None, "savings": 0.0, "separate_orders": [], "status": "NOT_AGGREGABLE"}
    individual = sum(float(m["quantity"]) * _tier_price(tiers, float(m["quantity"])) for m in same)
    agg_price = _tier_price(tiers, total)
    aggregated = total * agg_price
    savings = individual - aggregated
    orders = [{"member": m["id"], "quantity": float(m["quantity"]),
               "unit_price": agg_price, "cost": round(float(m["quantity"]) * agg_price, 6),
               "savings_share": round(savings * float(m["quantity"]) / total, 6) if total else 0.0}
              for m in sorted(same, key=lambda m: m["id"])]
    return {
        **base, "members": [m["id"] for m in sorted(same, key=lambda m: m["id"])], "total_quantity": total,
        "individual_cost": round(individual, 6), "aggregated_cost": round(aggregated, 6),
        "savings": round(savings, 6), "separate_orders": orders,
        "status": "POTENTIAL",                    # agregace ≠ společná objednávka ani společná zakázka
    }


# --- ENOE: MILP ----------------------------------------------------------------------------------------
def _risk_score(s: dict) -> float:
    if "risk_score" in s:
        return _num(s["risk_score"], f"risk_score {s['id']}", 0.0, 100.0)
    if s.get("risk") not in RISK_LEVELS:
        raise ValueError(f"unknown risk level {s.get('risk')!r}")
    return RISK_LEVELS[s["risk"]]


def _num(v, what: str, lo: float | None = 0.0, hi: float | None = None) -> float:
    """Konečné číslo v mezích. NaN a nekonečno se odmítnou (porovnání s NaN je vždy False)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError(f"{what}: not a number: {v!r}")
    x = float(v)
    if not math.isfinite(x):
        raise ValueError(f"{what}: not finite: {v!r}")
    if lo is not None and x < lo:
        raise ValueError(f"{what}: negative or below {lo}: {v!r}")
    if hi is not None and x > hi:
        raise ValueError(f"{what}: above {hi}: {v!r}")
    return x


def _floor6(x: float) -> float:
    """Největší float ≤ x s nejvýš 6 desetinnými místy (přes Decimal, takže 64,1 zůstane 64,1
    a u velkých čísel float nezaokrouhlí nahoru)."""
    with localcontext() as ctx:
        ctx.prec = 400                      # quantize nesmí přetéct ani u velkých čísel (až 1e308)
        d = Decimal(repr(float(x))).quantize(Decimal("0.000001"), rounding=ROUND_FLOOR)
    f = float(d)
    while Decimal(repr(f)) > d:
        f = math.nextafter(f, -math.inf)
    return f


def _unique(keys, what: str) -> None:
    seen = set()
    for k in keys:
        if k in seen:
            raise ValueError(f"duplicate {what}: {k}")
        seen.add(k)


CAPACITY_CLASSES = ("NONE", "C0", "C1", "C2")
EVIDENCE_STATUSES = ("VERIFIED", "PARTIALLY_VERIFIED", "PREDICTED", "UNVERIFIED", "REJECTED")


def _validate(p: dict) -> None:
    """Odmítne nejednoznačný nebo nečíselný vstup: duplicitní vztah, kapacitu či cenu, NaN, ∞, špatné typy."""
    _unique((b["id"] for b in p["buyers"]), "buyer")
    _unique((s["id"] for s in p["suppliers"]), "supplier")
    buyers = {b["id"] for b in p["buyers"]}
    sups = {s["id"] for s in p["suppliers"]}
    for b in p["buyers"]:
        _num(b.get("value_per_unit", 0.0), f"value_per_unit {b['id']}", lo=None)
        if "max_supplier_share" in b:
            _num(b["max_supplier_share"], f"max_supplier_share {b['id']}", 0.0, 1.0)
        n = b.get("min_suppliers", 0)
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise ValueError(f"min_suppliers {b['id']}: not a non-negative integer")
    for s in p["suppliers"]:
        _risk_score(s)
    _unique(((r["supplier"], r["category"]) for r in p["prices"]), "price")
    for r in p["prices"]:
        if r["supplier"] not in sups:
            raise ValueError(f"price for unknown supplier {r['supplier']}")
        _num(r["unit_price"], f"unit_price {r['supplier']}")
    for d in p["demand"]:
        if d["buyer"] not in buyers:
            raise ValueError(f"unknown buyer {d['buyer']}")
        if d["status"] not in DEMAND_STATUSES:
            raise ValueError(f"unknown demand status {d['status']}")
        _num(d["quantity"], f"demand {d['buyer']}")
    _unique(((d["buyer"], d["category"], d["period"], d["status"]) for d in p["demand"]), "demand row")
    _unique(((c["supplier"], c["category"], c["period"]) for c in p["capacity"]), "capacity row")
    for c in p["capacity"]:
        if c["supplier"] not in sups:
            raise ValueError(f"unknown supplier {c['supplier']}")
        _num(c["quantity"], f"capacity {c['supplier']}")
        cls = c.get("capacity_class", "C0")
        conf = c.get("confirmed_by_supplier", False)
        if cls not in CAPACITY_CLASSES:
            raise ValueError(f"unknown capacity_class {cls}")
        if not isinstance(conf, bool):
            raise ValueError(f"confirmed_by_supplier must be true/false, got {conf!r}")
        if cls == "C2" and conf is not True:
            raise ValueError("C2 capacity without confirmed_by_supplier")
    _unique(((l["buyer"], l["supplier"]) for l in p["links"]), "link")
    for l in p["links"]:
        if l["buyer"] not in buyers or l["supplier"] not in sups:
            raise ValueError(f"link with unknown party {l}")
        if isinstance(l["legal"], bool) or not isinstance(l["legal"], int) or l["legal"] not in (0, 1):
            raise ValueError("legal must be integer 0 or 1")
        if l.get("evidence_status", "UNVERIFIED") not in EVIDENCE_STATUSES:
            raise ValueError(f"unknown evidence_status {l.get('evidence_status')}")
        for f in ("transport_cost_per_unit", "regulatory_cost"):
            _num(l.get(f, 0.0), f"{f} {l['buyer']}-{l['supplier']}")
        _num(l.get("activation_cost", 0.0), f"activation_cost {l['buyer']}-{l['supplier']}", lo=None)
        _num(l.get("legal_score", 100.0), "legal_score", 0.0, 100.0)
        _num(l.get("confidence", 50.0), "confidence", 0.0, 100.0)
    for key, lo in (("min_lot", 0.0), ("budget", 0.0), ("shortfall_penalty", 0.0), ("risk_weight", 0.0),
                    ("financing_available", 0.0)):
        if p.get(key) is not None:
            _num(p[key], key, lo)
    _unique((pr["id"] for pr in p.get("projects", [])), "project")
    for pr in p.get("projects", []):
        for i in pr["buyers"]:
            if i not in buyers:
                raise ValueError(f"project {pr['id']} with unknown buyer {i}")
        for j, v in pr.get("synergy_value", {}).items():
            if j not in sups:
                raise ValueError(f"project {pr['id']} with unknown supplier {j}")
            _num(v, f"synergy_value {pr['id']}/{j}")
    nv = p.get("network_value")
    if nv:
        _num(nv["value"], "network_value", lo=None)


def _usable(l: dict) -> bool:
    """Vztah se smí použít: právně přípustný a důkaz není zamítnutý."""
    return l["legal"] == 1 and l.get("evidence_status", "UNVERIFIED") != "REJECTED"


def solve(p: dict, include=("CONFIRMED",)) -> dict:
    """Vyřeší MILP ENOE. include = stavy poptávky v omezení A; bez PREDICTED/SCENARIO jde o potvrzenou poptávku."""
    from ortools.linear_solver import pywraplp

    _validate(p)
    for st in include:
        if st not in DEMAND_STATUSES:
            raise ValueError(f"unknown demand status {st}")
    include = tuple(sorted(set(include), key=DEMAND_STATUSES.index))
    if not include:
        raise ValueError("include must name at least one demand status")
    label = "CONFIRMED_DEMAND" if include == ("CONFIRMED",) else "SCENARIO"
    sup = {s["id"]: s for s in p["suppliers"]}
    buyers = {b["id"]: b for b in p["buyers"]}
    price = {(r["supplier"], r["category"]): float(r["unit_price"]) for r in p["prices"]}
    # kapacita třídy NONE není kapacita
    cap = {(c["supplier"], c["category"], c["period"]): float(c["quantity"]) for c in p["capacity"]
           if c.get("capacity_class", "C0") != "NONE"}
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
        y[(i, j)] = solver.IntVar(0, 1 if _usable(l) else 0, f"y|{i}|{j}")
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
        # zaokrouhlení dolů na 6 desetin: výsledek nikdy nepřekročí kapacitu (round() by mohl zaokrouhlit nahoru)
        # +1e-3 v měřítku 1e6 = 1e-9 absolutně: tolerance solveru (11,9999999999 je 12), ne zaokrouhlení nahoru
        q = _floor6(v.solution_value() + 1e-9)
        q = min(q, _floor6(cap[(j, k, t)]))
        if q > EPS:
            allocs.append({"buyer": i, "supplier": j, "category": k, "period": t, "quantity": q,
                           "unit_cost": unit_cost(i, j, k), "estimated_cost": round(q * unit_cost(i, j, k), 6),
                           "risk_score": risk[j], "capacity_class": cap_class[(j, k, t)]})
    # pojistka: součet za dodavatele, kategorii a období nikdy nad C_jkt (přesně v Decimal); přebytek
    # z tolerance solveru se ubere z největší alokace a mezera se pak ohlásí jako shortfall
    by_cap = defaultdict(list)
    for a in allocs:
        by_cap[(a["supplier"], a["category"], a["period"])].append(a)
    for key, rows in by_cap.items():
        limit = Decimal(repr(_floor6(cap[key])))
        excess = sum(Decimal(repr(a["quantity"])) for a in rows) - limit
        while excess > 0:
            big = max(rows, key=lambda a: (a["quantity"], a["buyer"]))
            new = Decimal(repr(big["quantity"])) - excess
            f = float(new)
            while Decimal(repr(f)) > new:          # převod na float nesmí zaokrouhlit nahoru
                f = math.nextafter(f, -math.inf)
            big["quantity"] = max(f, 0.0)
            big["estimated_cost"] = round(big["quantity"] * big["unit_cost"], 6)
            excess = sum(Decimal(repr(a["quantity"])) for a in rows) - limit
    allocs = [a for a in allocs if a["quantity"] > EPS]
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
    # zaokrouhlení dolů může dodávku snížit pod poptávku; mezera se hlásí, ne mlčky ztrácí
    got = defaultdict(Decimal)
    for a in allocs:
        got[(a["buyer"], a["category"], a["period"])] += Decimal(repr(a["quantity"]))
    for (i, k, t), dem in sorted(D.items()):
        gap = Decimal(repr(dem)) - got[(i, k, t)] - Decimal(repr(round(short[(i, k, t)].solution_value(), 6)
                                                                if (i, k, t) in short else 0.0))
        if gap > 0:
            key = f"{i}|{k}|{t}"
            shortfall[key] = float(Decimal(repr(shortfall.get(key, 0.0))) + gap)
    res = {**base, "status": "OPTIMAL" if status == pywraplp.Solver.OPTIMAL else "FEASIBLE",
           "objective": round(solver.Objective().Value(), 6), "costs": costs,
           "allocations": allocs, "active_links": active, "projects": projects, "shortfall": shortfall,
           "sdi": {"network": sdi(net_sup.values()),
                   "buyers": {i: sdi(v.values()) for i, v in sorted(per_buyer.items())}}}
    verify(p, res)
    return res


def verify(p: dict, res: dict) -> None:
    """Nezávislá kontrola výsledku (invariant 10): žádná dodávka přes L_ij = 0 ani nad C_jkt.

    Čte vstup znovu ze seznamů (ne ze slovníků solveru): duplicitní nebo nečíselný vstup je chyba.
    """
    _validate(p)
    usable = {(l["buyer"], l["supplier"]) for l in p["links"] if _usable(l)}
    blocked = {(l["buyer"], l["supplier"]) for l in p["links"] if not _usable(l)}
    cap = {(c["supplier"], c["category"], c["period"]): float(c["quantity"]) for c in p["capacity"]
           if c.get("capacity_class", "C0") != "NONE"}
    used = defaultdict(Decimal)
    for a in res["allocations"]:
        pair = (a["buyer"], a["supplier"])
        if pair not in usable or pair in blocked:
            raise AssertionError(f"allocation over forbidden or missing link {a['supplier']}->{a['buyer']}")
        q = a["quantity"]
        if not (isinstance(q, (int, float)) and math.isfinite(q) and q > 0):
            raise AssertionError(f"invalid allocation quantity {q!r}")
        used[(a["supplier"], a["category"], a["period"])] += Decimal(repr(q))
    for key, q in used.items():
        # přesně, bez tolerance (Decimal: součet desetinných čísel bez chyby plovoucí čárky)
        if key not in cap or not q <= Decimal(repr(cap[key])):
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
    # RE a OE se zaokrouhlují dolů (konzervativně): 59,9999996 nesmí po zaokrouhlení projít jako 60
    # a síť s jedinou nepotvrzenou jednotkou nesmí mít OE = 100. Stav se rozhoduje z nezaokrouhlených hodnot.
    re_raw = min(legal_scores) if legal_scores else 100.0
    all_c2 = total_q > 0 and all(a["capacity_class"] == "C2" for a in allocs)
    oe_raw = 100.0 if all_c2 else min(100.0 * c2_q / total_q if total_q > 0 else 0.0, 99.999999)

    down = _floor6

    scores = {
        "EE": round(max(0.0, min(100.0, 100.0 * value / gross)) if gross > 0 else 0.0, 6),
        # RE: nejslabší aktivní vztah (právní přípustnost se nesčítá, rozhoduje nejhorší článek)
        "RE": down(re_raw),
        "FE": round(100.0 if financing is None or c_impl <= 0 else min(100.0, 100.0 * float(financing) / c_impl), 6),
        "OE": 100.0 if all_c2 else min(down(oe_raw), 99.999999),
        "IE": round(sum(conf) / len(conf) if conf else 0.0, 6),
    }
    m = most_equilibrium(scores, re_min)
    if m["blocked"] or re_raw < re_min:
        status = "BLOCK"
    elif res["label"] != "CONFIRMED_DEMAND" or not all_c2 or res.get("shortfall"):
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
    # JSON seznam: oddělovač uvnitř ID ("a|b") nemůže způsobit kolizi dvou různých klíčů
    return uuid.uuid5(NS, json.dumps([str(x) for x in parts], ensure_ascii=False))


def _dec(x):
    """Číslo do NUMERIC přesně (float8 by PostgreSQL zaokrouhlil na 15 platných číslic)."""
    if x is None or isinstance(x, (bool, str)):
        return x
    return Decimal(repr(float(x)))


def store(con, p: dict, out: dict) -> uuid.UUID:
    """Zapíše síť do tabulek z migrace 002. Stejný vstup = stejná ID, opakovaný běh nic nezdvojí."""
    def ex(sql, params):
        return con.execute(sql, tuple(_dec(v) if isinstance(v, float) else v for v in params))

    h = out["input_sha256"]
    ev = out["evaluation"]
    nid = _uid("network", h, ",".join(out["included_demand"]), ev["re_min"])
    sc = ev["scores"] or {}
    ins = "ON CONFLICT (id) DO NOTHING"
    ex(
        "INSERT INTO economic_networks (id, network_name, region, sector, status, label, total_demand, "
        "estimated_value, phi_value, equilibrium_score, ee_score, re_score, fe_score, oe_score, ie_score, re_min, "
        f"sdi, synthetic, input_sha256, model_version, included_demand) VALUES ({','.join(['%s'] * 21)}) {ins}",
        (nid, out["network"], p.get("region"), p.get("sector"), ev["status"], out["label"], out["total_demand"],
         ev["NNV"], ev["phi"], ev["SEI"], sc.get("EE"), sc.get("RE"), sc.get("FE"), sc.get("OE"), sc.get("IE"),
         ev["re_min"], (out.get("sdi") or {}).get("network"), out["synthetic"], h, MODEL_VERSION,
         list(out["included_demand"])))
    node = {}
    roles = defaultdict(set)
    for b in p["buyers"]:
        roles[b["id"]].add("B")
    for s in p["suppliers"]:
        roles[s["id"]].add("S")
    for ext in sorted(roles):
        node[ext] = _uid("node", nid, ext)
        r = sorted(roles[ext])
        ex(f"INSERT INTO network_nodes (id, network_id, external_ref, node_type, roles, evidence_status) "
                    f"VALUES (%s,%s,%s,%s,%s,%s) {ins}", (node[ext], nid, ext, r[0], r, "UNVERIFIED"))
    for l in sorted(p["links"], key=lambda l: (l["buyer"], l["supplier"])):
        ex(
            "INSERT INTO network_edges (id, network_id, source_node, target_node, relationship_type, estimated_value, "
            "confidence_score, legal_status, evidence_status, source, valid_from) "
            f"VALUES (%s,%s,%s,%s,'SUPPLIES',NULL,%s,%s,%s,%s,%s) {ins}",
            (_uid("edge", nid, l["supplier"], l["buyer"]), nid, node[l["supplier"]], node[l["buyer"]],
             float(l.get("confidence", 50.0)), "ALLOWED" if l["legal"] == 1 else "FORBIDDEN",
             l.get("evidence_status", "UNVERIFIED"), l.get("source", "scenario:" + h[:12]),
             p.get("valid_from", "2026-01-01T00:00:00+00:00")))
    for d in p["demand"]:
        ex(f"INSERT INTO network_demands (id, network_id, buyer_id, technology_category, demand_quantity, "
                    f"demand_status, time_period) VALUES (%s,%s,%s,%s,%s,%s,%s) {ins}",
                    (_uid("demand", nid, d["buyer"], d["category"], d["period"], d["status"]), nid, node[d["buyer"]],
                     d["category"], float(d["quantity"]), d["status"], d["period"]))
    for c in p["capacity"]:
        ex(f"INSERT INTO network_capacities (id, network_id, supplier_id, product_category, time_period, "
                    f"capacity, capacity_class, confirmed_by_supplier) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) {ins}",
                    (_uid("cap", nid, c["supplier"], c["category"], c["period"]), nid, node[c["supplier"]],
                     c["category"], c["period"], float(c["quantity"]), c.get("capacity_class", "C0"),
                     bool(c.get("confirmed_by_supplier"))))
    for a in out["allocations"]:
        ex(f"INSERT INTO network_allocations (id, network_id, buyer_id, supplier_id, product_category, "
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
        if not RE_MIN <= a.re_min <= 100:
            ap.error(f"--re-min must be between {RE_MIN} and 100 (zadání: RE_min = {RE_MIN})")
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
