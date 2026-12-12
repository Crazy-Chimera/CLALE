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
    assert r["excluded_members"] == ["Firma A"] and r["total_quantity"] == 80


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
    pg_db.execute("""INSERT INTO network_allocations (network_id, buyer_id, supplier_id, product_category,
        time_period, allocated_quantity, estimated_cost, risk_score) VALUES (%s,%s,%s,'energeticke_uspory',
        '2027H1', 1, 1, 1)""", (nid, b, s))
    with pytest.raises(psycopg.Error, match="legally allowed"):
        pg_db.commit()


def test_db_inv10_refuses_allocation_over_capacity(pg_db):
    nid, out = _stored(pg_db)
    a = out["allocations"][0]
    b, s = _ids(pg_db, nid, a["buyer"], a["supplier"])
    cap = pg_db.execute("""SELECT capacity FROM network_capacities WHERE network_id = %s AND supplier_id = %s
        AND product_category = %s AND time_period = %s""", (nid, s, a["category"], a["period"])).fetchone()["capacity"]
    pg_db.execute("""INSERT INTO network_allocations (network_id, buyer_id, supplier_id, product_category,
        time_period, allocated_quantity, estimated_cost, risk_score) VALUES (%s,%s,%s,%s,%s,%s,1,1)""",
                  (nid, b, s, a["category"], a["period"], cap))
    with pytest.raises(psycopg.Error, match="exceeds capacity"):
        pg_db.commit()


def test_db_inv10_forbidden_edge_cannot_be_added_to_allocated_pair(pg_db):
    nid, out = _stored(pg_db)
    a = out["allocations"][0]
    b, s = _ids(pg_db, nid, a["buyer"], a["supplier"])
    pg_db.execute("""INSERT INTO network_edges (network_id, source_node, target_node, relationship_type,
        confidence_score, legal_status, evidence_status, source, valid_from)
        VALUES (%s,%s,%s,'COOPERATES_WITH',50,'FORBIDDEN','UNVERIFIED','test',NOW())""", (nid, b, s))
    with pytest.raises(psycopg.Error, match="FORBIDDEN"):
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
        assert pg.migrate(con) == ["002_enoe.sql"]
        src = con.execute("SELECT prosrc FROM pg_proc WHERE proname = 'check_confirmed_exposure'").fetchone()["prosrc"]
        assert "regulation scope [" in src
        res = ciod.run(con, ciod.load_world(str(DATA)))
        assert res
        con.close()
    finally:
        with psycopg.connect(PG_ADMIN, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
