"""T-001 v4: RHE 1.2 ENOE – invarianty 10 a 11, MSO, ADO, MOST, NNV, Φ, schéma 002 a oprava D8."""
import copy
import io
import json
import uuid
from contextlib import redirect_stdout
from pathlib import Path

import psycopg
import pytest

from clale_core import ciod, enoe, enoe_synthetic, pg

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "SYNTHETIC"
MSO = json.loads((DATA / "enoe_msoexample.json").read_text(encoding="utf-8"))
ADO = json.loads((DATA / "enoe_ado_example.json").read_text(encoding="utf-8"))
NET = json.loads((DATA / "enoe_network.json").read_text(encoding="utf-8"))
CAT = enoe_synthetic.CAT


def _alloc(res, j):
    return sum(a["quantity"] for a in res["allocations"] if a["supplier"] == j)


# --- synthetická data -------------------------------------------------------------------------------
def test_synthetic_files_match_generator_and_are_marked():
    assert MSO == json.loads(json.dumps(enoe_synthetic.mso_example()))
    assert ADO == json.loads(json.dumps(enoe_synthetic.ado_example()))
    assert NET == json.loads(json.dumps(enoe_synthetic.network()))
    assert MSO["synthetic"] and ADO["synthetic"] and NET["synthetic"]
    assert len(NET["buyers"]) == 30 and len(NET["suppliers"]) == 12


# --- MSO (oddíl V) ----------------------------------------------------------------------------------
def test_mso_example_respects_capacities_and_c_is_high_risk():
    res = enoe.solve(MSO)
    assert res["status"] == "OPTIMAL"
    cap = {c["supplier"]: c["quantity"] for c in MSO["capacity"]}
    for j in "ABCD":
        assert _alloc(res, j) <= cap[j] + 1e-6
    assert sum(a["quantity"] for a in res["allocations"]) == pytest.approx(100)
    assert res["supplier_risk"]["C"]["level"] == "HIGH"
    assert res["supplier_risk"]["C"]["risk_score"] > max(res["supplier_risk"][j]["risk_score"] for j in "ABD")


def test_mso_example_diversifies_instead_of_cheapest():
    res = enoe.solve(MSO)
    got = {j: _alloc(res, j) for j in "ABCD"}
    assert got == pytest.approx({"A": 50, "B": 30, "C": 0, "D": 20})   # příklad z oddílu V
    assert res["sdi"]["buyers"]["FIRMA"] == pytest.approx(38.0)


def test_mso_without_risk_and_diversification_takes_cheapest_c():
    p = copy.deepcopy(MSO)
    p["risk_weight"] = 0
    p["buyers"][0].pop("min_suppliers")
    p["buyers"][0].pop("max_supplier_share")
    res = enoe.solve(p)
    assert _alloc(res, "C") == pytest.approx(100)
    assert res["sdi"]["network"] == pytest.approx(100.0)


@pytest.mark.parametrize("q,expected", [([100], 100.0), ([50, 30, 20], 38.0), ([25, 25, 25, 25], 25.0), ([], 0.0)])
def test_sdi(q, expected):
    assert enoe.sdi(q) == pytest.approx(expected)


# --- invariant 10 -----------------------------------------------------------------------------------
def test_inv10_network_never_uses_forbidden_link_or_exceeds_capacity():
    res = enoe.solve(NET)
    assert res["status"] == "OPTIMAL" and res["allocations"]
    legal = {(l["buyer"], l["supplier"]): l["legal"] for l in NET["links"]}
    cap = {(c["supplier"], c["category"], c["period"]): c["quantity"] for c in NET["capacity"]}
    used = {}
    for a in res["allocations"]:
        assert legal[(a["buyer"], a["supplier"])] == 1
        k = (a["supplier"], a["category"], a["period"])
        used[k] = used.get(k, 0) + a["quantity"]
    assert all(q <= cap[k] + 1e-6 for k, q in used.items())
    assert not any(a["buyer"] == "B001" and a["supplier"] == "S001" for a in res["allocations"])


def test_inv10_forbidden_is_hard_not_penalty():
    """Zakázaný dodavatel zadarmo a s neomezenou kapacitou se stejně nepoužije."""
    p = copy.deepcopy(MSO)
    p["suppliers"].append({"id": "X", "risk": "VERY_LOW"})
    p["prices"].append({"supplier": "X", "category": CAT, "unit_price": 0})
    p["capacity"].append({"supplier": "X", "category": CAT, "period": "2027", "quantity": 10 ** 6,
                          "capacity_class": "C2", "confirmed_by_supplier": True})
    p["links"].append({"buyer": "FIRMA", "supplier": "X", "legal": 0, "activation_cost": -10 ** 6})
    res = enoe.solve(p)
    assert _alloc(res, "X") == 0
    assert ["FIRMA", "X"] not in res["active_links"]


def test_inv10_only_forbidden_supplier_means_infeasible():
    p = copy.deepcopy(MSO)
    for l in p["links"]:
        l["legal"] = 0
    res = enoe.solve(p)
    assert res["status"] == "INFEASIBLE" and res["allocations"] == []
    assert enoe.evaluate(p, res)["status"] == "INFEASIBLE"


def test_inv10_capacity_shortage_is_infeasible_not_overallocated():
    p = copy.deepcopy(MSO)
    p["demand"][0]["quantity"] = 251        # součet kapacit je 250
    p["buyers"][0].pop("max_supplier_share")
    assert enoe.solve(p)["status"] == "INFEASIBLE"


def test_inv10_shortfall_mode_reports_gap_and_never_proposes():
    p = copy.deepcopy(MSO)
    p["demand"][0]["quantity"] = 260
    p["buyers"][0].pop("max_supplier_share")
    p["shortfall_penalty"] = 10 ** 4
    out = enoe.run(p)
    assert out["shortfall"] == {f"FIRMA|{CAT}|2027": pytest.approx(10.0)}
    assert out["evaluation"]["status"] == "PROPOSED_UNVERIFIED"
    for j in "ABCD":
        assert _alloc(out, j) <= {"A": 60, "B": 50, "C": 100, "D": 40}[j] + 1e-6


@pytest.mark.parametrize("field,bad", [("legal", 1), ("capacity", 999)])
def test_inv10_verify_catches_violation(field, bad):
    res = enoe.solve(MSO)
    p = copy.deepcopy(MSO)
    if field == "legal":
        p["links"][0]["legal"] = 0           # A zakázán, výsledek ho používá
    else:
        p["capacity"][0]["quantity"] = 1
    with pytest.raises(AssertionError):
        enoe.verify(p, res)


# --- omezení A, E, F a predikovaná poptávka ---------------------------------------------------------
def test_predicted_demand_never_in_constraint_a():
    res = enoe.solve(NET)
    pred = sum(d["quantity"] for d in NET["demand"] if d["status"] == "PREDICTED")
    conf = sum(d["quantity"] for d in NET["demand"] if d["status"] == "CONFIRMED")
    assert res["label"] == "CONFIRMED_DEMAND"
    assert res["excluded_demand"] == {"PREDICTED": pred}
    assert res["total_demand"] == pytest.approx(conf)
    assert sum(a["quantity"] for a in res["allocations"]) == pytest.approx(conf, abs=1e-4)


def test_predicted_demand_only_as_scenario_and_never_proposed():
    out = enoe.run(NET, include=("CONFIRMED", "PREDICTED"))
    assert out["label"] == "SCENARIO"
    assert out["evaluation"]["status"] != "PROPOSED"


def test_constraint_e_min_suppliers():
    p = copy.deepcopy(MSO)
    p["buyers"][0]["min_suppliers"] = 4
    p["min_lot"] = 5
    res = enoe.solve(p)
    assert len(res["active_links"]) >= 4


def test_constraint_f_budget():
    p = copy.deepcopy(MSO)
    p["budget"] = 9000                      # 100 jednotek nejde koupit pod 90 za kus
    assert enoe.solve(p)["status"] == "INFEASIBLE"
    p["budget"] = 10500
    res = enoe.solve(p)
    c = res["costs"]
    assert c["C_purchase"] + c["C_transport"] + c["C_activation"] + c["C_regulatory"] <= 10500 + 1e-6


def test_projects_z_requires_all_project_buyers():
    p = copy.deepcopy(NET)
    p["projects"] = [{"id": "PX", "buyers": ["B001", "B002"], "synergy_value": {"S001": 10 ** 6}}]
    res = enoe.solve(p)   # S001 má s B001 zákaz, takže z = 0 i při obrovské synergii
    assert res["projects"] == []


@pytest.mark.parametrize("mutate,msg", [
    (lambda p: p["demand"].append({"buyer": "NOBODY", "category": CAT, "period": "2027", "quantity": 1,
                                   "status": "CONFIRMED"}), "unknown buyer"),
    (lambda p: p["demand"][0].update(status="VERIFIED"), "unknown demand status"),
    (lambda p: p["capacity"][0].update(confirmed_by_supplier=False), "C2"),
    (lambda p: p["links"][0].update(legal=0.5), "legal"),
    (lambda p: p["capacity"][0].update(quantity=-1), "negative"),
])
def test_invalid_input_rejected(mutate, msg):
    p = copy.deepcopy(MSO)
    mutate(p)
    with pytest.raises(ValueError, match=msg):
        enoe.solve(p)


# --- ADO (oddíl IV) ---------------------------------------------------------------------------------
def test_ado_example_a_to_e():
    r = enoe.ado(ADO["members"], ADO["tiers"])
    assert r["total_quantity"] == 100
    assert r["members"] == ["Firma A", "Firma B", "Firma C", "Firma D", "Firma E"]
    assert r["savings"] > 0 and r["aggregated_cost"] < r["individual_cost"]
    assert 0 <= r["DAgI"] <= 100
    assert r["status"] == "POTENTIAL" and r["legal_review_required"]
    assert set(r["legal_checks"]) == {"competition_law", "public_procurement", "conflict_of_interest",
                                      "confidential_information"}
    assert sum(o["quantity"] for o in r["separate_orders"]) == 100
    assert sum(o["savings_share"] for o in r["separate_orders"]) == pytest.approx(r["savings"])


def test_ado_dagi_drops_with_incompatibility():
    base = enoe.ado(ADO["members"], ADO["tiers"])["DAgI"]
    m = copy.deepcopy(ADO["members"])
    m[0]["category"] = "jina"
    m[1]["region"] = "Praha"
    m[2]["periods"] = ["2028"]
    m[3]["legal_ok"] = False
    r = enoe.ado(m, ADO["tiers"])
    assert r["DAgI"] < base
    assert r["excluded_members"] == [{"member": "Firma A", "reason": "category"},
                                     {"member": "Firma D", "reason": "legal"}]
    assert r["total_quantity"] == 70 and "Firma D" not in r["members"]


# --- MOST, NNV, Φ (oddíly VII–IX) -------------------------------------------------------------------
def test_inv11_re_below_min_blocks_regardless_of_nnv():
    p = copy.deepcopy(MSO)
    for l in p["links"]:
        l["legal_score"] = 59
    p["buyers"][0]["value_per_unit"] = 10 ** 6
    out = enoe.run(p)
    assert out["evaluation"]["NNV"] > 10 ** 7
    assert out["evaluation"]["status"] == "BLOCK"
    assert enoe.most_equilibrium({"EE": 100, "RE": 59.99, "FE": 100, "OE": 100, "IE": 100})["blocked"]
    assert not enoe.most_equilibrium({"EE": 0, "RE": 60, "FE": 0, "OE": 0, "IE": 0})["blocked"]


def test_most_sei_range_and_bad_input():
    m = enoe.most_equilibrium({"EE": 80, "RE": 90, "FE": 70, "OE": 100, "IE": 60})
    assert m["SEI"] == pytest.approx(80.0)
    with pytest.raises(ValueError):
        enoe.most_equilibrium({"EE": 101, "RE": 90, "FE": 70, "OE": 100, "IE": 60})


def test_unconfirmed_capacity_never_proposed():
    p = copy.deepcopy(MSO)
    p["capacity"][0].update(capacity_class="C1", confirmed_by_supplier=False)
    ev = enoe.run(p)["evaluation"]
    assert ev["scores"]["OE"] < 100 and ev["status"] == "PROPOSED_UNVERIFIED"
    assert enoe.run(MSO)["evaluation"]["status"] == "PROPOSED"


def test_nnv_formula():
    assert enoe.nnv([100, 50], 30, 120, 10) == pytest.approx(50)


def test_phi_no_double_counting():
    r = enoe.phi([{"key": "s1", "value": 100}, {"key": "s2", "value": 50}],
                 [{"key": "s1", "value": 100}, {"key": "syn", "value": 20}], {"key": "net", "value": 5})
    assert r["phi"] == pytest.approx(175) and r["double_counted_removed"] == ["s1"]
    with pytest.raises(ValueError, match="conflicting"):
        enoe.phi([{"key": "s1", "value": 100}], [{"key": "s1", "value": 90}])


# --- determinismus a CLI ------------------------------------------------------------------------------
def test_inv8_deterministic():
    assert json.dumps(enoe.run(NET), sort_keys=True) == json.dumps(enoe.run(NET), sort_keys=True)


def test_acceptance_cli_mso():
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert enoe.main(["--scenario", str(DATA / "enoe_msoexample.json")]) == 0
    out = json.loads(buf.getvalue())
    assert out["supplier_risk"]["C"]["level"] == "HIGH"
    cap = {c["supplier"]: c["quantity"] for c in MSO["capacity"]}
    assert all(_alloc(out, j) <= cap[j] for j in cap)


def test_cli_ado_and_bad_include():
    buf = io.StringIO()
    with redirect_stdout(buf):
        enoe.main(["--ado", str(DATA / "enoe_ado_example.json")])
    assert json.loads(buf.getvalue())["status"] == "POTENTIAL"
    with pytest.raises(SystemExit):
        enoe.main(["--scenario", str(DATA / "enoe_msoexample.json"), "--include", "VERIFIED"])


# --- databáze (migrace 002) -----------------------------------------------------------------------------
def _stored(con, p=NET):
    out = enoe.run(p)
    return enoe.store(con, p, out), out


def test_db_store_and_rerun_no_duplicates(pg_db):
    nid, out = _stored(pg_db)
    nid2, _ = _stored(pg_db)
    assert nid == nid2
    n = pg_db.execute("SELECT count(*) AS n FROM network_allocations").fetchone()["n"]
    assert n == len(out["allocations"])
    row = pg_db.execute("SELECT status, label FROM economic_networks WHERE id = %s", (nid,)).fetchone()
    assert row == {"status": out["evaluation"]["status"], "label": "CONFIRMED_DEMAND"}
    audit = pg_db.execute("SELECT count(*) AS n FROM network_audit WHERE table_name = 'network_allocations'").fetchone()
    assert audit["n"] == n


def _ids(con, nid, buyer, supplier):
    q = "SELECT id FROM network_nodes WHERE network_id = %s AND external_ref = %s"
    return con.execute(q, (nid, buyer)).fetchone()["id"], con.execute(q, (nid, supplier)).fetchone()["id"]


def test_db_inv10_refuses_allocation_over_forbidden_edge(pg_db):
    nid, _ = _stored(pg_db)
    b, s = _ids(pg_db, nid, "B001", "S001")
    with pytest.raises(psycopg.Error, match="legally allowed"):
        pg_db.execute("""INSERT INTO network_allocations (network_id, buyer_id, supplier_id, product_category,
            time_period, allocated_quantity, estimated_cost, risk_score) VALUES (%s,%s,%s,'energeticke_uspory',
            '2027H1', 0.001, 1, 1)""", (nid, b, s))
        pg_db.commit()


def test_db_inv10_refuses_allocation_over_capacity(pg_db):
    nid, out = _stored(pg_db)
    a = out["allocations"][0]
    b, s = _ids(pg_db, nid, a["buyer"], a["supplier"])
    cap = pg_db.execute("""SELECT capacity FROM network_capacities WHERE network_id = %s AND supplier_id = %s
        AND product_category = %s AND time_period = %s""", (nid, s, a["category"], a["period"])).fetchone()["capacity"]
    with pytest.raises(psycopg.Error, match="exceeds capacity"):
        pg_db.execute("""INSERT INTO network_allocations (network_id, buyer_id, supplier_id, product_category,
            time_period, allocated_quantity, estimated_cost, risk_score) VALUES (%s,%s,%s,%s,%s,%s,1,1)""",
                      (nid, b, s, a["category"], a["period"], cap))
        pg_db.commit()


def test_db_inv10_forbidden_edge_cannot_be_added_to_allocated_pair(pg_db):
    nid, out = _stored(pg_db)
    a = out["allocations"][0]
    b, s = _ids(pg_db, nid, a["buyer"], a["supplier"])
    with pytest.raises(psycopg.Error, match="FORBIDDEN"):
        pg_db.execute("""INSERT INTO network_edges (network_id, source_node, target_node, relationship_type,
            confidence_score, legal_status, evidence_status, source, valid_from)
            VALUES (%s,%s,%s,'COOPERATES_WITH',50,'FORBIDDEN','UNVERIFIED','test',NOW())""", (nid, b, s))
        pg_db.commit()


@pytest.mark.parametrize("sql", ["UPDATE network_edges SET legal_status = 'ALLOWED'",
                                 "DELETE FROM network_edges", "TRUNCATE network_edges CASCADE",
                                 "UPDATE network_capacities SET capacity = capacity + 1000",
                                 "DELETE FROM network_audit"])
def test_db_edges_capacities_audit_append_only(pg_db, sql):
    _stored(pg_db)
    with pytest.raises(psycopg.Error):
        pg_db.execute(sql)
    pg_db.rollback()


def _network(con, **kw):
    row = {"network_name": "t", "status": "PROPOSED", "label": "CONFIRMED_DEMAND", "total_demand": 1,
           "included_demand": ["CONFIRMED"],
           "re_score": 100, "oe_score": 100, "synthetic": True, "input_sha256": "0" * 64, "model_version": "t"}
    row.update(kw)
    cols = ", ".join(row)
    con.execute(f"INSERT INTO economic_networks ({cols}) VALUES ({', '.join(['%s'] * len(row))})",
                tuple(row.values()))


@pytest.mark.parametrize("kw", [{"re_score": 59.99}, {"re_score": 10, "estimated_value": 10 ** 9},
                                {"re_score": 59, "status": "PROPOSED_UNVERIFIED"},
                                {"oe_score": 99.9}, {"label": "SCENARIO"},
                                {"status": "INFEASIBLE"}, {"re_score": None}])
def test_db_inv11_network_status_rules(pg_db, kw):
    with pytest.raises(psycopg.Error):
        _network(pg_db, **kw)
    pg_db.rollback()


def test_db_inv11_valid_rows_accepted(pg_db):
    _network(pg_db, re_score=59, status="BLOCK")
    _network(pg_db, re_score=60)
    _network(pg_db, re_score=None, oe_score=None, status="INFEASIBLE")
    pg_db.commit()


def test_db_c2_capacity_needs_confirmation(pg_db):
    nid, _ = _stored(pg_db, MSO)
    s = pg_db.execute("SELECT id FROM network_nodes WHERE network_id = %s AND external_ref = 'A'", (nid,)).fetchone()["id"]
    with pytest.raises(psycopg.Error):
        pg_db.execute("""INSERT INTO network_capacities (network_id, supplier_id, product_category, time_period,
            capacity, capacity_class, confirmed_by_supplier) VALUES (%s,%s,'jina','2027',1,'C2',FALSE)""", (nid, s))
    pg_db.rollback()


def test_db_edge_nodes_must_belong_to_same_network(pg_db):
    n1, _ = _stored(pg_db, MSO)
    n2, _ = _stored(pg_db)
    a = pg_db.execute("SELECT id FROM network_nodes WHERE network_id = %s LIMIT 1", (n1,)).fetchone()["id"]
    b = pg_db.execute("SELECT id FROM network_nodes WHERE network_id = %s LIMIT 1", (n2,)).fetchone()["id"]
    with pytest.raises(psycopg.Error):
        pg_db.execute("""INSERT INTO network_edges (network_id, source_node, target_node, relationship_type,
            confidence_score, legal_status, evidence_status, source, valid_from)
            VALUES (%s,%s,%s,'SUPPLIES',50,'ALLOWED','UNVERIFIED','t',NOW())""", (n1, a, b))
    pg_db.rollback()


def test_db_node_roles_multiple_and_valid(pg_db):
    nid, _ = _stored(pg_db, MSO)
    pg_db.execute("""INSERT INTO network_nodes (network_id, external_ref, node_type, roles, evidence_status)
        VALUES (%s, 'DUAL', 'S', ARRAY['B','S'], 'UNVERIFIED')""", (nid,))
    for roles, typ in ((["X"], "X"), (["B"], "S"), ([], "B")):
        with pytest.raises(psycopg.Error):
            pg_db.execute("SAVEPOINT s")
            pg_db.execute("""INSERT INTO network_nodes (network_id, external_ref, node_type, roles, evidence_status)
                VALUES (%s, %s, %s, %s, 'UNVERIFIED')""", (nid, "R" + uuid.uuid4().hex[:6], typ, roles))
        pg_db.execute("ROLLBACK TO SAVEPOINT s")
    pg_db.rollback()


# --- D8: migrace 002 opraví DB migrovanou starší verzí 001 ---------------------------------------------------
OLD_FN = """CREATE OR REPLACE FUNCTION check_confirmed_exposure() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE ref TEXT;
BEGIN
    IF NEW.regulatory_status = 'CONFIRMED' THEN
        SELECT r.legal_reference INTO ref FROM regulatory_rules rr JOIN regulations r ON r.id = rr.regulation_id
            WHERE rr.id = NEW.rule_id;
        IF NOT EXISTS (SELECT 1 FROM evidence_records e WHERE e.id = ANY(COALESCE(NEW.evidence_ids, '{}'))
                       AND e.entity_id = NEW.entity_id AND e.evidence_type = 'regulation_scope'
                       AND e.verification_status = 'VERIFIED'
                       AND left(e.claim, length('regulation scope: ' || ref || ' applies to '))
                           = 'regulation scope: ' || ref || ' applies to ') THEN
            RAISE EXCEPTION 'evidence: CONFIRMED exposure without verified scope evidence';
        END IF;
    END IF;
    RETURN NEW;
END $$;"""


def test_d8_migration_002_repairs_old_trigger():
    from tests.conftest import PG_ADMIN
    name = "clale_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(PG_ADMIN, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        con = pg.connect(f"host=/tmp/pg port=5433 user=postgres dbname={name}")
        con.execute((ROOT / "migrations" / "001_init.sql").read_text(encoding="utf-8"))
        con.execute(OLD_FN)                                   # stav DB migrované verzí a8653aa
        con.execute("CREATE TABLE schema_migrations (name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ DEFAULT NOW())")
        con.execute("INSERT INTO schema_migrations (name) VALUES ('001_init.sql')")
        con.commit()
        with pytest.raises(psycopg.Error):
            ciod.run(con, ciod.load_world(str(DATA)))         # starý trigger: nový ciod spadne
        con.rollback()
        assert pg.migrate(con) == ["002_enoe.sql", "003_aenf.sql", "003_clale3.sql",
                                   "004_activation_protocol.sql", "005_most_value.sql", "006_evo.sql", "007_enap.sql"]
        src = con.execute("SELECT prosrc FROM pg_proc WHERE proname = 'check_confirmed_exposure'").fetchone()["prosrc"]
        assert "regulation scope [" in src
        res = ciod.run(con, ciod.load_world(str(DATA)))
        assert res
        con.close()
    finally:
        with psycopg.connect(PG_ADMIN, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


# --- Kontrolor v4, kolo 1 -------------------------------------------------------------------------------------
def _bare_mso():
    p = copy.deepcopy(MSO)
    p["risk_weight"] = 0
    p["buyers"][0].pop("max_supplier_share")
    p["buyers"][0].pop("min_suppliers")
    return p


@pytest.mark.parametrize("where", ["link_first", "link_last", "capacity", "price", "buyer", "supplier"])
def test_k1_1_duplicate_input_rows_rejected(where):
    """Duplicitní vztah nesmí přebít zákaz (dřív platil poslední záznam)."""
    p = _bare_mso()
    if where == "link_first":
        p["links"].insert(0, {"buyer": "FIRMA", "supplier": "C", "legal": 0, "legal_score": 0})
    elif where == "link_last":
        p["links"].append({"buyer": "FIRMA", "supplier": "C", "legal": 0, "legal_score": 0})
    elif where == "capacity":
        p["capacity"].append({**p["capacity"][2], "quantity": 1})
    elif where == "price":
        p["prices"].append({**p["prices"][2], "unit_price": 1})
    elif where == "buyer":
        p["buyers"].append(dict(p["buyers"][0]))
    else:
        p["suppliers"].append(dict(p["suppliers"][0]))
    with pytest.raises(ValueError, match="duplicate"):
        enoe.run(p)
    if where.startswith("link"):
        with pytest.raises(ValueError, match="duplicate"):
            enoe.verify(p, {"allocations": []})


@pytest.mark.parametrize("path,bad", [
    (("capacity", 2, "quantity"), float("nan")), (("capacity", 2, "quantity"), float("inf")),
    (("demand", 0, "quantity"), float("nan")), (("prices", 0, "unit_price"), float("nan")),
    (("links", 0, "transport_cost_per_unit"), float("nan")), (("links", 0, "legal_score"), float("nan")),
    (("links", 0, "confidence"), 101), (("buyers", 0, "value_per_unit"), float("inf")),
    (("capacity", 0, "quantity"), "60"), (("links", 0, "legal"), True), (("links", 0, "legal"), 1.0),
])
def test_k1_2_non_finite_or_mistyped_numbers_rejected(path, bad):
    p = _bare_mso()
    p[path[0]][path[1]][path[2]] = bad
    with pytest.raises(ValueError):
        enoe.run(p)


def test_k1_2_verify_rejects_nan_capacity_and_quantity():
    res = enoe.solve(MSO)
    p = copy.deepcopy(MSO)
    p["capacity"][0]["quantity"] = float("nan")
    with pytest.raises(ValueError):
        enoe.verify(p, res)
    bad = copy.deepcopy(res)
    bad["allocations"][0]["quantity"] = float("nan")
    with pytest.raises(AssertionError):
        enoe.verify(MSO, bad)


@pytest.mark.parametrize("val", ["NaN", "Infinity"])
def test_k1_3_db_refuses_non_finite_capacity_and_quantities(pg_db, val):
    nid, _ = _stored(pg_db, MSO)
    s = pg_db.execute("SELECT id FROM network_nodes WHERE network_id = %s AND external_ref = 'A'", (nid,)).fetchone()["id"]
    for sql, args in (
        ("""INSERT INTO network_capacities (network_id, supplier_id, product_category, time_period, capacity,
            capacity_class, confirmed_by_supplier) VALUES (%s,%s,'jina','2027',%s::numeric,'C1',FALSE)""", (nid, s, val)),
        ("UPDATE network_demands SET demand_quantity = %s::numeric", (val,)),
        ("UPDATE network_allocations SET estimated_cost = %s::numeric", (val,)),
        ("UPDATE economic_networks SET estimated_value = %s::numeric", (val,)),
    ):
        pg_db.execute("SAVEPOINT s")
        with pytest.raises(psycopg.Error):
            pg_db.execute(sql, args)
        pg_db.execute("ROLLBACK TO SAVEPOINT s")
    pg_db.rollback()


@pytest.mark.parametrize("isolation", ["READ COMMITTED", "REPEATABLE READ"])
def test_k1_4_concurrent_allocations_never_exceed_capacity(pg_db, isolation):
    """Dvě souběžné transakce, každá v mezích kapacity, nesmí dohromady kapacitu překročit."""
    nid, out = _stored(pg_db, MSO)
    dsn = pg_db.info.dsn
    a = next(x for x in out["allocations"] if x["supplier"] == "B")          # B: kapacita 50, alokováno 30
    b_id, s_id = _ids(pg_db, nid, "FIRMA", "B")
    ins = """INSERT INTO network_allocations (network_id, buyer_id, supplier_id, product_category, time_period,
        allocated_quantity, estimated_cost, risk_score) VALUES (%s,%s,%s,%s,%s,15,1,1)"""
    args = (nid, b_id, s_id, a["category"], a["period"])
    c1, c2 = pg.connect(dsn), pg.connect(dsn)
    try:
        for c in (c1, c2):
            c.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
        c1.execute(ins, args)
        import threading
        errors = []

        def second():
            try:
                c2.execute(ins, args)     # čeká na zámek řádku čerpání
                c2.commit()
            except psycopg.Error as e:
                errors.append(e)
                c2.rollback()

        t = threading.Thread(target=second)
        t.start()
        c1.commit()
        t.join(30)
        assert errors, "druhá transakce musí selhat"
    finally:
        c1.close()
        c2.close()
    used = pg_db.execute("""SELECT sum(allocated_quantity) AS q FROM network_allocations
        WHERE network_id = %s AND supplier_id = %s""", (nid, s_id)).fetchone()["q"]
    assert used <= 50


def test_k1_4_usage_table_not_writable_directly(pg_db):
    _stored(pg_db, MSO)
    for sql in ("UPDATE network_capacity_usage SET used = 0", "DELETE FROM network_capacity_usage",
                "UPDATE network_capacity_usage SET capacity = capacity + 1000"):
        pg_db.execute("SAVEPOINT s")
        with pytest.raises(psycopg.Error):
            pg_db.execute(sql)
        pg_db.execute("ROLLBACK TO SAVEPOINT s")
    pg_db.rollback()


def test_k1_4_usage_matches_allocations_after_update_and_delete(pg_db):
    nid, _ = _stored(pg_db, MSO)
    pg_db.execute("UPDATE network_allocations SET allocated_quantity = allocated_quantity - 1 WHERE network_id = %s",
                  (nid,))
    pg_db.execute("DELETE FROM network_allocations WHERE allocated_quantity < 20 AND network_id = %s", (nid,))
    pg_db.commit()
    rows = pg_db.execute("""SELECT u.used, COALESCE((SELECT sum(a.allocated_quantity) FROM network_allocations a
        WHERE a.network_id = c.network_id AND a.supplier_id = c.supplier_id AND a.product_category = c.product_category
        AND a.time_period = c.time_period), 0) AS real FROM network_capacity_usage u
        JOIN network_capacities c ON c.id = u.capacity_id WHERE c.network_id = %s""", (nid,)).fetchall()
    assert rows and all(r["used"] == r["real"] for r in rows)


@pytest.mark.parametrize("kw", [{"oe_score": None}, {"re_min": 1, "re_score": 10}, {"re_min": 59.99},
                                {"included_demand": ["CONFIRMED", "PREDICTED"]},
                                {"label": "SCENARIO", "status": "PROPOSED_UNVERIFIED"},
                                {"included_demand": ["VERIFIED"]}])
def test_k1_5_7_db_network_null_and_re_min_loopholes(pg_db, kw):
    with pytest.raises(psycopg.Error):
        _network(pg_db, **kw)
    pg_db.rollback()


def test_k1_7_re_min_cannot_be_lowered_in_code_or_cli():
    with pytest.raises(ValueError):
        enoe.most_equilibrium({"EE": 1, "RE": 10, "FE": 1, "OE": 1, "IE": 1}, re_min=0)
    with pytest.raises(SystemExit):
        enoe.main(["--scenario", str(DATA / "enoe_msoexample.json"), "--re-min", "0"])
    assert enoe.most_equilibrium({"EE": 1, "RE": 70, "FE": 1, "OE": 1, "IE": 1}, re_min=80)["blocked"]


def test_k1_6_d8_old_db_gets_null_checks_and_bypass_refused():
    """Starší DB po migraci 002: CHECK proti NULL v evidence_ids a odmítnutí textového obejití."""
    from tests.conftest import PG_ADMIN
    name = "clale_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(PG_ADMIN, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        con = pg.connect(f"host=/tmp/pg port=5433 user=postgres dbname={name}")
        sql = (ROOT / "migrations" / "001_init.sql").read_text(encoding="utf-8")
        for t in ("entity_regulatory_exposure", "supplier_offers"):   # stav a8653aa: bez CHECK
            sql = sql.replace(f"    evidence_ids UUID[] CHECK (array_position(evidence_ids, NULL) IS NULL),\n    "
                              f"human_review_required", "    evidence_ids UUID[],\n    human_review_required") \
                if t == "entity_regulatory_exposure" else \
                sql.replace("    evidence_ids UUID[] CHECK (array_position(evidence_ids, NULL) IS NULL)\n);",
                            "    evidence_ids UUID[]\n);")
        con.execute(sql)
        con.execute(OLD_FN)
        con.execute("CREATE TABLE schema_migrations (name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ DEFAULT NOW())")
        con.execute("INSERT INTO schema_migrations (name) VALUES ('001_init.sql')")
        con.commit()
        assert not con.execute("SELECT 1 FROM pg_constraint WHERE conname = "
                               "'entity_regulatory_exposure_evidence_ids_check'").fetchone()
        assert pg.migrate(con) == ["002_enoe.sql", "003_aenf.sql", "003_clale3.sql",
                                   "004_activation_protocol.sql", "005_most_value.sql", "006_evo.sql", "007_enap.sql"]
        for t in ("entity_regulatory_exposure", "supplier_offers"):
            assert con.execute("SELECT 1 FROM pg_constraint WHERE conname = %s", (t + "_evidence_ids_check",)).fetchone()
        ciod.run(con, ciod.load_world(str(DATA)))
        # textové obejití z kola 2 (v3): důkaz s legal_reference jako předponou
        c = con.execute("""SELECT x.entity_id, x.rule_id, e.source_record_id, r.legal_reference
            FROM entity_regulatory_exposure x JOIN regulatory_rules rr ON rr.id = x.rule_id
            JOIN regulations r ON r.id = rr.regulation_id
            JOIN evidence_records e ON e.entity_id = x.entity_id LIMIT 1""").fetchone()
        ev = con.execute("""INSERT INTO evidence_records (entity_id, source_record_id, evidence_type, claim,
            verification_status) VALUES (%s, %s, 'regulation_scope', %s, 'VERIFIED') RETURNING id""",
                         (c["entity_id"], c["source_record_id"],
                          f"regulation scope: {c['legal_reference']} applies to X")).fetchone()["id"]
        with pytest.raises(psycopg.Error, match="evidence"):
            con.execute("""INSERT INTO entity_regulatory_exposure (entity_id, rule_id, regulatory_status, evidence_ids)
                VALUES (%s, %s, 'CONFIRMED', %s)""", (c["entity_id"], c["rule_id"], [ev]))
        con.rollback()
        with pytest.raises(psycopg.Error):
            con.execute("""INSERT INTO entity_regulatory_exposure (entity_id, rule_id, regulatory_status, evidence_ids)
                VALUES (%s, %s, 'POSSIBLE', %s)""", (c["entity_id"], c["rule_id"], [ev, None]))
        con.rollback()
        con.close()
    finally:
        with psycopg.connect(PG_ADMIN, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_k1_8_different_include_gets_different_network(pg_db):
    p = copy.deepcopy(MSO)
    p["demand"].append({"buyer": "FIRMA", "category": CAT, "period": "2027", "quantity": 10, "status": "SCENARIO"})
    p["demand"].append({"buyer": "FIRMA", "category": CAT, "period": "2027", "quantity": 20, "status": "PREDICTED"})
    ids = set()
    for inc in (("CONFIRMED",), ("CONFIRMED", "SCENARIO"), ("CONFIRMED", "PREDICTED"), ("PREDICTED", "CONFIRMED")):
        out = enoe.run(p, include=inc)
        ids.add(enoe.store(pg_db, p, out))
    assert len(ids) == 3          # pořadí v include nehraje roli
    rows = pg_db.execute("SELECT included_demand, total_demand FROM economic_networks ORDER BY total_demand").fetchall()
    assert [r["included_demand"] for r in rows] == [["CONFIRMED"], ["CONFIRMED", "SCENARIO"], ["CONFIRMED", "PREDICTED"]]


def test_k1_9_db_refuses_expired_rejected_edge_and_none_capacity(pg_db):
    nid, _ = _stored(pg_db, MSO)
    pg_db.execute("""INSERT INTO network_nodes (network_id, external_ref, node_type, roles, evidence_status)
        VALUES (%s, 'OLD', 'S', ARRAY['S'], 'UNVERIFIED'), (%s, 'REJ', 'S', ARRAY['S'], 'UNVERIFIED'),
               (%s, 'NON', 'S', ARRAY['S'], 'UNVERIFIED')""", (nid, nid, nid))
    b = pg_db.execute("SELECT id FROM network_nodes WHERE network_id = %s AND external_ref = 'FIRMA'", (nid,)).fetchone()["id"]
    sid = {r["external_ref"]: r["id"] for r in pg_db.execute(
        "SELECT external_ref, id FROM network_nodes WHERE network_id = %s AND external_ref IN ('OLD','REJ','NON')", (nid,))}
    edge = """INSERT INTO network_edges (network_id, source_node, target_node, relationship_type, confidence_score,
        legal_status, evidence_status, source, valid_from, valid_to) VALUES (%s,%s,%s,'SUPPLIES',50,'ALLOWED',%s,'t',
        '2000-01-01', %s)"""
    pg_db.execute(edge, (nid, sid["OLD"], b, "VERIFIED", "2000-12-31"))
    pg_db.execute(edge, (nid, sid["REJ"], b, "REJECTED", None))
    pg_db.execute(edge, (nid, sid["NON"], b, "VERIFIED", None))
    for k, cls in (("OLD", "C1"), ("REJ", "C1"), ("NON", "NONE")):
        pg_db.execute("""INSERT INTO network_capacities (network_id, supplier_id, product_category, time_period,
            capacity, capacity_class) VALUES (%s,%s,%s,'2027',100,%s)""", (nid, sid[k], CAT, cls))
    pg_db.commit()
    for k in ("OLD", "REJ", "NON"):
        with pytest.raises(psycopg.Error):
            pg_db.execute("""INSERT INTO network_allocations (network_id, buyer_id, supplier_id, product_category,
                time_period, allocated_quantity, estimated_cost, risk_score) VALUES (%s,%s,%s,%s,'2027',1,1,1)""",
                          (nid, b, sid[k], CAT))
            pg_db.commit()
        pg_db.rollback()


def test_k1_9_solver_ignores_rejected_link_and_none_capacity():
    p = _bare_mso()
    p["links"][2]["evidence_status"] = "REJECTED"                          # C
    p["capacity"][0].update(capacity_class="NONE", confirmed_by_supplier=False)   # A
    p["demand"][0]["quantity"] = 90                                          # B 50 + D 40
    res = enoe.solve(p)
    assert res["status"] == "OPTIMAL"
    assert _alloc(res, "C") == 0 and _alloc(res, "A") == 0
    assert sum(a["quantity"] for a in res["allocations"]) == pytest.approx(90)
    p["demand"][0]["quantity"] = 91
    assert enoe.solve(p)["status"] == "INFEASIBLE"


@pytest.mark.parametrize("val", ["no", 1, "false", None])
def test_k1_10_confirmed_by_supplier_must_be_boolean(val):
    p = copy.deepcopy(MSO)
    p["capacity"][0]["confirmed_by_supplier"] = val
    with pytest.raises(ValueError):
        enoe.run(p)


def test_k1_11_ado_excludes_legally_blocked_members():
    m = copy.deepcopy(ADO["members"])
    for x in m:
        x["legal_ok"] = False
    r = enoe.ado(m, ADO["tiers"])
    assert r["status"] == "NOT_AGGREGABLE" and r["savings"] == 0 and r["separate_orders"] == []
    assert {e["reason"] for e in r["excluded_members"]} == {"legal"}
    m[0]["legal_ok"] = "yes"
    with pytest.raises(ValueError):
        enoe.ado(m, ADO["tiers"])


def test_k1_12_risk_alone_moves_volume_away_from_cheap_risky_supplier():
    """Jen riziko (bez diverzifikace): C je nejlevnější, ale s rizikovou přirážkou prohraje."""
    p = copy.deepcopy(MSO)
    p["buyers"][0].pop("max_supplier_share")
    p["buyers"][0].pop("min_suppliers")
    with_risk = enoe.solve(p)
    p["risk_weight"] = 0
    without = enoe.solve(p)
    assert _alloc(without, "C") == pytest.approx(100)
    assert _alloc(with_risk, "C") == 0
    assert with_risk["costs"]["C_risk"] > 0 and without["costs"]["C_risk"] == 0


def test_k1_12_risk_score_drives_level_not_label():
    p = copy.deepcopy(MSO)
    p["buyers"][0].pop("max_supplier_share")
    p["buyers"][0].pop("min_suppliers")
    for s in p["suppliers"]:
        s.pop("risk")
        s["risk_score"] = 0.0
    p["suppliers"][2]["risk_score"] = 90.0   # C
    assert _alloc(enoe.solve(p), "C") == 0
    p["suppliers"][2]["risk_score"] = 0.0
    assert _alloc(enoe.solve(p), "C") == pytest.approx(100)


# --- Kontrolor v4, kolo 2 -------------------------------------------------------------------------------------
def _race(dsn, isolation, first_sql, first_args, second_sql, second_args):
    """Obě transakce provedou zápis dřív, než kterákoli potvrdí, a potvrzují zároveň. Vrací chyby.

    Když druhý zápis čeká na zámek první transakce, první po 1 s potvrdí sama.
    """
    import threading
    c1, c2 = pg.connect(dsn), pg.connect(dsn)
    errors = []
    written, go = threading.Event(), threading.Event()
    try:
        for c in (c1, c2):
            c.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
            c.execute("SELECT 1")             # snímek obou transakcí vznikne před prvním zápisem
        c1.execute(first_sql, first_args)

        def second():
            try:
                c2.execute(second_sql, second_args)
                written.set()
                go.wait(5)
                c2.commit()
            except psycopg.Error as e:
                errors.append(e)
                c2.rollback()

        t = threading.Thread(target=second)
        t.start()
        written.wait(1)
        go.set()
        try:
            c1.commit()
        except psycopg.Error as e:
            errors.append(e)
        t.join(30)
    finally:
        c1.close()
        c2.close()
    return errors


ALLOC = """INSERT INTO network_allocations (network_id, buyer_id, supplier_id, product_category, time_period,
    allocated_quantity, estimated_cost, risk_score) VALUES (%s,%s,%s,%s,'2027',1,1,1)"""
FORBID = """INSERT INTO network_edges (network_id, source_node, target_node, relationship_type, confidence_score,
    legal_status, evidence_status, source, valid_from) VALUES (%s,%s,%s,'COOPERATES_WITH',50,'FORBIDDEN',
    'UNVERIFIED','t',NOW())"""


@pytest.mark.parametrize("isolation", ["READ COMMITTED", "REPEATABLE READ", "SERIALIZABLE"])
@pytest.mark.parametrize("order", ["alloc_first", "forbid_first"])
def test_k2_1_concurrent_forbidden_edge_and_allocation(pg_db, isolation, order):
    nid, _ = _stored(pg_db, MSO)
    b, s = _ids(pg_db, nid, "FIRMA", "C")          # C: kapacita 100, alokace 0, vztah ALLOWED
    a_args, f_args = (nid, b, s, CAT), (nid, s, b)
    if order == "alloc_first":
        errors = _race(pg_db.info.dsn, isolation, ALLOC, a_args, FORBID, f_args)
    else:
        errors = _race(pg_db.info.dsn, isolation, FORBID, f_args, ALLOC, a_args)
    assert len(errors) == 1
    pg_db.rollback()
    bad = pg_db.execute("""SELECT count(*) AS n FROM network_allocations a WHERE a.network_id = %s
        AND NOT allocation_edge_ok(a.network_id, a.supplier_id, a.buyer_id)""", (nid,)).fetchone()["n"]
    assert bad == 0


@pytest.mark.parametrize("caps,demand", [([0.0000015], [0.0000015]), ([0.6666665], [0.6666665]),
                                        ([1.0000015], [0.5000008, 0.5000007])])
def test_k2_2_rounding_never_exceeds_capacity(caps, demand):
    p = {"name": "round", "synthetic": True, "min_lot": 0,
         "buyers": [{"id": f"B{i}"} for i in range(len(demand))], "suppliers": [{"id": "S", "risk": "LOW"}],
         "prices": [{"supplier": "S", "category": "k", "unit_price": 1}],
         "capacity": [{"supplier": "S", "category": "k", "period": "t", "quantity": caps[0], "capacity_class": "C2",
                       "confirmed_by_supplier": True}],
         "demand": [{"buyer": f"B{i}", "category": "k", "period": "t", "quantity": q, "status": "CONFIRMED"}
                    for i, q in enumerate(demand)],
         "links": [{"buyer": f"B{i}", "supplier": "S", "legal": 1} for i in range(len(demand))]}
    from decimal import Decimal
    res = enoe.solve(p)
    if res["status"] != "INFEASIBLE":
        assert sum(Decimal(repr(a["quantity"])) for a in res["allocations"]) <= Decimal(repr(caps[0]))


def test_k2_2_verify_has_no_tolerance():
    res = enoe.solve(MSO)
    bad = copy.deepcopy(res)
    a = next(x for x in bad["allocations"] if x["supplier"] == "A")
    a["quantity"] = 60.000001                      # kapacita A je 60
    with pytest.raises(AssertionError, match="capacity"):
        enoe.verify(MSO, bad)


def test_k2_3_ids_with_separator_do_not_collide(pg_db):
    p = {"name": "pipe", "synthetic": True, "min_lot": 0,
         "buyers": [{"id": "b|c"}, {"id": "c"}], "suppliers": [{"id": "a", "risk": "LOW"}, {"id": "a|b", "risk": "LOW"}],
         "prices": [{"supplier": "a", "category": "k", "unit_price": 1}, {"supplier": "a|b", "category": "k", "unit_price": 1}],
         "capacity": [{"supplier": x, "category": "k", "period": "t", "quantity": 10, "capacity_class": "C2",
                       "confirmed_by_supplier": True} for x in ("a", "a|b")],
         "demand": [{"buyer": "b|c", "category": "k", "period": "t", "quantity": 1, "status": "CONFIRMED"}],
         "links": [{"buyer": "b|c", "supplier": "a", "legal": 1}, {"buyer": "c", "supplier": "a|b", "legal": 0}]}
    out = enoe.run(p)
    nid = enoe.store(pg_db, p, out)
    rows = pg_db.execute("SELECT legal_status FROM network_edges WHERE network_id = %s ORDER BY 1", (nid,)).fetchall()
    assert [r["legal_status"] for r in rows] == ["ALLOWED", "FORBIDDEN"]


def test_k2_4_one_node_per_entity_and_nodes_immutable(pg_db):
    nid, _ = _stored(pg_db, MSO)
    ent = pg_db.execute("""INSERT INTO entities (legal_name) VALUES ('Synth s.r.o.') RETURNING id""").fetchone()["id"]
    pg_db.execute("""INSERT INTO network_nodes (network_id, entity_id, external_ref, node_type, roles, evidence_status)
        VALUES (%s, %s, 'E1', 'B', ARRAY['B'], 'UNVERIFIED')""", (nid, ent))
    for sql, args in (("""INSERT INTO network_nodes (network_id, entity_id, external_ref, node_type, roles,
                          evidence_status) VALUES (%s, %s, 'E2', 'B', ARRAY['B'], 'UNVERIFIED')""", (nid, ent)),
                      ("UPDATE network_nodes SET entity_id = %s WHERE external_ref = 'FIRMA'", (ent,)),
                      ("DELETE FROM network_nodes WHERE external_ref = 'E1'", ())):
        pg_db.execute("SAVEPOINT s")
        with pytest.raises(psycopg.Error):
            pg_db.execute(sql, args)
        pg_db.execute("ROLLBACK TO SAVEPOINT s")
    pg_db.rollback()


@pytest.mark.parametrize("table", ["network_allocations", "network_demands", "network_scenarios", "network_nodes",
                                   "economic_networks", "network_pair_guard"])
def test_k2_5_truncate_refused_on_all_network_tables(pg_db, table):
    _stored(pg_db, MSO)
    with pytest.raises(psycopg.Error):
        pg_db.execute(f"TRUNCATE {table} CASCADE")
    pg_db.rollback()


@pytest.mark.parametrize("sql", ["UPDATE economic_networks SET status = 'INFEASIBLE', re_score = NULL, oe_score = NULL",
                                 "UPDATE economic_networks SET re_min = 100",
                                 "DELETE FROM economic_networks"])
def test_k2_7_network_evaluation_immutable(pg_db, sql):
    _network(pg_db, re_score=59, status="BLOCK")
    pg_db.commit()
    with pytest.raises(psycopg.Error):
        pg_db.execute(sql)
    pg_db.rollback()


def test_k2_7_no_allocation_on_infeasible_network(pg_db):
    p = copy.deepcopy(MSO)
    for l in p["links"]:
        l["legal"] = 0
    out = enoe.run(p)
    assert out["evaluation"]["status"] == "INFEASIBLE"
    nid = enoe.store(pg_db, p, out)
    b, s = _ids(pg_db, nid, "FIRMA", "A")
    with pytest.raises(psycopg.Error, match="INFEASIBLE"):
        pg_db.execute(ALLOC, (nid, b, s, CAT))
    pg_db.rollback()


# --- Kontrolor v4, kolo 3 -------------------------------------------------------------------------------------
@pytest.mark.parametrize("score", [59.9999996, 59.99999999999, 59.0000001])
def test_k3_1_re_just_below_min_never_rounds_up_to_pass(pg_db, score):
    p = copy.deepcopy(MSO)
    for l in p["links"]:
        l["legal_score"] = score
    out = enoe.run(p)
    assert out["evaluation"]["status"] == "BLOCK"
    assert out["evaluation"]["scores"]["RE"] < 60
    nid = enoe.store(pg_db, p, out)
    row = pg_db.execute("SELECT status, re_score FROM economic_networks WHERE id = %s", (nid,)).fetchone()
    assert row["status"] == "BLOCK" and row["re_score"] < 60


def test_k3_2_tiny_unconfirmed_share_never_gives_oe_100():
    p = copy.deepcopy(MSO)
    p["buyers"][0].pop("max_supplier_share")
    p["buyers"][0]["min_suppliers"] = 2
    p["min_lot"] = 1
    p["demand"][0]["quantity"] = 10 ** 10
    p["capacity"][2].update(quantity=10 ** 10 - 1)                         # C: C2
    p["capacity"][3].update(quantity=1, capacity_class="C1", confirmed_by_supplier=False)   # D
    for c in (p["capacity"][0], p["capacity"][1]):
        c["quantity"] = 0
    p["risk_weight"] = 0
    out = enoe.run(p)
    assert _alloc(out, "D") == pytest.approx(1)
    assert out["evaluation"]["scores"]["OE"] < 100
    assert out["evaluation"]["status"] == "PROPOSED_UNVERIFIED"


def test_k3_3_store_keeps_exact_quantities(pg_db):
    q = 1234567890.123456
    p = {"name": "big", "synthetic": True, "min_lot": 0,
         "buyers": [{"id": "B1"}, {"id": "B2"}], "suppliers": [{"id": "S", "risk": "LOW"}],
         "prices": [{"supplier": "S", "category": "k", "unit_price": 1}],
         "capacity": [{"supplier": "S", "category": "k", "period": "t", "quantity": 2469135780.246912,
                       "capacity_class": "C2", "confirmed_by_supplier": True}],
         "demand": [{"buyer": b, "category": "k", "period": "t", "quantity": q, "status": "CONFIRMED"}
                    for b in ("B1", "B2")],
         "links": [{"buyer": b, "supplier": "S", "legal": 1} for b in ("B1", "B2")]}
    out = enoe.run(p)
    nid = enoe.store(pg_db, p, out)
    from decimal import Decimal
    rows = pg_db.execute("SELECT allocated_quantity FROM network_allocations WHERE network_id = %s", (nid,)).fetchall()
    assert sorted(r["allocated_quantity"] for r in rows) == sorted(Decimal(repr(a["quantity"])) for a in out["allocations"])


def test_k3_4_rounding_gap_reported_as_shortfall():
    p = {"name": "gap", "synthetic": True, "min_lot": 0, "buyers": [{"id": "B"}],
         "suppliers": [{"id": "S", "risk": "LOW"}], "prices": [{"supplier": "S", "category": "k", "unit_price": 1}],
         "capacity": [{"supplier": "S", "category": "k", "period": "t", "quantity": 0.6666665, "capacity_class": "C2",
                       "confirmed_by_supplier": True}],
         "demand": [{"buyer": "B", "category": "k", "period": "t", "quantity": 0.6666665, "status": "CONFIRMED"}],
         "links": [{"buyer": "B", "supplier": "S", "legal": 1}]}
    out = enoe.run(p)
    assert out["shortfall"] == {"B|k|t": pytest.approx(5e-7)}
    assert out["evaluation"]["status"] == "PROPOSED_UNVERIFIED"


def test_k3_5_pair_guard_error_names_its_table(pg_db):
    _stored(pg_db, MSO)
    with pytest.raises(psycopg.Error, match="network_pair_guard"):
        pg_db.execute("DELETE FROM network_pair_guard")
    pg_db.rollback()


# --- Kontrolor v4, kolo 4 (drobné) ------------------------------------------------------------------------------
TDATA = ROOT / "tests" / "data"


def test_k4_1_huge_capacity_gives_result_not_crash():
    p = json.loads((TDATA / "k4_overcap_SYNTHETIC.json").read_text(encoding="utf-8"))
    out = enoe.run(p)                         # dřív AssertionError z verify
    enoe.verify(p, out)
    from decimal import Decimal
    used = {}
    for a in out["allocations"]:
        k = a["supplier"]
        used[k] = used.get(k, Decimal(0)) + Decimal(repr(a["quantity"]))
    cap = {c["supplier"]: Decimal(repr(c["quantity"])) for c in p["capacity"]}
    assert all(q <= cap[k] for k, q in used.items())


@pytest.mark.parametrize("x", [60.0, 64.1, 64.6, 66.6, 67.1, 99.9, 100.0])
def test_k4_2_re_equal_to_re_min_is_not_blocked(x):
    p = copy.deepcopy(MSO)
    for l in p["links"]:
        l["legal_score"] = x
    ev = enoe.run(p, re_min=x)["evaluation"]
    assert ev["scores"]["RE"] == x and ev["status"] != "BLOCK"


@pytest.mark.parametrize("x,expected", [(59.9999996, 59.999999), (64.1, 64.1), (0.6666665, 0.666666), (1e-7, 0.0),
                                        (22983826655378.473, 22983826655378.473)])
def test_k4_floor6(x, expected):
    assert enoe._floor6(x) == expected


# --- Kontrolor v5, kolo 1: drobné opravy v4 -------------------------------------------------------------------
@pytest.mark.parametrize("x", [1e22, 1e100, 1.7976931348623157e308])
def test_k5_10_floor6_huge_values(x):
    assert enoe._floor6(x) <= x


def test_k5_11_re_min_with_more_than_6_decimals_rejected():
    with pytest.raises(ValueError, match="6 decimal"):
        enoe.most_equilibrium({"EE": 1, "RE": 70, "FE": 1, "OE": 1, "IE": 1}, re_min=60.0000000001)
