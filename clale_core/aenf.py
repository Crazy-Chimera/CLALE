"""AENF – Autonomous Economic Network Formation (RHE 1.3). Offline, deterministické, jen návrhy.

Moduly: ECONOMIC_GAP_OBJECT, ECoI (komplementarita), generátor variant A–E, Ω(S) s tvrdými omezeními,
MOO (Pareto přes 6 cílů), EPE (profil účasti), NVD (marginální příspěvek a Shapley), NFP (evidence mandátu),
MOST 2.0 (7 dimenzí, regulatorní brána mimo průměr) a NFS.

Nic se neodesílá a nikdo se neoslovuje: všichni účastníci zůstávají CANDIDATE. Kredit, odměna ani ERC
z modelu nevznikají (jen z ověřeného výsledku, RHE 1.4).

CLI: python -m clale_core.aenf --pilot data/SYNTHETIC/pilot_50.json [--store] [--dsn ...]
"""
import argparse
import hashlib
import itertools
import json
import math
import random
import sys
import uuid
from collections import defaultdict
from decimal import Decimal

MODEL_VERSION = "aenf-1.3.0"
KINDS = ("manufacturer", "tech_supplier", "energy_specialist", "integrator", "finance", "verifier")
EVIDENCE = ("VERIFIED", "PARTIALLY_VERIFIED", "PREDICTED", "UNVERIFIED", "REJECTED")
VARIANTS = {
    "A": "Centralni integrator", "B": "Decentralizovana sit", "C": "Regionalni klastry",
    "D": "Sdilena infrastruktura", "E": "Financne koordinovany ekosystem",
}
# parametry topologií [GUESS]: podíl úspory z agregace investic, náklad na vztah, provoz na člena, měsíce
TOPOLOGY = {
    "A": {"synergy": 0.08, "edge_cost": 2000.0, "member_cost": 1500.0, "months": 6.0},
    "B": {"synergy": 0.02, "edge_cost": 3000.0, "member_cost": 1000.0, "months": 12.0},
    "C": {"synergy": 0.06, "edge_cost": 2500.0, "member_cost": 1800.0, "months": 8.0},
    "D": {"synergy": 0.07, "edge_cost": 2500.0, "member_cost": 2000.0, "months": 9.0},
    "E": {"synergy": 0.05, "edge_cost": 2200.0, "member_cost": 1700.0, "months": 7.0},
}
ANNUITY = 0.12                 # roční náklad investice [GUESS]
INVEST_YEARS = 10.0            # roky pro roční podíl synergie z investic [GUESS]
RESILIENCE_SHARE = 0.10        # V_resilience = podíl V_direct · (1 − HHI/100) [GUESS]
RISK_SHARE = 0.05              # C_risk = podíl V_direct · vážené riziko [GUESS]
VIABILITY_MIN = 50.0           # ParticipantViability ≥ 50 [GUESS] zadání v5
EVIDENCE_MIN = 60.0            # EvidenceQuality ≥ 60 [GUESS] zadání v5
READY_NFS = 75.0               # READY jen od NFS 75 (stabilní návrh) [GUESS]
NFS_BANDS = ((90.0, "HIGH_READINESS"), (75.0, "STABLE"), (60.0, "CONDITIONAL"), (40.0, "IMBALANCED"),
             (0.0, "CRITICAL"))
NFS_DIMS = ("EE", "OE", "NE", "CE", "IE", "SE")       # NFS = f(EE, OE, NE, CE, IE, SE) – stejné váhy [GUESS]
OBJECTIVES = (("omega", "max"), ("cost", "min"), ("resilience", "max"), ("concentration", "min"),
              ("months", "min"), ("regional", "max"))
VALUE_CATEGORIES = ("ECONOMIC_VALUE", "CONTRIBUTION_VALUE", "NETWORK_VALUE", "CONTRACTUAL_REWARD", "MOST_CREDIT")
EXACT_SHAPLEY_MAX = 12


# --- validace -------------------------------------------------------------------------------------------
def _num(v, what, lo=0.0, hi=None):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
        raise ValueError(f"{what}: not a finite number: {v!r}")
    if lo is not None and v < lo:
        raise ValueError(f"{what}: below {lo}: {v!r}")
    if hi is not None and v > hi:
        raise ValueError(f"{what}: above {hi}: {v!r}")
    return float(v)


def validate(pilot: dict) -> None:
    ids = [p["id"] for p in pilot["participants"]]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate participant id")
    for p in pilot["participants"]:
        if p["kind"] not in KINDS:
            raise ValueError(f"unknown kind {p['kind']}")
        if p.get("evidence_status", "UNVERIFIED") not in EVIDENCE:
            raise ValueError(f"unknown evidence_status {p.get('evidence_status')}")
        if not isinstance(p.get("legal_ok"), bool):
            raise ValueError(f"legal_ok must be true/false for {p['id']}")
        _num(p.get("evidence_quality", 0), f"evidence_quality {p['id']}", 0, 100)
        _num(p.get("risk", 0), f"risk {p['id']}", 0, 100)
        for f in ("saving", "investment", "capacity", "margin", "fee", "capital", "outside_option",
                  "unused_capacity"):
            if f in p:
                _num(p[f], f"{f} {p['id']}")
        for d in ("has", "needs"):
            for k, q in p.get(d, {}).items():
                _num(q, f"{d}.{k} {p['id']}")
    known = set(ids)
    for field in ("forbidden_pairs", "excluded_together"):
        for a, b in pilot.get(field, []):
            if a not in known or b not in known:
                raise ValueError(f"{field}: unknown participant {a}-{b}")
            if a == b:
                raise ValueError(f"{field}: pair of the same participant {a}")


# --- ECONOMIC_GAP_OBJECT a ECoI ------------------------------------------------------------------------------
GAP_TYPE = {"verification": "MISSING_VERIFICATION", "finance": "MISSING_FINANCE"}


def _gap_rows(pilot: dict, participants: list[dict], status: str, label: str) -> list[dict]:
    has, needs = defaultdict(float), defaultdict(float)
    src_has, src_need = defaultdict(list), defaultdict(list)
    quality = defaultdict(list)
    for p in participants:
        for k, q in p.get("has", {}).items():
            has[k] += q
            src_has[k].append(p["id"])
            quality[k].append(p.get("evidence_quality", 0))
        for k, q in p.get("needs", {}).items():
            needs[k] += q
            src_need[k].append(p["id"])
            quality[k].append(p.get("evidence_quality", 0))
    out = {}
    for k in sorted(set(has) | set(needs)):
        h, n = has[k], needs[k]
        if n > h:
            typ = "MISSING_ROLE" if h == 0 else GAP_TYPE.get(k, "DEMAND_WITHOUT_SUPPLY")
            amount = n - h
        elif h > n:
            typ, amount = "SUPPLY_WITHOUT_DEMAND", h - n
        else:
            continue
        out[k] = {"capability": k, "opportunity_type": typ, "quantity": round(amount, 6),
                  "description": f"{k}: needs {n:g}, has {h:g}{label}",
                  "source_refs": sorted(src_has[k] + src_need[k]),
                  "certainty": round(sum(quality[k]) / len(quality[k]), 6),
                  "status": status, "valid_until": pilot["valid_until"]}
    return out


def gaps(pilot: dict) -> list[dict]:
    """Mezery: poptávka bez nabídky, nabídka bez poptávky, chybějící role, nevyužitá kapacita.

    DETECTED mezery se počítají jen z účastníků, kteří nejsou PREDICTED ani REJECTED. Predikovaná poptávka
    a kapacita nikdy nemění potvrzenou mezeru: jde jen do samostatného scénáře se stavem PREDICTED
    (mezera včetně predikovaných účastníků, kde se liší od potvrzené). REJECTED údaje se nepočítají nikdy.
    """
    usable = [p for p in pilot["participants"] if p.get("evidence_status") != "REJECTED"]
    confirmed = [p for p in usable if p.get("evidence_status") != "PREDICTED"]
    detected = _gap_rows(pilot, confirmed, "DETECTED", "")
    scenario = _gap_rows(pilot, usable, "PREDICTED", " (scenario incl. predicted participants)")
    out = list(detected.values())
    for k, g in scenario.items():
        d = detected.get(k)
        if d is None or (d["opportunity_type"], d["quantity"]) != (g["opportunity_type"], g["quantity"]):
            out.append(g)
    for p in usable:
        if p.get("unused_capacity", 0) > 0:
            out.append({"capability": "production_capacity", "opportunity_type": "UNUSED_CAPACITY",
                        "quantity": p["unused_capacity"], "description": f"{p['id']}: unused production capacity",
                        "source_refs": [p["id"]], "certainty": float(p.get("evidence_quality", 0)),
                        "status": "PREDICTED" if p.get("evidence_status") == "PREDICTED" else "DETECTED",
                        "valid_until": pilot["valid_until"]})
    return out


def _match(has: dict, needs: dict) -> float:
    total = sum(needs.values())
    if total <= 0:
        return 0.0
    return sum(min(has.get(k, 0.0), q) for k, q in needs.items()) / total


def ecoi(a: dict, b: dict) -> float:
    """ECoI_ij = 100 · (shoda P_i s D_j + shoda P_j s D_i) / 2, shoda omezená kapacitou C (množstvím v has).

    Vyjadřuje komplementaritu, ne ochotu uzavřít obchod.
    """
    return round(100.0 * (_match(a.get("has", {}), b.get("needs", {})) +
                          _match(b.get("has", {}), a.get("needs", {}))) / 2.0, 6)


def top_pairs(pilot: dict, n: int = 10) -> list[dict]:
    ps = sorted(pilot["participants"], key=lambda p: p["id"])
    pairs = [{"a": a["id"], "b": b["id"], "ECoI": ecoi(a, b)} for a, b in itertools.combinations(ps, 2)]
    pairs = [x for x in pairs if x["ECoI"] > 0]
    return sorted(pairs, key=lambda x: (-x["ECoI"], x["a"], x["b"]))[:n]


# --- struktury -----------------------------------------------------------------------------------------
def _by_kind(members):
    d = defaultdict(list)
    for p in members:
        d[p["kind"]].append(p)
    for v in d.values():
        v.sort(key=lambda p: p["id"])
    return d


ASSIGNED_ROLES = ("tech_supplier", "energy_specialist", "verifier")


def _node_cap(p: dict) -> int:
    """Kapacita uzlu v celých projektech (projekt nejde rozdělit)."""
    return int(math.floor(p.get("capacity", 0.0)))


def _forbidden(pilot: dict) -> frozenset:
    return frozenset(tuple(sorted(x)) for x in pilot.get("forbidden_pairs", []))


def _assign(man: list[dict], nodes: list[dict], forbidden: frozenset = frozenset()) -> dict:
    """Přidělí každý podnik jednomu uzlu role tak, aby žádný uzel nepřekročil svou kapacitu.

    Deterministicky: podniky podle ID; přednost má uzel ze stejného regionu, pak uzel s největší volnou
    kapacitou, pak ID. Zakázaná dvojice (forbidden_pairs) se nikdy nepřidělí. Podnik bez volného povoleného
    uzlu zůstane nepřidělený (struktura pak neprojde NodeCapacity)."""
    rem = {n["id"]: _node_cap(n) for n in nodes}
    out = {}
    for m in sorted(man, key=lambda m: m["id"]):
        free = [n for n in nodes if rem[n["id"]] > 0 and tuple(sorted((n["id"], m["id"]))) not in forbidden]
        if not free:
            continue
        n = min(free, key=lambda n: (n["region"] != m["region"], -rem[n["id"]], n["id"]))
        rem[n["id"]] -= 1
        out[m["id"]] = n["id"]
    return out


def _assignments(members: list[dict], forbidden: frozenset = frozenset()) -> dict:
    k = _by_kind(members)
    return {role: _assign(k["manufacturer"], k[role], forbidden) for role in ASSIGNED_ROLES}


def _hub_and_edges(variant: str, members: list[dict], forbidden: frozenset = frozenset()):
    """Vztahy (dvojice ID) a zátěž koordinujících uzlů podle topologie.

    Každé přidělení projektu (dodavatel, specialista, ověřovatel → podnik) je vztah v každé variantě,
    takže ho kontroluje Legal a ukládá se do structure_relationships."""
    k = _by_kind(members)
    man = k["manufacturer"]
    edges = set()
    load = defaultdict(float)

    def add(a, b):
        if a != b:
            edges.add(tuple(sorted((a, b))))

    if variant == "A":                        # jeden integrátor jako střed hvězdy
        hubs = k["integrator"][:1]
        for p in members:
            for h in hubs:
                add(h["id"], p["id"])
        for m in man:
            for h in hubs:
                load[h["id"]] += 1
    elif variant == "C":                      # regionální klastr: integrátor pro každý region
        for m in man:
            h = next((i for i in k["integrator"] if i["region"] == m["region"]), None)
            if h:
                add(h["id"], m["id"])
                load[h["id"]] += 1
        for p in k["tech_supplier"] + k["energy_specialist"]:
            h = next((i for i in k["integrator"] if i["region"] == p["region"]), None)
            if h:
                add(h["id"], p["id"])
        for p in k["finance"] + k["verifier"]:
            for h in k["integrator"]:
                add(h["id"], p["id"])
    elif variant == "B":                      # decentralizovaná síť: každý podnik samostatné smlouvy
        asg = _assignments(members, forbidden)   # dodavatel, specialista a ověřovatel v mezích své kapacity
        for i, m in enumerate(man):
            t = asg["tech_supplier"].get(m["id"])
            if t:
                load[t] += 1                  # vztah přidělení se přidá níže pro všechny varianty
            if k["finance"]:                  # finance nemá kapacitu v projektech (posuzuje se Financial)
                add(k["finance"][i % len(k["finance"])]["id"], m["id"])
    elif variant == "D":                      # sdílená infrastruktura u největšího dodavatele technologie
        tech = sorted(k["tech_supplier"], key=lambda p: (-p.get("capacity", 0), p["id"]))
        hub = tech[:1]
        for p in members:
            for h in hub:
                add(h["id"], p["id"])
        for m in man:
            for h in hub:
                load[h["id"]] += 1
        for i in k["integrator"]:
            for m in man:
                add(i["id"], m["id"])
    elif variant == "E":                      # finanční partner s největším kapitálem koordinuje
        fin = sorted(k["finance"], key=lambda p: (-p.get("capital", 0), p["id"]))
        hub = fin[:1]
        for p in members:
            for h in hub:
                add(h["id"], p["id"])
        for m in man:
            for h in hub:
                load[h["id"]] += 1
        for i in k["integrator"]:
            for m in man:
                if i["region"] == m["region"]:
                    add(i["id"], m["id"])
    else:
        raise ValueError(f"unknown variant {variant}")
    for role, a in _assignments(members, forbidden).items():
        for m_id, n_id in a.items():
            add(n_id, m_id)
    return sorted(edges), dict(load)


def _legal(pilot, members, edges) -> bool:
    """Legal(S): všichni účastníci přípustní, žádný navržený vztah ze `forbidden_pairs` (zákaz vztahu L_ij = 0
    jako v RHE 1.2) a žádná dvojice z `excluded_together` (nesmí být ve stejné struktuře vůbec)."""
    ids = {p["id"] for p in members}
    forbidden = {tuple(sorted(x)) for x in pilot.get("forbidden_pairs", [])}
    together = {tuple(sorted(x)) for x in pilot.get("excluded_together", [])}
    return (all(p["legal_ok"] for p in members) and not any(e in forbidden for e in edges)
            and not any(a in ids and b in ids for a, b in together))


def _hhi(load: dict) -> float:
    tot = sum(load.values())
    if tot <= 0:
        return 100.0
    return 100.0 * sum((v / tot) ** 2 for v in load.values())


ROLE_NEEDS = {"A": ("tech_supplier", "integrator", "energy_specialist", "verifier", "finance"),
              "B": ("tech_supplier", "energy_specialist", "verifier", "finance"),
              "C": ("tech_supplier", "integrator", "energy_specialist", "verifier", "finance"),
              "D": ("tech_supplier", "integrator", "energy_specialist", "verifier", "finance"),
              "E": ("tech_supplier", "integrator", "energy_specialist", "verifier", "finance")}


def _capacity(variant, k):
    """Capacity(S) v projektech = minimum přes potřebné role (integrátor ve variantě A jen jeden)."""
    caps = {}
    for role in ROLE_NEEDS[variant]:
        if role == "finance":          # finance se posuzuje omezením Financial (kapitál ≥ investice)
            continue
        members = k[role][:1] if (variant == "A" and role == "integrator") else k[role]
        caps[role] = float(sum(_node_cap(p) for p in members))
    return min(caps.values()) if caps else 0.0, caps


def _node_problems(variant: str, members: list[dict], edges, load: dict, asg: dict) -> dict:
    """Kapacita jednotlivých uzlů a propojení: přetížený uzel, nepřidělený podnik, člen bez vztahu."""
    k = _by_kind(members)
    byid = {p["id"]: p for p in members}
    over = sorted(h for h, l in load.items() if "capacity" in byid[h] and l > _node_cap(byid[h]))
    unassigned = sorted({m["id"] for m in k["manufacturer"] for role in ASSIGNED_ROLES
                         if role in ROLE_NEEDS[variant] and m["id"] not in asg[role]})
    linked = {x for e in edges for x in e}
    isolated = sorted(p["id"] for p in members if p["id"] not in linked)
    return {"overloaded": over, "unassigned": unassigned, "isolated": isolated}


def _core(pilot: dict, variant: str, members: list[dict]) -> dict:
    """Jediný výpočet Ω(S) a jeho částí; používá ho evaluate i hodnota koalice (Shapley), aby se nerozcházely."""
    allp = {p["id"]: p for p in pilot["participants"]}
    k = _by_kind(members)
    man = k["manufacturer"]
    top = TOPOLOGY[variant]
    fb = _forbidden(pilot)
    edges, load = _hub_and_edges(variant, members, fb)
    asg = _assignments(members, fb)
    demand = float(len(man))
    investment = sum(m.get("investment", 0.0) for m in man)
    v_direct = sum(m.get("saving", 0.0) for m in man)
    v_synergy = top["synergy"] * investment / INVEST_YEARS
    # aktivovaná kapacita dodavatelů technologie: projekty skutečně přidělené v mezích kapacity uzlu
    used = defaultdict(float)
    for t in asg["tech_supplier"].values():
        used[t] += 1.0
    v_capacity = sum(t.get("margin", 0.0) * used[t["id"]] for t in k["tech_supplier"])
    hhi = _hhi(load)
    v_resilience = RESILIENCE_SHARE * v_direct * (1.0 - hhi / 100.0)
    c_formation = top["edge_cost"] * len(edges)
    c_operation = top["member_cost"] * len(members)
    hubs_risk = sum(allp[h].get("risk", 0.0) * w for h, w in load.items()) / sum(load.values()) if load else 100.0
    c_risk = RISK_SHARE * v_direct * hubs_risk / 100.0
    omega = v_direct + v_synergy + v_capacity + v_resilience - c_formation - c_operation - c_risk
    return {"k": k, "man": man, "top": top, "edges": edges, "load": load, "asg": asg, "used": dict(used),
            "demand": demand, "investment": investment, "v_direct": v_direct, "v_synergy": v_synergy,
            "v_capacity": v_capacity, "v_resilience": v_resilience, "c_formation": c_formation,
            "c_operation": c_operation, "c_risk": c_risk, "hhi": hhi, "omega": omega}


def evaluate(pilot: dict, variant: str, member_ids) -> dict:
    """Ω(S), tvrdá omezení, cíle MOO a MOST 2.0 pro strukturu varianty s danými účastníky."""
    allp = {p["id"]: p for p in pilot["participants"]}
    members = [allp[i] for i in sorted(set(member_ids))]
    c = _core(pilot, variant, members)
    k, man, top, edges, load, used = c["k"], c["man"], c["top"], c["edges"], c["load"], c["used"]
    legal = _legal(pilot, members, edges)
    demand, investment, v_direct = c["demand"], c["investment"], c["v_direct"]
    v_synergy, v_capacity, v_resilience = c["v_synergy"], c["v_capacity"], c["v_resilience"]
    c_formation, c_operation, c_risk, hhi, omega = (c["c_formation"], c["c_operation"], c["c_risk"], c["hhi"],
                                                    c["omega"])
    capacity, caps = _capacity(variant, k)
    capital = sum(f.get("capital", 0.0) for f in k["finance"])
    nodes = _node_problems(variant, members, edges, load, c["asg"])
    if not math.isfinite(omega):
        raise ValueError(f"Omega is not finite for variant {variant} (input values too large)")
    omega_r = round(omega, 6)                 # ven i do DB jde zaokrouhlené Ω, podmínka se počítá z něj
    eq = sum(p.get("evidence_quality", 0.0) for p in members) / len(members) if members else 0.0
    # regionalita = podíl přidělených projektových vztahů (dodavatel, specialista, ověřovatel → podnik)
    # uvnitř jednoho regionu; měří se na každém projektu, ne na počtu podniků u koordinátora
    pairs = [(n_id, m_id) for a in c["asg"].values() for m_id, n_id in a.items()]
    regional = 100.0 * sum(1 for n_id, m_id in pairs if allp[n_id]["region"] == allp[m_id]["region"]) / len(pairs) \
        if pairs else 0.0
    res = {
        "variant": variant, "members": [p["id"] for p in members], "edges": [list(e) for e in edges],
        "demand": demand, "capacity": capacity, "capacity_by_role": caps,
        "investment": round(investment, 6), "capital": round(capital, 6),
        "omega_parts": {"V_direct": round(v_direct, 6), "V_synergy": round(v_synergy, 6),
                        "V_capacity": round(v_capacity, 6), "V_resilience": round(v_resilience, 6),
                        "C_formation": round(c_formation, 6), "C_operation": round(c_operation, 6),
                        "C_risk": round(c_risk, 6)},
        "omega": round(omega, 6),
        "objectives": {"omega": round(omega, 6), "cost": round(c_formation + c_operation, 6),
                       "resilience": round(100.0 - hhi, 6), "concentration": round(hhi, 6),
                       "months": round(top["months"] + len(edges) / 20.0, 6), "regional": round(regional, 6)},
        "legal": "PASS" if legal else "FAIL",
        "evidence_quality": round(eq, 6),
        "has_predicted": any(p.get("evidence_status") == "PREDICTED" for p in members),
        "node_problems": nodes,
    }
    res["epe"] = epe(pilot, variant, members, res, used, load, c["asg"])
    viability = res["epe"]["viability"]
    # nezbytný účastník: stejná podmínka jako v jeho profilu (přínos ≥ náklad + vnější možnost)
    essential_ok = all(pr["benefit"] >= pr["cost"] + pr["outside_option"]
                       for pr in res["epe"]["profiles"] if pr["essential"])
    res["constraints"] = {
        "Legal": legal,
        "Omega>0": omega_r > 0,                   # Economic Equilibrium: struktura musí vytvářet hodnotu
        "NoRejectedEvidence": not any(p.get("evidence_status") == "REJECTED" for p in members),
        "Capacity>=Demand": demand > 0 and capacity >= demand,
        "NodeCapacity": not nodes["overloaded"] and not nodes["unassigned"],   # žádný uzel nad svou kapacitou
        "AllMembersConnected": not nodes["isolated"],                          # člen bez vztahu do sítě nepatří
        "Financial": investment > 0 and capital >= investment,
        "ParticipantViability>=min": viability >= VIABILITY_MIN,
        "EssentialBenefit>=Cost": essential_ok,
        "EvidenceQuality>=threshold": eq >= EVIDENCE_MIN,
    }
    res["hard_constraints_pass"] = all(res["constraints"].values())
    res["most"] = most2(res)
    return res


def _roles_ok(variant, members_ids, pilot) -> bool:
    allp = {p["id"]: p for p in pilot["participants"]}
    k = _by_kind([allp[i] for i in members_ids])
    if not k["manufacturer"]:
        return False
    capacity, _ = _capacity(variant, k)
    inv = sum(m.get("investment", 0.0) for m in k["manufacturer"])
    cap = sum(f.get("capital", 0.0) for f in k["finance"])
    if not (capacity >= len(k["manufacturer"]) and cap >= inv):
        return False
    members = [allp[i] for i in members_ids]          # i kapacita jednotlivých uzlů (stejně jako NodeCapacity)
    fb = _forbidden(pilot)
    edges, load = _hub_and_edges(variant, members, fb)
    nodes = _node_problems(variant, members, edges, load, _assignments(members, fb))
    return not nodes["overloaded"] and not nodes["unassigned"]


# --- EPE -----------------------------------------------------------------------------------------------
def epe(pilot, variant, members, res, used, load, asg) -> dict:
    """PARTICIPANT PARTICIPATION PROFILE pro každého účastníka. Nic nepřiděluje ani nemění smlouvy."""
    k = _by_kind(members)
    n = len(members)
    man = k["manufacturer"]
    op_share = TOPOLOGY[variant]["member_cost"]
    syn_rate = TOPOLOGY[variant]["synergy"] / INVEST_YEARS
    projects = float(len(man))
    ids = [p["id"] for p in members]
    profiles = []
    for p in members:
        kind = p["kind"]
        if kind == "manufacturer":
            brings, gets = "energeticka potreba a investice", "uspory energie"
            benefit = p.get("saving", 0.0) + syn_rate * p.get("investment", 0.0)
            cost = ANNUITY * p.get("investment", 0.0) + op_share
        elif kind == "tech_supplier":
            brings, gets = "technologie", "nove zakazky"
            benefit = p.get("margin", 0.0) * used.get(p["id"], 0.0)
            cost = op_share
        elif kind == "finance":
            brings, gets = "kapital", "financovatelne projekty"
            share = p.get("capital", 0.0) / res["capital"] if res["capital"] else 0.0
            benefit = p.get("margin", 0.0) * res["investment"] * share
            cost = op_share
        else:   # integrator, energy_specialist, verifier
            brings = {"integrator": "koordinace a integrace", "energy_specialist": "energeticke audity",
                      "verifier": "overeni uspor"}[kind]
            gets = "zakazky"
            if kind == "integrator" and variant in ("A", "C"):
                handled = load.get(p["id"], 0.0)            # A a C: integrátor řídí své projekty
            elif kind in ASSIGNED_ROLES:
                handled = float(sum(1 for x in asg[kind].values() if x == p["id"]))   # skutečně přidělené
            else:
                handled = projects / max(1, len(k[kind]))   # integrátor v B, D, E: projekty rovným dílem
            benefit = p.get("fee", 0.0) * handled
            cost = op_share
        outside = p.get("outside_option", 0.0)
        denom = benefit + cost + outside
        score = 100.0 * benefit / denom if denom > 0 and benefit > 0 else 0.0
        rest = [i for i in ids if i != p["id"]]
        essential = not _roles_ok(variant, rest, pilot)
        profiles.append({"participant": p["id"], "kind": kind, "brings": brings, "gets": gets,
                         "benefit": benefit, "cost": cost, "risk": p.get("risk", 0.0),
                         "outside_option": outside, "participation_score": round(min(100.0, score), 6),
                         "essential": essential,
                         "conditions": "benefit >= cost + outside_option" if outside else "benefit >= cost",
                         "evidence_status": p.get("evidence_status", "UNVERIFIED")})
    ok = sum(1 for pr in profiles if pr["benefit"] >= pr["cost"])
    return {"profiles": profiles, "viability": round(100.0 * ok / n, 6) if n else 0.0}


# --- MOST 2.0 a NFS ------------------------------------------------------------------------------------
def nfs_band(nfs: float) -> str:
    for lo, name in NFS_BANDS:
        if nfs >= lo:
            return name
    raise ValueError(f"NFS out of range: {nfs}")      # NaN nebo záporné NFS je chyba výpočtu, ne pásmo


def most2(res: dict) -> dict:
    """7 dimenzí MOST EQUILIBRIUM + Sustainability. Regulatorní dimenze je brána, ne součást průměru."""
    gross = sum(res["omega_parts"][x] for x in ("V_direct", "V_synergy", "V_capacity", "V_resilience"))
    u = res["demand"] / res["capacity"] if res["capacity"] > 0 else math.inf
    inv = res["investment"]
    dims = {
        "EE": max(0.0, min(100.0, 100.0 * res["omega"] / gross)) if gross > 0 else 0.0,
        "OE": 0.0 if u > 1 else (100.0 if u <= 0.8 else 100.0 - 250.0 * (u - 0.8)),
        "NE": res["objectives"]["resilience"],
        "CE": 0.0 if inv <= 0 else min(100.0, 100.0 * (res["capital"] / inv) / 1.25),
        "IE": res["evidence_quality"],
        "IncE": res["epe"]["viability"],
        "SE": 0.0 if inv <= 0 else min(100.0, 100.0 * (res["omega_parts"]["V_direct"] / inv) / 0.2),
    }
    dims = {k2: round(v, 6) for k2, v in dims.items()}
    nfs = round(sum(dims[d] for d in NFS_DIMS) / len(NFS_DIMS), 6)
    return {"regulatory_gate": res["legal"], "dimensions": dims, "NFS": nfs, "NFS_band": nfs_band(nfs)}


def status_of(res: dict) -> str:
    if res["legal"] != "PASS" or not res["hard_constraints_pass"]:
        return "REJECTED"
    if res["has_predicted"]:
        return "SCENARIO"
    return "READY" if res["most"]["NFS"] >= READY_NFS else "PROPOSED"


# --- generátor variant ------------------------------------------------------------------------------
def select_members(pilot: dict, variant: str, include_predicted: bool = False) -> list[str]:
    """Účastníci varianty: podpůrné role podle topologie, podniky podle výnosnosti do kapacity a kapitálu."""
    ps = [p for p in pilot["participants"] if p.get("evidence_status") != "REJECTED"
          and (include_predicted or p.get("evidence_status") != "PREDICTED")]
    k = _by_kind(ps)
    fb = _forbidden(pilot)
    support = []
    for role in ROLE_NEEDS[variant]:
        if variant == "A" and role == "integrator":
            # jeden centrální integrátor: ten s největší kapacitou
            support += sorted(k[role], key=lambda p: (-p.get("capacity", 0.0), p["id"]))[:1]
        else:
            support += k[role]
    # kapacita a kapitál pro výběr podniků
    sk = _by_kind(support)
    capacity, _ = _capacity(variant, sk)
    capital = sum(f.get("capital", 0.0) for f in sk["finance"])
    regions_ok = None
    if variant == "C":
        regions_ok = {i["region"] for i in sk["integrator"]}
    chosen, inv = [], 0.0
    for m in sorted(k["manufacturer"], key=lambda m: (-(m.get("saving", 0.0) / max(m.get("investment", 1.0), 1.0)),
                                                       m["id"])):
        if regions_ok is not None and m["region"] not in regions_ok:
            continue
        if len(chosen) + 1 > capacity or inv + m.get("investment", 0.0) > capital:
            continue
        trial = support + chosen + [m]
        edges, load = _hub_and_edges(variant, trial, fb)
        nodes = _node_problems(variant, trial, edges, load, _assignments(trial, fb))
        if nodes["overloaded"] or nodes["unassigned"]:
            continue                          # uzel by překročil kapacitu / podnik nemá povoleného dodavatele
        chosen.append(m)
        inv += m.get("investment", 0.0)
    # podpůrný účastník bez jediného vztahu do struktury nepatří (nic nedodává, nesmí dostat přínos ani podíl)
    members = support + chosen
    for _ in range(len(members)):
        edges, _load = _hub_and_edges(variant, members, fb)
        linked = {x for e in edges for x in e}
        kept = [p for p in members if p["id"] in linked or p["kind"] == "manufacturer"]
        if len(kept) == len(members):
            break
        members = kept
    return sorted(p["id"] for p in members)


def dominates(a: dict, b: dict) -> bool:
    better = False
    for key, sense in OBJECTIVES:
        x, y = a[key], b[key]
        if (sense == "max" and x < y) or (sense == "min" and x > y):
            return False
        if x != y:
            better = True
    return better


def pareto(structures: list[dict]) -> list[str]:
    """Pareto množina jen z právně přípustných struktur se splněnými tvrdými omezeními (invariant 12)."""
    cand = [s for s in structures if s["legal"] == "PASS" and s["hard_constraints_pass"] and not s["has_predicted"]]
    return sorted(s["structure_key"] for s in cand
                  if not any(dominates(o["objectives"], s["objectives"]) for o in cand if o is not s))


# --- NVD: marginální příspěvek a Shapley -------------------------------------------------------------------
def shapley(players: list[str], v, seed: int = 0, samples: int = 200) -> dict:
    """Shapleyho hodnoty. Přesně pro n ≤ 12, jinak Monte Carlo přes permutace se semínkem.

    Obě cesty jsou efektivní: součet = v(N) − v(∅) (každá permutace rozdělí přesně tento rozdíl).
    """
    players = sorted(players)
    n = len(players)
    cache = {}

    def val(c):
        key = frozenset(c)
        if key not in cache:
            cache[key] = Decimal(repr(float(v(key))))
        return cache[key]

    phi = {p: Decimal(0) for p in players}
    if n <= EXACT_SHAPLEY_MAX:
        fact = [math.factorial(i) for i in range(n + 1)]
        for p in players:
            others = [q for q in players if q != p]
            for r in range(n):
                w = Decimal(fact[r] * fact[n - r - 1]) / Decimal(fact[n])
                for c in itertools.combinations(others, r):
                    phi[p] += w * (val(set(c) | {p}) - val(c))
        method = "EXACT"
    else:
        rng = random.Random(seed)
        for _ in range(samples):
            order = players[:]
            rng.shuffle(order)
            cur = set()
            prev = val(cur)
            for p in order:
                cur.add(p)
                now = val(cur)
                phi[p] += now - prev
                prev = now
        phi = {p: x / samples for p, x in phi.items()}
        method = f"MONTE_CARLO(seed={seed},samples={samples})"
    total = sum(phi.values())
    grand = val(players) - val([])
    if abs(total - grand) > Decimal("1e-6") * max(Decimal(1), abs(grand)):
        raise AssertionError(f"Shapley efficiency violated: {total} != {grand}")
    return {"values": {p: float(x) for p, x in phi.items()}, "method": method,
            "sum": float(total), "grand_coalition": float(grand)}


def marginal(players: list[str], v) -> dict:
    full = frozenset(players)
    vn = v(full)
    return {p: float(vn - v(full - {p})) for p in sorted(players)}


def coalition_value(pilot: dict, variant: str):
    """v(C) = Ω struktury složené jen z C, když C splní role, kapacitu a financování; jinak 0."""
    def v(c):
        c = sorted(c)
        if not c or not _roles_ok(variant, c, pilot):
            return 0.0
        return evaluate_light(pilot, variant, c)      # i záporná hodnota: součet Shapley = Ω(S)
    return v


def evaluate_light(pilot, variant, member_ids) -> float:
    allp = {p["id"]: p for p in pilot["participants"]}
    members = [allp[i] for i in sorted(set(member_ids))]
    c = _core(pilot, variant, members)
    if not _legal(pilot, members, c["edges"]):
        return 0.0
    return c["omega"]


def nvd(pilot: dict, s: dict, seed: int = 0, samples: int = 200) -> dict:
    """Network Value Distribution: 5 oddělených kategorií hodnoty, příspěvky bez dvojího započtení.

    Shapleyho hodnota je analytický odhad, ne nárok na odměnu. Odměna a kredit z modelu nevznikají.
    """
    v = coalition_value(pilot, s["variant"])
    sh = shapley(s["members"], v, seed=seed, samples=samples)
    # křížová kontrola dvěma nezávislými výpočty: v(N) z coalition_value musí být Ω(S) z evaluate
    if not math.isclose(sh["grand_coalition"], s["omega"], rel_tol=1e-9, abs_tol=1e-6):
        raise AssertionError(f"v(N) {sh['grand_coalition']} != Omega {s['omega']}")
    if not math.isclose(sh["sum"], s["omega"], rel_tol=1e-9, abs_tol=1e-6):
        raise AssertionError("Shapley values do not sum to Omega")
    # na 6 desetin; zbytek zaokrouhlení jde k největšímu podílu, aby součet uložených hodnot byl přesně Ω(S)
    q6 = Decimal("0.000001")
    vals = {p: Decimal(repr(x)).quantize(q6) for p, x in sh["values"].items()}
    residual = Decimal(repr(s["omega"])).quantize(q6) - sum(vals.values())
    if abs(residual) > q6 * (len(vals) + 1) + Decimal("1e-6") * max(Decimal(1), abs(Decimal(repr(s["omega"])))):
        raise AssertionError(f"Shapley rounding residual too large: {residual}")
    if vals:
        top_p = min(vals, key=lambda p: (-abs(vals[p]), p))
        vals[top_p] += residual
    contributions = [{"participant": p, "value": float(x),
                      "double_count_key": f"{s['structure_key']}|{p}|CONTRIBUTION_VALUE|SHAPLEY"}
                     for p, x in sorted(vals.items())]
    # marginální příspěvek v(N) − v(N∖{i}): druhá metoda ze zadání (bod 9); součet se nerovná Ω a nesčítá se se Shapley
    marginal_contributions = [{"participant": p, "value": round(x, 6),
                               "double_count_key": f"{s['structure_key']}|{p}|CONTRIBUTION_VALUE|MARGINAL"}
                              for p, x in marginal(s["members"], v).items()]
    return {
        "categories": {
            "ECONOMIC_VALUE": {"value": s["omega_parts"]["V_direct"], "status": "ESTIMATED_NOT_VERIFIED"},
            "CONTRIBUTION_VALUE": {"method": sh["method"], "sum": round(sh["sum"], 6),
                                   "grand_coalition": round(sh["grand_coalition"], 6)},
            "NETWORK_VALUE": {"value": s["omega"]},
            "CONTRACTUAL_REWARD": {"value": None, "note": "only by a separate contract and verified performance"},
            "MOST_CREDIT": {"value": None, "note": "not created by a model; ERC only after verified result"},
        },
        "contributions": contributions,
        "marginal_contributions": marginal_contributions,
    }


# --- NFP ---------------------------------------------------------------------------------------------------
NFP_TYPES = {"A": "Discovery Permit", "B": "Formation Permit", "C": "Activation Permit", "D": "Verification Permit"}


def nfp(structure_key: str, tag: str, year: int, valid_until: str) -> list[dict]:
    """Záznamy NFP A–D: jen evidence mandátu. Bez práv, bez hodnoty, bez výhradnosti, odměna jen smlouvou.

    Kód NFP-<rok>-<8 hex z ID struktury>-<typ> je jednoznačný napříč běhy (jiný vstup = jiný kód)."""
    return [{"permit_code": f"NFP-{year:04d}-{tag}-{t}", "permit_type": f"NFP-{t}", "name": NFP_TYPES[t],
             "structure": structure_key, "mandate_holder": None,
             "mandate_scope": f"{NFP_TYPES[t]} for {structure_key}", "exclusivity_status": "NON_EXCLUSIVE",
             "contractual_status": "SEPARATE_CONTRACT_REQUIRED", "valid_until": valid_until, "status": "RECORDED",
             "creates_rights": False, "creates_obligation": False, "financial_value": None}
            for t in "ABCD"]


# --- běh ---------------------------------------------------------------------------------------------------
NS = uuid.UUID("6f1c2d1e-8a7b-4c55-9d3e-c1a1e0000013")


def _uid(*parts) -> uuid.UUID:
    return uuid.uuid5(NS, json.dumps([str(x) for x in parts], ensure_ascii=False))


def structure_id(h: str, key: str) -> uuid.UUID:
    """ID struktury = vstup + varianta. Semínko Shapley do ID nepatří (jinak by stejná struktura byla v DB dvakrát
    a příspěvky by se započetly dvakrát); store() odmítne uložit jiné parametry Shapley ke stejné struktuře."""
    return _uid("structure", h, key)


def input_hash(pilot: dict) -> str:
    return hashlib.sha256(json.dumps(pilot, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def run(pilot: dict, seed: int = 0, samples: int = 200) -> dict:
    validate(pilot)
    structures = []
    has_pred = any(p.get("evidence_status") == "PREDICTED" for p in pilot["participants"])
    for variant in "ABCDE":
        for scen in ((False, True) if has_pred else (False,)):
            members = select_members(pilot, variant, include_predicted=scen)
            if scen and not any(pilot_p.get("evidence_status") == "PREDICTED"
                                for pilot_p in pilot["participants"] if pilot_p["id"] in members):
                continue
            s = evaluate(pilot, variant, members)
            s["structure_key"] = f"{variant}-SCENARIO" if scen else variant
            s["name"] = VARIANTS[variant] + (" (scenar)" if scen else "")
            s["status"] = status_of(s)
            structures.append(s)
    front = pareto(structures)
    for s in structures:
        s["in_pareto"] = s["structure_key"] in front
    year = int(pilot["valid_until"][:4])
    permits, dist = [], {}
    h = input_hash(pilot)
    for key in front:
        s = next(x for x in structures if x["structure_key"] == key)
        permits += nfp(key, structure_id(h, key).hex[:8].upper(), year, pilot["valid_until"])
        dist[key] = nvd(pilot, s, seed=seed, samples=samples)
    return {"pilot": pilot.get("name"), "synthetic": bool(pilot.get("synthetic")), "model_version": MODEL_VERSION,
            "input_sha256": h, "seed": seed, "samples": samples, "gaps": gaps(pilot), "top_ecoi_pairs": top_pairs(pilot),
            "structures": structures, "pareto": front, "nvd": dist, "permits": permits}


# --- PostgreSQL --------------------------------------------------------------------------------------------

def _d(x):
    return None if x is None else Decimal(repr(float(x)))


def store(con, pilot: dict, out: dict) -> list[uuid.UUID]:
    """Uloží struktury, kandidáty, vztahy, profily, mezery, NFP a příspěvky. Stejný vstup = stejná ID."""
    from psycopg.types.json import Jsonb
    h = out["input_sha256"]
    allp = {p["id"]: p for p in pilot["participants"]}
    ins = "ON CONFLICT (id) DO NOTHING"
    ids = []
    shap_ref = f"model:{MODEL_VERSION}:{h[:12]}:seed={out['seed']}:samples={out['samples']}"
    for s in out["structures"]:
        sid = structure_id(h, s["structure_key"])
        ids.append(sid)
        prev = {r["evidence_reference"] for r in con.execute(
            "SELECT DISTINCT evidence_reference FROM contribution_records WHERE structure_id = %s AND method = "
            "'SHAPLEY'", (sid,))}
        if prev and prev != {shap_ref}:
            raise ValueError(f"structure {s['structure_key']} already stored with other Shapley parameters: {prev}")
        con.execute(
            "INSERT INTO economic_structures (id, structure_type, variant, structure_name, region, sector, "
            "formation_status, legal_status, hard_constraints_pass, in_pareto, has_predicted, "
            "estimated_network_value, stability_score, nfs_band, synthetic, input_sha256, model_version) "
            f"VALUES ({','.join(['%s'] * 17)}) {ins}",
            (sid, pilot.get("structure_type", "ENN"), s["variant"], s["name"], pilot.get("region"),
             pilot.get("sector"), s["status"], s["legal"], s["hard_constraints_pass"], s["in_pareto"],
             s["has_predicted"], _d(s["omega"]), _d(s["most"]["NFS"]), s["most"]["NFS_band"], out["synthetic"],
             h, MODEL_VERSION))
        prof = {pr["participant"]: pr for pr in s["epe"]["profiles"]}
        for pid in s["members"]:
            p = allp[pid]
            con.execute(f"INSERT INTO structure_candidates (id, structure_id, entity_id, external_ref, proposed_role, "
                        f"participation_status, evidence_status, confidence) VALUES (%s,%s,%s,%s,%s,'CANDIDATE',%s,%s) "
                        f"{ins}", (_uid("cand", sid, pid), sid, _uid("entity", pid), pid, p["kind"],
                                   p.get("evidence_status", "UNVERIFIED"), _d(p.get("evidence_quality"))))
        forbidden = {tuple(sorted(x)) for x in pilot.get("forbidden_pairs", [])}
        for a, b in s["edges"]:
            con.execute(f"INSERT INTO structure_relationships (id, structure_id, source_entity, target_entity, "
                        f"relationship_type, legal_status, valid_from) VALUES (%s,%s,%s,%s,'COOPERATES_WITH',%s,%s) "
                        f"{ins}", (_uid("rel", sid, a, b), sid, _uid("entity", a), _uid("entity", b),
                                   "FORBIDDEN" if (a, b) in forbidden else "ALLOWED", pilot["valid_from"]))
        for pid, pr in sorted(prof.items()):
            con.execute(f"INSERT INTO participation_profiles (id, structure_id, entity_id, contribution_type, "
                        f"expected_benefit, expected_cost, participation_score, essential, evidence_status) "
                        f"VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) {ins}",
                        (_uid("prof", sid, pid), sid, _uid("entity", pid), pr["brings"], _d(pr["benefit"]),
                         _d(pr["cost"]), _d(pr["participation_score"]), pr["essential"], pr["evidence_status"]))
        if s["has_predicted"]:
            pred = sorted(pid for pid in s["members"] if allp[pid].get("evidence_status") == "PREDICTED")
            con.execute(f"INSERT INTO structure_scenarios (id, structure_id, scenario_name, assumptions, "
                        f"expected_outcomes, risk_score, model_version) VALUES (%s,%s,%s,%s,%s,%s,%s) {ins}",
                        (_uid("scen", sid), sid, f"{s['structure_key']}: predicted participants",
                         Jsonb({"predicted_participants": pred}),
                         Jsonb({"omega": s["omega"], "NFS": s["most"]["NFS"], "status": s["status"]}),
                         _d(100.0 - s["most"]["NFS"]), MODEL_VERSION))
        if s["structure_key"] in out["nvd"]:
            for c in out["nvd"][s["structure_key"]]["contributions"]:
                con.execute(f"INSERT INTO contribution_records (id, structure_id, entity_id, contribution_type, "
                            f"contribution_value, value_category, method, double_count_key, evidence_reference, "
                            f"verification_status) VALUES (%s,%s,%s,%s,%s,'CONTRIBUTION_VALUE','SHAPLEY',%s,%s,"
                            f"'PREDICTED') {ins}",
                            (_uid("contrib", sid, c["participant"]), sid, _uid("entity", c["participant"]),
                             allp[c["participant"]]["kind"], _d(c["value"]), c["double_count_key"], shap_ref))
            for c in out["nvd"][s["structure_key"]]["marginal_contributions"]:
                con.execute(f"INSERT INTO contribution_records (id, structure_id, entity_id, contribution_type, "
                            f"contribution_value, value_category, method, double_count_key, evidence_reference, "
                            f"verification_status) VALUES (%s,%s,%s,%s,%s,'CONTRIBUTION_VALUE','MARGINAL',%s,%s,"
                            f"'PREDICTED') {ins}",
                            (_uid("contrib", sid, c["participant"], "MARGINAL"), sid, _uid("entity", c["participant"]),
                             allp[c["participant"]]["kind"], _d(c["value"]), c["double_count_key"],
                             f"model:{MODEL_VERSION}:{h[:12]}:marginal"))
    for g in out["gaps"]:
        con.execute(f"INSERT INTO formation_opportunities (id, structure_id, opportunity_type, description, "
                    f"expected_value, confidence, status, source_refs, valid_until) "
                    f"VALUES (%s,NULL,%s,%s,%s,%s,%s,%s,%s) {ins}",
                    (_uid("gap", h, g["opportunity_type"], g["description"]), g["opportunity_type"],
                     g["description"], _d(g["quantity"]), _d(g["certainty"]), g["status"], g["source_refs"],
                     g["valid_until"]))
    for pm in out["permits"]:
        sid = structure_id(h, pm["structure"])
        con.execute(f"INSERT INTO network_formation_permits (id, structure_id, permit_code, permit_type, "
                    f"mandate_holder, mandate_scope, exclusivity_status, contractual_status, valid_until, status) "
                    f"VALUES (%s,%s,%s,%s,NULL,%s,%s,%s,%s,%s) {ins}",
                    (_uid("nfp", h, pm["permit_code"]), sid, pm["permit_code"], pm["permit_type"],
                     pm["mandate_scope"], pm["exclusivity_status"], pm["contractual_status"], pm["valid_until"],
                     pm["status"]))
    con.commit()
    return ids


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="CLALE AENF (RHE 1.3), offline")
    ap.add_argument("--pilot", required=True)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--samples", type=int, default=200)
    ap.add_argument("--store", action="store_true")
    ap.add_argument("--dsn")
    a = ap.parse_args(argv)
    if a.samples < 1:
        ap.error("--samples must be >= 1")
    with open(a.pilot, encoding="utf-8") as f:
        pilot = json.load(f)
    out = run(pilot, seed=a.seed, samples=a.samples)
    if a.store:
        from clale_core import pg
        with pg.connect(a.dsn) as con:
            pg.migrate(con)
            out["stored_structure_ids"] = [str(x) for x in store(con, pilot, out)]
    json.dump(out, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
