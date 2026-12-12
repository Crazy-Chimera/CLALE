"""CIOD: Czech Industrial Opportunity Discovery nad PostgreSQL (RHE 1.1, Etapa 1 + oddíl IX).

    python -m clale_core.ciod --input data/SYNTHETIC/ --out reports/ [--dsn "..."]

Postup: zdrojové záznamy beze změny do source_records → normalizace a kontrola identifikátorů →
sjednocení subjektů (EMS) → důkazy → regulace a regulatorní expozice → predikce poptávky → dodavatelé a kapacity
→ EGI → příležitosti (EOS, OPC, AP, pásmo, MOST) → vazby a sítě → reporty z oddílu XII.

Identifikátory řádků jsou UUID v5 z přirozeného klíče, takže stejný vstup dá stejnou databázi i stejné reporty
a opakovaný běh do téže databáze nic nezdvojí (ON CONFLICT DO NOTHING).
"""
import argparse
import csv
import hashlib
import json
import os
import uuid
from collections import defaultdict

from psycopg.types.json import Jsonb

from . import pg, rhe
from .cycle import load_world
from .normalize import cz_vat_valid, ico_valid, lei_valid, standard_record
from .resolution import resolve
from .scoring import ALL_FEATURES, profile

MODEL_VERSION = "rhe-1.1"
NS = uuid.UUID("6f1c2d1e-8a7b-4c55-9d3e-c1a1e0000011")
VALIDATORS = {"ico": ico_valid, "lei": lei_valid, "vat": cz_vat_valid}
HORIZON_LABEL = {"0-6": "0–6 měsíců", "6-12": "6–12 měsíců", "12-24": "12–24 měsíců", "24-60": "24–60 měsíců"}
SCOPE_TAG = "regulation scope [{}]: "  # ID předpisu v důkazu působnosti, viz check_confirmed_exposure


def uid(*parts) -> uuid.UUID:
    return uuid.uuid5(NS, "|".join(str(p) for p in parts))


def content_hash(raw) -> str:
    return hashlib.sha256(json.dumps(raw, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _insert(con, table: str, row: dict) -> uuid.UUID:
    cols = list(row)
    vals = [_adapt(v) for v in row.values()]
    con.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) "
                f"ON CONFLICT (id) DO NOTHING", vals)
    return row["id"]


def _adapt(v):
    if isinstance(v, dict):
        return Jsonb(v)
    return v


def valid_ids(e: dict) -> tuple[dict, dict]:
    """Rozdělí identifikátory na platné a neplatné (RIEC: neplatné identifikátory se nepoužijí pro sloučení)."""
    ok, bad = {}, {}
    for t, check in VALIDATORS.items():
        v = e.get(t)
        if v:
            (ok if check(v) else bad)[t] = v
    return ok, bad


def run(con, world: dict) -> dict:
    src = world["source"]
    published = src["published_at"]
    ds = _insert(con, "data_sources", {"id": uid("ds", src["source_id"]), "source_name": src["source_id"],
                                       "source_type": "SYNTHETIC", "base_url": src["source_url"],
                                       "access_method": "file", "license_status": src["license_status"],
                                       "update_frequency": "on demand"})
    srec = {}

    def source_record(external_id: str, record_type: str, raw) -> uuid.UUID:
        std = standard_record(src["source_id"], external_id, record_type, raw if isinstance(raw, dict) else {"v": raw},
                              published, 1.0)
        rid = _insert(con, "source_records", {
            "id": uid("sr", external_id, content_hash(raw)), "source_id": ds, "external_id": external_id,
            "record_type": record_type, "raw_data": std, "content_hash": content_hash(raw),
            "published_at": published, "retrieved_at": src["retrieved_at"], "processing_status": "PROCESSED"})
        srec[external_id] = rid
        return rid

    def evidence(key: str, entity_id, external_id: str, etype: str, claim: str, status: str) -> uuid.UUID:
        return _insert(con, "evidence_records", {
            "id": uid("ev", key), "entity_id": entity_id, "source_record_id": srec[external_id],
            "evidence_type": etype, "claim": claim, "evidence_strength": 50, "confidence": 50,
            "valid_from": published, "verification_status": status})

    # 1. původní záznamy beze změny
    for e in world["entities"]:
        source_record(e["key"], "company_record", e)
    for r in world["regulations"]:
        source_record(r["key"], "regulation", r)
    for p in world["products"]:
        source_record(p["key"], "product", p)
    for k, sig in world["buyer_signals"].items():
        source_record(f"SIG-{k}", "opportunity_signals", sig)
    for o in world["supplier_offers"]:
        source_record(f"OFF-{o['supplier']}-{o['category']}", "supplier_offer", o)

    # 2.–5. normalizace, kontrola identifikátorů, sjednocení
    ids = {e["key"]: valid_ids(e) for e in world["entities"]}
    clean = [{**{k: v for k, v in e.items() if k not in VALIDATORS}, **ids[e["key"]][0]} for e in world["entities"]]
    canon, pairs = resolve(clean)
    by_key = {e["key"]: e for e in world["entities"]}
    entity_id = {}
    for k in sorted(set(canon.values())):
        e = by_key[k]
        entity_id[k] = _insert(con, "entities", {
            "id": uid("ent", k), "legal_name": e["name"], "country_code": "CZ", "entity_type": e["role"],
            "nace_code": e["nace"], "website": e["domain"]})
    company_ev = {}
    for e in world["entities"]:
        c = canon[e["key"]]
        company_ev[e["key"]] = evidence(f"company:{e['key']}", entity_id[c], e["key"], "company_record",
                                        "company identity and profile (synthetic)", "UNVERIFIED")
        ok, bad = ids[e["key"]]
        for t, v in sorted({**ok, **bad}.items()):
            con.execute("""INSERT INTO entity_identifiers (id, entity_id, identifier_type, identifier_value,
                country_code, verification_status, evidence_id) VALUES (%s, %s, %s, %s, 'CZ', %s, %s)
                ON CONFLICT DO NOTHING""", (uid("idf", t, v), entity_id[c], t, v,
                                            "UNVERIFIED" if t in ok else "REJECTED", company_ev[e["key"]]))
        if e["key"] == c:
            _insert(con, "entity_locations", {"id": uid("loc", c), "entity_id": entity_id[c], "address": e["address"],
                                              "country_code": "CZ", "region": e["region"],
                                              "location_type": "registered_office",
                                              "evidence_id": company_ev[e["key"]]})

    # regulace a pravidla
    rule_id, reg_ref, reg_id = {}, {}, {}
    for r in world["regulations"]:
        reg = _insert(con, "regulations", {"id": uid("reg", r["key"]), "legal_reference": r["legal_reference"],
                                           "title": r["title"], "jurisdiction": "EU", "legal_status": "ADOPTED"})
        rule_id[r["key"]] = _insert(con, "regulatory_rules", {
            "id": uid("rule", r["key"]), "regulation_id": reg, "rule_name": r["key"],
            "demand_categories": r["categories"], "legal_review_status": "NOT_REVIEWED"})
        reg_ref[r["key"]] = r["legal_reference"]
        reg_id[r["key"]] = reg

    # produkty, dodavatelé, kapacity
    product_id = {p["key"]: _insert(con, "products", {
        "id": uid("prod", p["key"]), "product_name": p["name"], "product_category": p["category"],
        "verification_status": "UNVERIFIED"}) for p in world["products"]}
    first_product = {}
    for p in world["products"]:
        first_product.setdefault(p["category"], p["key"])
    suppliers = []
    for o in world["supplier_offers"]:
        s = canon[o["supplier"]]
        scs = rhe.weighted(rhe.SCS_W, o["scs"])
        cls = rhe.capacity_class(o["declared"], o["references"], o["confirmed"])
        ext = f"OFF-{o['supplier']}-{o['category']}"
        ev = evidence(f"offer:{ext}", entity_id[s], ext, "supplier_offer", f"offers {o['category']}", "UNVERIFIED")
        pid = product_id[first_product[o["category"]]]
        _insert(con, "supplier_offers", {"id": uid("off", ext), "supplier_entity_id": entity_id[s], "product_id": pid,
                                         "geographic_coverage": {"regions": o["regions"]},
                                         "capability_score": round(scs, 2), "verification_status": "UNVERIFIED",
                                         "evidence_ids": [ev]})
        _insert(con, "supplier_capacity_assertions", {
            "id": uid("cap", ext), "supplier_entity_id": entity_id[s], "product_id": pid,
            "available_capacity": o["capacity"], "capacity_unit": "projects", "capacity_period": "year",
            "confirmation_method": "supplier_statement" if o["confirmed"] else "public_information",
            "confirmed_by_supplier": bool(o["confirmed"]), "capacity_class": cls})
        suppliers.append({"supplier": s, "category": o["category"], "regions": o["regions"], "capacity": o["capacity"],
                          "capacity_class": cls, "SCS": scs})

    # odběratelé: expozice, predikce, párování
    buyers, demand_by_cell = [], defaultdict(float)
    for k in sorted(set(canon.values())):
        e = by_key[k]
        if e["role"] != "buyer":
            continue
        sig = world["buyer_signals"][k]
        eid = entity_id[k]
        sig_ev = evidence(f"signals:{k}", eid, f"SIG-{k}", "opportunity_signals",
                          "regulatory, demand and network signals (synthetic)", "PARTIALLY_VERIFIED")
        rs = rhe.rs_class(**sig["rs_flags"])
        status = rhe.REGULATORY_STATUS[rs]
        exp_ev = [sig_ev]
        if status == "CONFIRMED":
            exp_ev = [evidence(f"scope:{k}:{sig['regulation']}", eid, f"SIG-{k}", "regulation_scope",
                               SCOPE_TAG.format(reg_id[sig["regulation"]])
                               + f"{reg_ref[sig['regulation']]} applies to {k} (synthetic)",
                               "VERIFIED"), sig_ev]
        ris = rhe.weighted(rhe.RIS_W, sig["ris"])
        _insert(con, "entity_regulatory_exposure", {
            "id": uid("exp", k, sig["regulation"]), "entity_id": eid, "rule_id": rule_id[sig["regulation"]],
            "regulatory_status": status, "regulatory_impact_score": round(ris, 2), "probability": round(ris, 2),
            "confidence": 50, "evidence_ids": exp_ev})
        dp = rhe.predict_demand(sig["fdi"], sig["months"], sig["p_purchase_given_need"])
        values = {f: e.get(f) for f in ALL_FEATURES}
        prof = profile(values, e["n_sources"], e["recency"], e["reliability"], e["consistent"])
        dp_id = _insert(con, "demand_predictions", {
            "id": uid("dp", k), "entity_id": eid, "demand_category": sig["category"], "predicted_need": sig["category"],
            "prediction_horizon_months": sig["months"], "probability": round(dp.p_need * 100, 2),
            "estimated_value_min": sig["value_min"], "estimated_value_max": sig["value_max"], "currency": "CZK",
            "confidence": round(prof["OPC"], 2), "evidence_ids": [company_ev[k], sig_ev],
            "model_version": MODEL_VERSION, "prediction_date": published, "riec_status": "PREDICTED"})
        if dp.horizon is not None:
            demand_by_cell[(sig["category"], e["region"], dp.horizon)] += sig["volume"] * dp.p_need
        cands = sorted((s for s in suppliers if s["category"] == sig["category"] and e["region"] in s["regions"]),
                       key=lambda s: (-s["SCS"], s["supplier"]))
        best_p = max(((p, rhe.weighted(rhe.PFS_W, s)) for p, s in sig["pfs"].items()), key=lambda x: (x[1], x[0]))
        buyers.append({"key": k, "e": e, "eid": eid, "sig": sig, "rs": rs, "status": status, "ris": ris, "dp": dp,
                       "dp_id": dp_id, "prof": prof, "cands": cands, "best_p": best_p, "sig_ev": sig_ev,
                       "exp_ev": exp_ev, "sns": rhe.weighted(rhe.SNS_W, sig["sns"])})

    egi_cell = {}
    for (cat, region, hz), d in demand_by_cell.items():
        caps = [(s["capacity_class"], s["capacity"]) for s in suppliers if s["category"] == cat and region in s["regions"]]
        egi_cell[(cat, region, hz)] = rhe.egi(d, caps)

    # prioritizace (oddíl IX)
    opps = []
    for b in buyers:
        k, sig = b["key"], b["sig"]
        epi = b["prof"]["EPI"]
        scores = {"FDI": b["dp"].fdi, "EPI": epi if epi is not None else 0.0, "RIS": b["ris"],
                  "EGI": egi_cell.get((sig["category"], b["e"]["region"], b["dp"].horizon), 0.0), "SNS": b["sns"],
                  "PFS": b["best_p"][1], "SCS": b["cands"][0]["SCS"] if b["cands"] else 0.0}
        eos = rhe.eos(scores)
        opc = b["prof"]["OPC"]
        eos_r, opc_r = round(eos, 2), round(opc, 2)
        ap = round(rhe.activation_priority(eos_r, opc_r), 2)
        gate = rhe.most_gate(sig["most"])
        eq = rhe.equilibrium_status(gate, sig.get("major_data_conflict", False))
        band = rhe.priority_band(ap, eq == "BLOCKED")
        oid = _insert(con, "opportunities", {
            "id": uid("opp", k), "title": f"{sig['regulation']}: {sig['category']} – {b['e']['name']}",
            "opportunity_type": "REGULATORY_DEMAND", "primary_entity_id": b["eid"], "demand_prediction_id": b["dp_id"],
            "estimated_value_min": sig["value_min"], "estimated_value_max": sig["value_max"], "currency": "CZK",
            "opportunity_priority_score": eos_r, "confidence": opc_r, "equilibrium_status": eq,
            "activation_priority": ap, "priority_band": band})
        for s in b["cands"][:3]:
            _insert(con, "entity_relationships", {
                "id": uid("rel", s["supplier"], k), "source_entity_id": entity_id[s["supplier"]],
                "target_entity_id": b["eid"], "relationship_type": "SUPPLIES_TO", "opportunity_id": oid,
                "confidence": round(b["sns"], 2), "verification_status": "PREDICTED", "evidence_ids": [b["sig_ev"]],
                "valid_from": published})
        _insert(con, "synergy_networks", {
            "id": uid("net", k), "network_name": f"{sig['regulation']} {k}", "primary_sector": b["e"]["nace"],
            "geography": b["e"]["region"], "opportunity_count": 1, "entity_count": 1 + min(3, len(b["cands"])),
            "synergy_score": round(b["sns"], 2), "network_status": "PREDICTED"})
        opps.append({**b, "oid": oid, "scores": scores, "EOS": eos_r, "OPC": opc_r, "AP": ap, "gate": gate, "eq": eq,
                     "band": band})
    _insert(con, "model_versions", {"id": uid("model", MODEL_VERSION), "model_name": "EOS/OPC/AP",
                                    "version": MODEL_VERSION,
                                    "model_parameters": {"EOS": rhe.EOS_W, "bands": [list(x) for x in rhe.BANDS]},
                                    "approved": False})
    con.commit()
    return reports(con, opps, pairs, published)


def _trace(con, evidence_ids) -> list[dict]:
    rows = con.execute("""SELECT e.id AS evidence_id, e.evidence_type, e.claim, e.verification_status,
        s.id AS source_record_id, s.external_id, s.record_type, s.content_hash
        FROM evidence_records e JOIN source_records s ON s.id = e.source_record_id
        WHERE e.id = ANY(%s) ORDER BY s.external_id, e.evidence_type""", (list(evidence_ids),)).fetchall()
    return [{k: str(v) for k, v in r.items()} for r in rows]


def reports(con, opps, pairs, published) -> dict:
    ordered = sorted(opps, key=lambda o: (o["band"] == rhe.BLOCKED_BAND, -o["AP"], o["key"]))
    eor, radar = [], []
    for i, o in enumerate(ordered, 1):
        ident = con.execute("""SELECT identifier_type, identifier_value FROM entity_identifiers
            WHERE entity_id = %s AND verification_status <> 'REJECTED' ORDER BY identifier_type, identifier_value""",
                            (o["eid"],)).fetchall()
        evs = [r["id"] for r in con.execute("SELECT id FROM evidence_records WHERE entity_id = %s "
                                            "AND evidence_type = 'company_record'", (o["eid"],)).fetchall()]
        lo, hi = o["sig"]["value_min"], o["sig"]["value_max"]
        report = {
            "Identifikátor": f"RHE-CZ-{i:06d}", "Podnik": o["e"]["name"],
            "Identifikace": {r["identifier_type"].upper(): r["identifier_value"] for r in ident},
            "Region": o["e"]["region"], "Sektor": o["e"]["nace"], "Regulatorní oblast": o["sig"]["regulation"],
            "Regulatorní stav": o["status"], "Ekonomická potřeba": o["sig"]["category"],
            "Předpokládaný horizont": HORIZON_LABEL.get(o["dp"].horizon, "nad 60 měsíců"),
            "Pravděpodobnost potřeby": f"{o['dp'].p_need * 100:.0f} %",
            "Odhad investice": f"{lo:,}–{hi:,} CZK".replace(",", " "),
            "Doporučená technologie": o["best_p"][0],
            "Potenciální dodavatelé": [s["supplier"] for s in o["cands"][:3]],
            "Doložená kapacita": [s["capacity_class"] for s in o["cands"][:3]],
            "EOS": o["EOS"], "OPC": o["OPC"], "AP": o["AP"], "Priorita": o["band"],
            "MOST EQUILIBRIUM": o["eq"], "Neprošlé kontroly": list(o["gate"].failed)
            + (["major_data_conflict"] if o["sig"].get("major_data_conflict") else []),
            "Doporučený další krok": "Neaktivovat: blokace." if o["band"] == rhe.BLOCKED_BAND
            else "Ověřit potřebu a technické parametry u podniku.",
            "Stav údajů": "PREDICTED",
            "Důkazy": _trace(con, evs + list(o["exp_ev"])),
            "Poslední aktualizace": published, "Model": MODEL_VERSION, "Data": "SYNTHETIC",
        }
        eor.append(report)
        radar.append({"rank": i, "id": report["Identifikátor"], "entity": o["key"], "region": o["e"]["region"],
                      "EOS": o["EOS"], "OPC": o["OPC"], "AP": o["AP"], "band": o["band"], "equilibrium": o["eq"],
                      **{k: round(v, 2) for k, v in o["scores"].items()}})
    audit = [{"a": a, "b": b, "ems": round(m.ems, 2), "decision": m.decision, "conflicts": ",".join(m.conflicts)}
             for a, b, m in pairs]
    return {"opportunity_reports": eor, "company_opportunity_radar": radar, "entity_resolution_audit": audit}


def _md(r: dict) -> str:
    lines = ["# ECONOMIC OPPORTUNITY REPORT", ""]
    for k, v in r.items():
        if k == "Důkazy":
            lines.append(f"**{k}:**")
            lines += [f"- `{d['external_id']}` ({d['record_type']}, {d['evidence_type']}), source_record "
                      f"`{d['source_record_id']}`, sha256 `{d['content_hash'][:16]}…`, stav {d['verification_status']}"
                      for d in v]
        elif isinstance(v, dict):
            lines.append(f"**{k}:** " + ", ".join(f"{a} {b}" for a, b in v.items()))
        else:
            lines.append(f"**{k}:** {', '.join(map(str, v)) if isinstance(v, list) else v}")
    return "\n".join(lines) + "\n"


def write(out_dir: str, rep: dict) -> None:
    os.makedirs(os.path.join(out_dir, "opportunities"), exist_ok=True)
    for r in rep["opportunity_reports"]:
        base = os.path.join(out_dir, "opportunities", r["Identifikátor"])
        with open(base + ".json", "w", encoding="utf-8") as f:
            json.dump(r, f, ensure_ascii=False, indent=1, sort_keys=True)
        with open(base + ".md", "w", encoding="utf-8") as f:
            f.write(_md(r))
    for name in ("company_opportunity_radar", "entity_resolution_audit"):
        rows = rep[name]
        with open(os.path.join(out_dir, f"{name}.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--dsn", default=None, help="výchozí z CLALE_DSN, jinak lokální unixový socket")
    a = ap.parse_args(argv)
    with pg.connect(a.dsn) as con:
        pg.migrate(con)
        rep = run(con, load_world(a.input))
    write(a.out, rep)
    print(f"{len(rep['opportunity_reports'])} příležitostí -> {a.out}")


if __name__ == "__main__":
    main()
