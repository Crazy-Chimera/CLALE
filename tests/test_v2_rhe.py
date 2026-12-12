import json
import sqlite3
from pathlib import Path

import pytest

from clale_core import cycle, db, rhe, scoring
from clale_core.resolution import AUTO_MERGE, BLOCKED, NO_MERGE, match, resolve

DATA = Path(__file__).resolve().parents[1] / "data" / "SYNTHETIC"
P = {"source_id": "T", "retrieved_at": "2026-12-12", "raw_record_hash": "h"}


def run(tmp_path, name="a"):
    con = db.connect(str(tmp_path / f"{name}.db"))
    reports = cycle.research_hacker_cycle(con, cycle.load_world(str(DATA)))
    out = tmp_path / name
    cycle.write_reports(str(out), reports)
    return con, reports, out


def test_network_blocked():
    import socket
    with pytest.raises(RuntimeError):
        socket.create_connection(("example.com", 443))


@pytest.mark.parametrize("name", list(rhe.ALL_WEIGHTS))
def test_weights_sum_to_one(name):
    assert abs(sum(rhe.ALL_WEIGHTS[name].values()) - 1) < 1e-12


def test_ems_weights_sum_to_one():
    from clale_core.resolution import EMS_WEIGHTS
    assert abs(sum(EMS_WEIGHTS.values()) - 1) < 1e-12


def test_twins_merge_and_conflict_does_not(tmp_path):
    world = cycle.load_world(str(DATA))
    canon, pairs = resolve(world["entities"])
    assert canon["B031"] == "B001" and canon["B032"] == "B002"
    assert canon["B033"] == "B033" and canon["B003"] == "B003"
    decisions = {(a, b): m.decision for a, b, m in pairs}
    assert decisions[("B003", "B033")] == BLOCKED


def test_conflict_blocks_even_at_ems_100():
    a = {"key": "A", "name": "X s.r.o.", "address": "Ulice 1", "parent": "G", "domain": "x.cz", "nace": "C10",
         "lei": "L1", "ico": "1"}
    b = dict(a, key="B", ico="2")  # stejné LEI, jiné IČO
    m = match(a, b)
    assert m.ems == pytest.approx(100) and m.decision == BLOCKED


def test_conflict_blocks_transitively():
    base = {"name": "X s.r.o.", "address": "Ulice 1", "parent": "G", "domain": "x.cz", "nace": "C10"}
    a = dict(base, key="A", ico="1")
    b = dict(base, key="B", lei="L1")            # bez IČO, spáruje se s A i s C
    c = dict(base, key="C", ico="2", lei="L1")
    canon, _ = resolve([a, b, c])
    assert canon["A"] != canon["C"]


def test_dissimilar_companies_do_not_merge():
    a = {"key": "A", "name": "Alfa", "ico": "1"}
    b = {"key": "B", "name": "Omega", "ico": "2"}
    assert match(a, b).decision == NO_MERGE


def test_rs_without_legal_condition_is_at_most_rs3():
    assert rhe.rs_class(True, True, True, legal_conditions_met=False, scope_evidence=True, need_verified=True) == "RS3"
    assert rhe.rs_class(True, True, True, legal_conditions_met=True, scope_evidence=False, need_verified=True) == "RS3"
    assert rhe.rs_class(True, True, True, True, True, False) == "RS4"
    assert rhe.rs_class(False, True, True, True, True, True) == "RS0"


def test_db_rejects_rs4_without_scope_evidence(tmp_path):
    con, _, _ = run(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "entity_regulatory_exposure", "X", P, entity_key="B004", regulation_key="EED", ris=50.0,
               rs_class="RS4", scope_evidence_key=None, label="VERIFIED")
    with pytest.raises(sqlite3.IntegrityError, match="evidence"):
        db.put(con, "entity_regulatory_exposure", "X", P, entity_key="B004", regulation_key="EED", ris=50.0,
               rs_class="RS4", scope_evidence_key="EV-MISSING", label="VERIFIED")


def test_predictions_never_fact_labels(tmp_path):
    con, _, _ = run(tmp_path)
    for label in ("CONFIRMED", "VERIFIED"):
        with pytest.raises(sqlite3.IntegrityError):
            db.put(con, "demand_predictions", "X", P, entity_key="B004", demand_category="c", predicted_need="c",
                   prediction_horizon="0-6", fdi=50.0, probability=0.5, purchase_probability=0.2,
                   estimated_value_min=1, estimated_value_max=2, confidence_score=1.0, model_version="t",
                   label=label, evidence_key="EV-B004")
    labels = {r["label"] for r in db.current(con, "demand_predictions")}
    assert labels == {"PREDICTED"}


def test_uci_is_never_a_fact(tmp_path):
    con, _, _ = run(tmp_path)
    rows = [r for r in db.current(con, "entity_fundamentals") if r["metric"].startswith("uci_")]
    assert rows and all(r["label"] not in ("CONFIRMED", "VERIFIED") for r in rows)


def test_purchase_probability_not_above_need():
    d = rhe.predict_demand({k: 80.0 for k in rhe.FDI_W}, 3, 0.5)
    assert d.p_purchase == pytest.approx(d.p_need * 0.5) and d.horizon == "0-6"


def test_capacity_c2_only_when_confirmed(tmp_path):
    assert rhe.capacity_class(True, True, False) == "C1"
    assert rhe.capacity_class(True, True, True) == "C2"
    con, _, _ = run(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "supplier_capacities", "X", P, supplier_key="S001", category_key="c", capacity=5,
               capacity_class="C2", confirmed_by_supplier=0)


def test_egi_counts_only_c2():
    assert rhe.egi(10, [("C1", 100), ("C0", 100)]) == pytest.approx(100)
    assert rhe.egi(10, [("C2", 4), ("C1", 100)]) == pytest.approx(60)
    assert rhe.egi(10, [("C2", 40)]) == 0


def test_shga_reports_gap_and_cross_region_arbitrage():
    hole = rhe.supply_hole(80, 8, 25)
    assert hole.gap_units == 72
    assert hole.adjacent_verified_supply == 25
    assert hole.arbitrage_possible
    assert not hole.needs_new_capacity

    new_capacity = rhe.supply_hole(80, 8, 0)
    assert new_capacity.needs_new_capacity
    assert not new_capacity.arbitrage_possible


def test_legal_stop_beats_any_ops():
    checks = {c: True for c in rhe.MOST_CHECKS}
    assert rhe.most_gate(checks).status == "PASS"
    assert rhe.most_gate(dict(checks, legal=False)).status == "STOP"
    assert rhe.most_gate(dict(checks, economic=False)).status == "REVIEW"


def test_stopped_opportunities_are_removed_from_map(tmp_path):
    """Invariant 5: právní STOP příležitost z mapy vyřadí; zůstane jen v auditu."""
    _, reports, _ = run(tmp_path)
    assert all(r["gate"] != "STOP" for r in reports["radars"]["company_opportunity_map"])
    stopped = reports["audit"]["stopped_opportunities"]
    assert stopped and all(r["gate"] == "STOP" for r in stopped)


def test_record_without_provenance_rejected(tmp_path):
    con, _, _ = run(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "product_categories", "X", {"source_id": "T", "retrieved_at": "x"}, name="x")
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "product_categories", "X", {"retrieved_at": "x", "raw_record_hash": "h"}, name="x")


def test_scores_in_range(tmp_path):
    _, reports, _ = run(tmp_path)
    for r in reports["radars"]["company_opportunity_map"]:
        for k in ("OPS", "FDI", "EPI", "RIS", "SNS", "PFS", "OPC", "EGI", "DAI"):
            assert 0 <= r[k] <= 100
    with pytest.raises(ValueError):
        rhe.weighted(rhe.RIS_W, {k: 101.0 for k in rhe.RIS_W})


def test_eight_radars_plus_audit(tmp_path):
    _, reports, out = run(tmp_path)
    assert len(reports["radars"]) == 8
    assert sorted(p.name for p in out.glob("*.csv")) == sorted(f"{k}.csv" for k in reports["radars"])
    assert (out / "audit" / "entity_resolution_audit.csv").stat().st_size > 0


def test_deterministic(tmp_path):
    _, _, a = run(tmp_path, "a")
    _, _, b = run(tmp_path, "b")
    files = sorted(p.relative_to(a) for p in a.rglob("*.csv"))
    assert len(files) >= 8
    for f in files:
        assert (a / f).read_bytes() == (b / f).read_bytes()


def test_history_and_immutability(tmp_path):
    con, _, _ = run(tmp_path)
    db.put(con, "entities", "B004", P, name="renamed", region="Praha", nace="C10", role="buyer", synthetic=1)
    assert [r["version"] for r in db.history(con, "entities", "B004")] == [1, 2]
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("UPDATE entities SET name = 'x'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("DELETE FROM market_gaps")


def test_no_credits(tmp_path):
    con, _, _ = run(tmp_path)
    assert con.execute("SELECT COUNT(*) FROM economic_credits").fetchone()[0] == 0


def test_26_tables():
    assert len(db.TABLES) == 26


def test_synthetic_world_is_labelled():
    world = json.loads((DATA / "world.json").read_text(encoding="utf-8"))
    assert world["source"]["license_status"] == "SYNTHETIC"
    assert all(e["name"].startswith("SYNTHETIC") and e["synthetic"] == 1 for e in world["entities"])
    assert sum(e["role"] == "supplier" for e in world["entities"]) == 12


def test_profile_missing_is_unknown():
    values = {f: 50.0 for f in scoring.ALL_FEATURES}
    for f in scoring.SUBFEATURES["ECI"]:
        values[f] = None
    p = scoring.profile(values, 3, 1.0, 1.0, True)
    assert p["ECI"] is None and p["OPC"] < 100


def test_opc_is_multiplicative_not_average():
    full = {f: 50.0 for f in scoring.ALL_FEATURES}
    base = scoring.opc(full, 3, 1.0, 1.0, True)
    assert scoring.opc(full, 3, 1.0, 1.0, False) == pytest.approx(base / 2)
    assert scoring.opc(full, 0, 1.0, 1.0, True) == 0
