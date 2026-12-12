"""research_hacker_cycle() z RHE 1.0 (oddíl XVI), offline nad syntetickým světem.

    python -m clale_core.cycle --db clale.db --input data/SYNTHETIC/ --out reports/
"""
import argparse
import csv
import hashlib
import json
import os
from collections import defaultdict

from . import db, rhe
from .schema import SCOPE_CLAIM
from .labels import INFERRED, PREDICTED, UNKNOWN, VERIFIED
from .resolution import resolve
from .scoring import ALL_FEATURES, profile

MODEL_VERSION = "rhe-1.0"


def _hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def load_world(input_dir: str) -> dict:
    with open(os.path.join(input_dir, "world.json"), encoding="utf-8") as f:
        return json.load(f)


def research_hacker_cycle(con, world: dict) -> dict[str, list[dict]]:
    src = world["source"]
    base = {k: src[k] for k in ("source_id", "source_url", "retrieved_at", "published_at", "license_status")}
    base["valid_from"] = src["published_at"]  # platnost záznamu (u vazeb RHE-09 povinná)

    def prov(raw) -> dict:
        return {**base, "raw_record_hash": _hash(raw), "verification_status": "SYNTHETIC"}

    db.put(con, "data_sources", src["source_id"], prov(src), name="synthetic world", kind="SYNTHETIC")
    for r in world["regulations"]:
        db.put(con, "regulations", r["key"], prov(r), legal_reference=r["legal_reference"], title=r["title"],
               legal_status="ADOPTED", application_date=None)
    cats = sorted({p["category"] for p in world["products"]})
    for c in cats:
        db.put(con, "product_categories", c, prov(c), name=c)
    for p in world["products"]:
        db.put(con, "products", p["key"], prov(p), category_key=p["category"], name=p["name"],
               verification_status_product="UNVERIFIED_CLAIM")

    # RHE-01/02: záznamy a sjednocení subjektů
    records = world["entities"]
    by_key = {e["key"]: e for e in records}
    canon, pairs = resolve(records)
    for e in records:
        db.put(con, "evidence_records", f"EV-{e['key']}", prov(e), entity_key=canon[e["key"]],
               claim="public company record (synthetic)")
    canon_keys = sorted(set(canon.values()))
    for k in canon_keys:
        e = by_key[k]
        db.put(con, "entities", k, prov(e), name=e["name"], region=e["region"], nace=e["nace"], role=e["role"],
               synthetic=1)
        for t in ("lei", "ico"):
            if e.get(t):
                db.put(con, "entity_identifiers", f"{k}:{t}", prov(e), entity_key=k, id_type=t, id_value=e[t])
        db.put(con, "entity_locations", f"{k}:hq", prov(e), entity_key=k, region=e["region"], address=e["address"])
        for f in ALL_FEATURES:
            v = e.get(f)
            db.put(con, "entity_fundamentals", f"{k}:{f}", prov(e), entity_key=k, metric=f, value=v,
                   label=UNKNOWN if v is None else (PREDICTED if f.startswith("uci_") else INFERRED),
                   evidence_key=f"EV-{k}")
    resolution_rows = [{"a": a, "b": b, "ems": round(m.ems, 2), "decision": m.decision,
                        "conflicts": ",".join(m.conflicts)} for a, b, m in pairs]

    # RHE-07: dodavatelé a kapacity
    supplier_rows = []
    for o in world["supplier_offers"]:
        s_key = canon[o["supplier"]]
        scs = rhe.weighted(rhe.SCS_W, o["scs"])
        cls = rhe.capacity_class(o["declared"], o["references"], o["confirmed"])
        db.put(con, "suppliers", s_key, prov(o), entity_key=s_key, scs=scs)
        db.put(con, "supplier_capacities", f"{s_key}:{o['category']}", prov(o), supplier_key=s_key,
               category_key=o["category"], capacity=o["capacity"], capacity_class=cls,
               confirmed_by_supplier=int(o["confirmed"]))
        supplier_rows.append({"supplier": s_key, "category": o["category"], "regions": "|".join(o["regions"]),
                              "capacity": o["capacity"], "capacity_class": cls, "SCS": round(scs, 2)})

    # RHE-03..06, 09, 10: odběratelé
    company_rows, reg_rows, demand_rows, product_rows, network_rows = [], [], [], [], []
    demand_by_cell = defaultdict(float)
    for k in canon_keys:
        e = by_key[k]
        if e["role"] != "buyer":
            continue
        sig = world["buyer_signals"][k]
        values = {f: e.get(f) for f in ALL_FEATURES}
        prof = profile(values, e["n_sources"], e["recency"], e["reliability"], e["consistent"])
        # chybějící EPI se neodhaduje: do OPS jde konzervativně 0 a v mapě má štítek UNKNOWN
        ev = f"EV-{k}"
        # RHE-04
        ris = rhe.weighted(rhe.RIS_W, sig["ris"])
        rs = rhe.rs_class(**sig["rs_flags"])
        scope_ev = None
        if sig["rs_flags"]["scope_evidence"]:
            # vlastní důkaz působnosti předpisu, ne obecný záznam o firmě
            scope_ev = f"EV-SCOPE-{k}-{sig['regulation']}"
            db.put(con, "evidence_records", scope_ev, prov(sig["rs_flags"]), entity_key=k,
                   claim=f"{SCOPE_CLAIM} {sig['regulation']} applies to {k} (synthetic)")
        db.put(con, "entity_regulatory_exposure", f"{k}:{sig['regulation']}", prov(sig), entity_key=k,
               regulation_key=sig["regulation"], ris=ris, rs_class=rs, scope_evidence_key=scope_ev,
               label=VERIFIED if rs in ("RS4", "RS5") else INFERRED)
        reg_rows.append({"entity": k, "regulation": sig["regulation"], "RIS": round(ris, 2), "RS": rs,
                         "legal_obligation_confirmed": rs in ("RS4", "RS5")})
        # RHE-05
        dp = rhe.predict_demand(sig["fdi"], sig["months"], sig["p_purchase_given_need"])
        db.put(con, "demand_predictions", f"DP-{k}", prov(sig), entity_key=k, demand_category=sig["category"],
               predicted_need=sig["category"], prediction_horizon=dp.horizon or "BEYOND_60",
               fdi=dp.fdi, probability=dp.p_need, purchase_probability=dp.p_purchase,
               estimated_value_min=sig["value_min"], estimated_value_max=sig["value_max"],
               confidence_score=prof["OPC"], model_version=MODEL_VERSION, label=PREDICTED, evidence_key=ev)
        demand_rows.append({"entity": k, "category": sig["category"], "horizon": dp.horizon, "FDI": round(dp.fdi, 2),
                            "p_need": round(dp.p_need, 3), "p_purchase": round(dp.p_purchase, 3), "label": PREDICTED})
        if dp.horizon is not None:
            demand_by_cell[(sig["category"], e["region"], dp.horizon)] += sig["volume"] * dp.p_need
        # RHE-06
        best_p, best_pfs = max(((p, rhe.weighted(rhe.PFS_W, s)) for p, s in sig["pfs"].items()),
                               key=lambda x: (x[1], x[0]))
        product_rows.append({"entity": k, "category": sig["category"], "best_product": best_p,
                             "PFS": round(best_pfs, 2)})
        # RHE-09: síť odběratel + nejlepší dodavatel kategorie v regionu
        cands = [s for s in supplier_rows if s["category"] == sig["category"] and e["region"] in s["regions"]]
        sns = rhe.weighted(rhe.SNS_W, sig["sns"])
        members = [k] + ([max(cands, key=lambda s: (s["SCS"], s["supplier"]))["supplier"]] if cands else [])
        if len(members) > 1:
            db.put(con, "entity_relationships", f"{members[1]}>{k}", prov(sig), source_key=members[1], target_key=k,
                   relationship_type="SUPPLIES_TO", confidence=sns, label=PREDICTED, evidence_key=ev)
        db.put(con, "synergy_networks", f"NET-{k}", prov(sig), name=f"{sig['regulation']} {k}",
               members="|".join(members), sns=sns, label=PREDICTED)
        network_rows.append({"network": f"NET-{k}", "members": "|".join(members), "SNS": round(sns, 2),
                             "relationship": "SUPPLIES_TO" if len(members) > 1 else "",
                             "label": PREDICTED})
        company_rows.append({"entity": k, "region": e["region"], "_scores": {
            "FDI": dp.fdi, "EPI": prof["EPI"] if prof["EPI"] is not None else 0.0, "RIS": ris, "SNS": sns,
            "PFS": best_pfs, "OPC": prof["OPC"]}, "_most": sig["most"], "category": sig["category"],
            "horizon": dp.horizon, "DAI": round(prof["DAI"], 2),
            "EPI_label": UNKNOWN if prof["EPI"] is None else INFERRED})

    # RHE-08: mezery podle kategorie × regionu × horizontu
    gap_rows, shga_rows = [], []
    egi_by_cell = {}
    for (cat, region, hz), d in sorted(demand_by_cell.items()):
        caps = [(s["capacity_class"], s["capacity"]) for s in supplier_rows
                if s["category"] == cat and region in s["regions"]]
        g = rhe.egi(d, caps)
        verified = sum(c for cls, c in caps if cls in rhe.VERIFIED_CAPACITY_CLASSES)
        adjacent_c2 = sum(
            s["capacity"] for s in supplier_rows
            if s["category"] == cat
            and s["capacity_class"] in rhe.VERIFIED_CAPACITY_CLASSES
            and region not in s["regions"]
        )
        hole = rhe.supply_hole(d, verified, adjacent_c2)
        egi_by_cell[(cat, region, hz)] = g
        db.put(con, "market_gaps", f"GAP-{cat}-{region}-{hz}", prov([cat, region, hz]), category_key=cat,
               region=region, horizon=hz, demand=d, verified_supply=verified, egi=g, label=PREDICTED)
        gap_rows.append({"category": cat, "region": region, "horizon": hz, "predicted_demand": round(d, 2),
                         "verified_supply_C2": verified, "EGI": round(g, 2)})
        if hole.gap_units > 0:
            shga_rows.append({
                "category": cat,
                "region": region,
                "horizon": hz,
                "predicted_demand": round(d, 2),
                "local_verified_supply_C2": verified,
                "adjacent_verified_supply_C2": round(hole.adjacent_verified_supply, 2),
                "gap_units": round(hole.gap_units, 2),
                "arbitrage_possible": hole.arbitrage_possible,
                "needs_new_capacity": hole.needs_new_capacity,
            })

    # RHE-10: OPS + MOST gate
    opp_rows = []
    for c in company_rows:
        sc = dict(c["_scores"], EGI=egi_by_cell.get((c["category"], c["region"], c["horizon"]), 0.0))
        o = rhe.ops(sc)
        gate = rhe.most_gate(c["_most"])
        db.put(con, "opportunities", f"OP-{c['entity']}", prov(sc), entity_key=c["entity"], ops=o,
               gate=gate.status, label=PREDICTED)
        for comp, v in sc.items():
            db.put(con, "opportunity_scores", f"OP-{c['entity']}:{comp}", prov(sc),
                   opportunity_key=f"OP-{c['entity']}", component=comp, value=v)
        opp_rows.append({"entity": c["entity"], "region": c["region"], "OPS": round(o, 2), "gate": gate.status,
                         "failed_checks": ",".join(gate.failed), "DAI": c["DAI"], "EPI_label": c["EPI_label"],
                         **{k: round(v, 2) for k, v in sc.items()}})
    con.commit()
    # právní STOP příležitost z mapy vyřadí (invariant 5); zůstane jen v auditu
    ranked = sorted((r for r in opp_rows if r["gate"] != "STOP"), key=lambda r: (-r["OPS"], r["entity"]))
    stopped = sorted((r for r in opp_rows if r["gate"] == "STOP"), key=lambda r: r["entity"])
    radars = {
        "company_opportunity_map": ranked,
        "regulatory_exposure_radar": reg_rows,
        "future_demand_radar": demand_rows,
        "product_opportunity_finder": product_rows,
        "supplier_capacity_map": supplier_rows,
        "economic_gap_radar": sorted(gap_rows, key=lambda r: (-r["EGI"], r["category"], r["region"], r["horizon"])),
        "synergy_network_map": network_rows,
        "supply_hole_radar": sorted(shga_rows,
                                    key=lambda r: (-r["gap_units"], r["category"], r["region"], r["horizon"])),
    }
    audit = {"entity_resolution_audit": resolution_rows, "stopped_opportunities": stopped}
    return {"radars": radars, "audit": audit}


OPP_FIELDS = ("entity", "region", "OPS", "gate", "failed_checks", "DAI", "EPI_label", "FDI", "EPI", "RIS", "SNS",
              "PFS", "OPC", "EGI")
# pevné hlavičky: i prázdný radar se zapíše (přepíše starý soubor), aby ve složce nezůstala stará data
FIELDS = {
    "company_opportunity_map": OPP_FIELDS,
    "regulatory_exposure_radar": ("entity", "regulation", "RIS", "RS", "legal_obligation_confirmed"),
    "future_demand_radar": ("entity", "category", "horizon", "FDI", "p_need", "p_purchase", "label"),
    "product_opportunity_finder": ("entity", "category", "best_product", "PFS"),
    "supplier_capacity_map": ("supplier", "category", "regions", "capacity", "capacity_class", "SCS"),
    "economic_gap_radar": ("category", "region", "horizon", "predicted_demand", "verified_supply_C2", "EGI"),
    "synergy_network_map": ("network", "members", "SNS", "relationship", "label"),
    "supply_hole_radar": ("category", "region", "horizon", "predicted_demand", "local_verified_supply_C2",
                          "adjacent_verified_supply_C2", "gap_units", "arbitrage_possible", "needs_new_capacity"),
    "entity_resolution_audit": ("a", "b", "ems", "decision", "conflicts"),
    "stopped_opportunities": OPP_FIELDS,
}


def _write_csv(path: str, name: str, rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS[name])  # řádek s jiným sloupcem = chyba (ValueError)
        w.writeheader()
        w.writerows(rows)


def write_reports(out_dir: str, reports: dict) -> list[str]:
    """8 radarů do out_dir, auditní výstupy do out_dir/audit/. Vrací cesty zapsaných radarů."""
    os.makedirs(os.path.join(out_dir, "audit"), exist_ok=True)
    written = []
    for name, rows in reports["radars"].items():
        path = os.path.join(out_dir, f"{name}.csv")
        _write_csv(path, name, rows)  # chyba zápisu vyhodí výjimku, takže v seznamu jsou jen zapsané soubory
        written.append(path)
    for name, rows in reports["audit"].items():
        _write_csv(os.path.join(out_dir, "audit", f"{name}.csv"), name, rows)
    return written


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", default="radary", help="složka pro radary (výchozí: radary/)")
    a = ap.parse_args(argv)
    reports = research_hacker_cycle(db.connect(a.db), load_world(a.input))
    written = write_reports(a.out, reports)
    print(f"{len(written)} radarů -> {a.out}, audit -> {os.path.join(a.out, 'audit')}")


if __name__ == "__main__":
    main()
