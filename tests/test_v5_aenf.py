"""T-001 v5: RHE 1.3 AENF – invarianty 12–15, ECoI, mezery, Pareto, EPE, NVD/Shapley, NFP, MOST 2.0, NFS, DB 003."""
import copy
import inspect
import io
import json
import math
from contextlib import redirect_stdout
from pathlib import Path

import psycopg
import pytest

from clale_core import aenf, aenf_synthetic

ROOT = Path(__file__).resolve().parents[1]
PILOT = json.loads((ROOT / "data" / "SYNTHETIC" / "pilot_50.json").read_text(encoding="utf-8"))
OUT = aenf.run(PILOT)


def _s(out, key):
    return next(s for s in out["structures"] if s["structure_key"] == key)


# --- data -----------------------------------------------------------------------------------------------
def test_pilot_matches_generator_and_composition():
    assert PILOT == json.loads(json.dumps(aenf_synthetic.pilot()))
    assert PILOT["synthetic"] and len(PILOT["participants"]) == 50
    kinds = {}
    for p in PILOT["participants"]:
        kinds[p["kind"]] = kinds.get(p["kind"], 0) + 1
    assert kinds == {"manufacturer": 30, "tech_supplier": 8, "energy_specialist": 4, "integrator": 3,
                     "finance": 3, "verifier": 2}
    assert len({p["region"] for p in PILOT["participants"]}) == 3


# --- přijetí -----------------------------------------------------------------------------------------------
def test_acceptance_cli_pareto_nfs_shapley():
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert aenf.main(["--pilot", str(ROOT / "data" / "SYNTHETIC" / "pilot_50.json")]) == 0
    out = json.loads(buf.getvalue())
    assert out["pareto"] == ["A", "B", "C"]          # sítě A–C z oddílu XIV
    for key in out["pareto"]:
        s = _s(out, key)
        assert 0 <= s["most"]["NFS"] <= 100 and s["most"]["NFS_band"]
        assert out["nvd"][key]["contributions"]


def test_inv8_deterministic():
    assert json.dumps(aenf.run(PILOT), sort_keys=True) == json.dumps(OUT, sort_keys=True)


# --- invariant 12 ------------------------------------------------------------------------------------------
def test_inv12_illegal_structure_never_in_pareto():
    e = _s(OUT, "E")
    assert e["legal"] == "FAIL" and e["status"] == "REJECTED" and not e["in_pareto"]
    assert e["objectives"]["omega"] > _s(OUT, "A")["objectives"]["omega"]   # vyšší hodnota zákaz nepřebije


def test_inv12_making_everything_illegal_empties_pareto():
    p = copy.deepcopy(PILOT)
    p["participants"][30]["legal_ok"] = False              # první dodavatel technologie je ve všech variantách
    out = aenf.run(p)
    assert out["pareto"] == [] and out["permits"] == [] and out["nvd"] == {}
    assert all(s["status"] == "REJECTED" for s in out["structures"])


def test_inv12_pareto_function_filters_even_dominant_illegal():
    good = {"structure_key": "G", "legal": "PASS", "hard_constraints_pass": True, "has_predicted": False,
            "objectives": {"omega": 1, "cost": 10, "resilience": 1, "concentration": 99, "months": 10, "regional": 1}}
    bad = copy.deepcopy(good)
    bad.update(structure_key="X", legal="FAIL")
    bad["objectives"] = {"omega": 100, "cost": 0, "resilience": 100, "concentration": 0, "months": 0, "regional": 100}
    assert aenf.pareto([good, bad]) == ["G"]
    bad.update(legal="PASS", hard_constraints_pass=False)
    assert aenf.pareto([good, bad]) == ["G"]


def test_pareto_has_no_single_winner_and_no_dominated():
    front = [_s(OUT, k) for k in OUT["pareto"]]
    assert len(front) >= 2
    for a in front:
        for b in front:
            assert not aenf.dominates(a["objectives"], b["objectives"])
    others = [s for s in OUT["structures"] if not s["in_pareto"] and s["status"] in ("PROPOSED", "READY")]
    for o in others:                     # struktura mimo Pareto, která prošla omezeními, musí být dominovaná
        assert any(aenf.dominates(f["objectives"], o["objectives"]) for f in front)


# --- invariant 13 -------------------------------------------------------------------------------------------
def test_inv13_shapley_efficiency_exact_example_a_to_f():
    """Příklad A–F z oddílu VI: hodnota vznikne jen s výrobou (A), odběrem (B) a technologií (C)."""
    players = list("ABCDEF")

    def v(c):
        if not {"A", "B", "C"} <= set(c):
            return 0.0
        return 100.0 + 20 * ("D" in c) + 30 * ("E" in c) + 10 * ("F" in c) + 15 * ({"D", "E"} <= set(c))

    r = aenf.shapley(players, v)
    assert r["method"] == "EXACT"
    assert sum(r["values"].values()) == pytest.approx(v(players))
    assert r["values"]["A"] == pytest.approx(r["values"]["B"]) == pytest.approx(r["values"]["C"])
    assert r["values"]["F"] == pytest.approx(2.5)       # 10 jen po A, B a C: 10 · P(F je poslední z A,B,C,F)
    m = aenf.marginal(players, v)
    assert m["A"] == pytest.approx(175.0) and m["F"] == pytest.approx(10.0)


def test_inv13_monte_carlo_efficiency_and_seed():
    for key in OUT["pareto"]:
        c = OUT["nvd"][key]["categories"]["CONTRIBUTION_VALUE"]
        assert c["sum"] == pytest.approx(c["grand_coalition"], rel=1e-9)
        assert c["grand_coalition"] == pytest.approx(_s(OUT, key)["omega"], rel=1e-9)
    assert aenf.run(PILOT, seed=1)["nvd"]["A"] != OUT["nvd"]["A"]


def test_inv13_no_double_counting_keys():
    for key, d in OUT["nvd"].items():
        keys = [c["double_count_key"] for c in d["contributions"]]
        assert len(keys) == len(set(keys)) == len(_s(OUT, key)["members"])


def test_inv13_shapley_permutation_symmetry_and_null_player():
    def v(c):
        return 10.0 * len(set(c) & {"A", "B"}) + 0.0 * ("Z" in c)
    r = aenf.shapley(["A", "B", "Z"], v)
    assert r["values"]["A"] == pytest.approx(10) and r["values"]["Z"] == pytest.approx(0)


def test_nvd_five_categories_separate_and_no_reward():
    for d in OUT["nvd"].values():
        cats = d["categories"]
        assert set(cats) == set(aenf.VALUE_CATEGORIES)
        assert cats["CONTRACTUAL_REWARD"]["value"] is None and cats["MOST_CREDIT"]["value"] is None
        assert cats["ECONOMIC_VALUE"]["status"] == "ESTIMATED_NOT_VERIFIED"


# --- invariant 14 -------------------------------------------------------------------------------------------
def test_inv14_nfp_records_have_no_value_rights_or_exclusivity():
    assert len(OUT["permits"]) == 4 * len(OUT["pareto"])
    for pm in OUT["permits"]:
        assert pm["financial_value"] is None and pm["creates_rights"] is False and pm["creates_obligation"] is False
        assert pm["exclusivity_status"] == "NON_EXCLUSIVE"
        assert pm["contractual_status"] == "SEPARATE_CONTRACT_REQUIRED"
        assert pm["mandate_holder"] is None
    assert {pm["permit_type"] for pm in OUT["permits"]} == {"NFP-A", "NFP-B", "NFP-C", "NFP-D"}


# --- invariant 15 -------------------------------------------------------------------------------------------
def test_inv15_predicted_only_in_scenario():
    for s in OUT["structures"]:
        if s["has_predicted"]:
            assert s["status"] in ("SCENARIO", "REJECTED") and not s["in_pareto"]
    assert any(s["has_predicted"] for s in OUT["structures"])
    assert not any(s["has_predicted"] for s in OUT["structures"] if s["status"] == "READY")


def test_inv15_all_predicted_means_no_ready():
    p = copy.deepcopy(PILOT)
    for x in p["participants"]:
        x["evidence_status"] = "PREDICTED"
    out = aenf.run(p)
    assert not any(s["status"] in ("READY", "PROPOSED") for s in out["structures"])
    assert out["pareto"] == []


# --- tvrdá omezení, EPE, MOST 2.0 -------------------------------------------------------------------------
@pytest.mark.parametrize("mutate,constraint", [
    (lambda p: [x.update(capital=1) for x in p["participants"] if x["kind"] == "finance"], "Financial"),
    (lambda p: [x.update(evidence_quality=10) for x in p["participants"]], "EvidenceQuality>=threshold"),
    (lambda p: [x.update(fee=0, margin=0, saving=0) for x in p["participants"]], "ParticipantViability>=min"),
])
def test_hard_constraints_reject(mutate, constraint):
    p = copy.deepcopy(PILOT)
    mutate(p)
    out = aenf.run(p)
    for s in out["structures"]:
        if s["variant"] in "ABC":
            assert not s["constraints"][constraint]
            assert s["status"] == "REJECTED" and not s["in_pareto"]


def test_capacity_constraint_checked():
    s = aenf.evaluate(PILOT, "A", [p["id"] for p in PILOT["participants"]
                                   if p["kind"] != "integrator" or p["id"] == "I01"])
    assert s["demand"] > s["capacity"] and not s["constraints"]["Capacity>=Demand"]


def test_epe_essential_participant_benefit_at_least_cost():
    for key in OUT["pareto"]:
        s = _s(OUT, key)
        ess = [pr for pr in s["epe"]["profiles"] if pr["essential"]]
        assert ess, "aspoň jeden nezbytný účastník"
        assert all(pr["benefit"] >= pr["cost"] + pr["outside_option"] for pr in ess)
        assert all(0 <= pr["participation_score"] <= 100 for pr in s["epe"]["profiles"])


def test_epe_essential_loss_maker_rejects_structure():
    p = copy.deepcopy(PILOT)
    for x in p["participants"]:
        if x["kind"] == "verifier":
            x["fee"] = 0                 # ověřovatelé jsou nezbytní a prodělávají
    out = aenf.run(p)
    for k in "BC":           # v B a C pokryjí ověřovatelé víc než 15 projektů, takže jsou nezbytní oba
        s = _s(out, k)
        assert all(pr["essential"] for pr in s["epe"]["profiles"] if pr["kind"] == "verifier")
        assert not s["constraints"]["EssentialBenefit>=Cost"] and s["status"] == "REJECTED"


def test_most2_regulatory_gate_not_in_average():
    e = _s(OUT, "E")
    assert e["most"]["regulatory_gate"] == "FAIL"
    assert "RE" not in e["most"]["dimensions"] and "RE" not in aenf.NFS_DIMS
    assert e["most"]["NFS"] > 0 and e["status"] == "REJECTED"   # vysoké NFS zákaz nepřebije
    assert len(e["most"]["dimensions"]) == 7                    # 6 vážených + IncE (+ brána zvlášť)


@pytest.mark.parametrize("nfs,band", [(100, "HIGH_READINESS"), (90, "HIGH_READINESS"), (89.99, "STABLE"),
                                      (75, "STABLE"), (74.9, "CONDITIONAL"), (60, "CONDITIONAL"),
                                      (59.9, "IMBALANCED"), (40, "IMBALANCED"), (39.9, "CRITICAL"), (0, "CRITICAL")])
def test_nfs_bands(nfs, band):
    assert aenf.nfs_band(nfs) == band


def test_ready_needs_nfs_75():
    for s in OUT["structures"]:
        if s["status"] == "READY":
            assert s["most"]["NFS"] >= 75 and s["hard_constraints_pass"]


# --- mezery a ECoI ----------------------------------------------------------------------------------------
def test_gaps_have_sources_validity_and_certainty():
    assert OUT["gaps"]
    for g in OUT["gaps"]:
        assert g["source_refs"] and g["valid_until"] == PILOT["valid_until"]
        assert 0 <= g["certainty"] <= 100 and g["status"] in ("DETECTED", "PREDICTED")
    assert any(g["opportunity_type"] == "UNUSED_CAPACITY" for g in OUT["gaps"])


def test_gap_missing_role_and_verification():
    p = copy.deepcopy(PILOT)
    p["participants"] = [x for x in p["participants"] if x["kind"] != "verifier"]
    types = {(g["capability"], g["opportunity_type"]) for g in aenf.gaps(p)}
    assert ("verification", "MISSING_ROLE") in types
    p = copy.deepcopy(PILOT)
    for x in p["participants"]:
        if x["kind"] == "verifier":
            x["has"] = {"verification": 1}
    assert ("verification", "MISSING_VERIFICATION") in {(g["capability"], g["opportunity_type"])
                                                        for g in aenf.gaps(p)}


def test_ecoi_range_symmetry_and_examples():
    m = {"has": {}, "needs": {"energy_tech": 1, "finance": 1}}
    t = {"has": {"energy_tech": 5}, "needs": {"customers": 1}}
    f = {"has": {"finance": 1}, "needs": {}}
    assert aenf.ecoi(m, t) == aenf.ecoi(t, m) == pytest.approx(25.0)
    assert aenf.ecoi(m, f) == pytest.approx(25.0)
    assert aenf.ecoi(t, f) == 0.0
    assert all(0 <= x["ECoI"] <= 100 for x in OUT["top_ecoi_pairs"])


# --- validace vstupu --------------------------------------------------------------------------------------
@pytest.mark.parametrize("mutate", [
    lambda p: p["participants"].append(dict(p["participants"][0])),
    lambda p: p["participants"][0].update(saving=float("nan")),
    lambda p: p["participants"][0].update(investment=float("inf")),
    lambda p: p["participants"][0].update(legal_ok="yes"),
    lambda p: p["participants"][0].update(kind="bank"),
    lambda p: p["participants"][0].update(evidence_status="CONFIRMED"),
    lambda p: p["participants"][0].update(evidence_quality=101),
    lambda p: p["forbidden_pairs"].append(["M01", "NOBODY"]),
])
def test_invalid_input_rejected(mutate):
    p = copy.deepcopy(PILOT)
    mutate(p)
    with pytest.raises(ValueError):
        aenf.run(p)


# --- databáze (migrace 003) ---------------------------------------------------------------------------------
@pytest.fixture
def stored(pg_db):
    return pg_db, aenf.store(pg_db, PILOT, OUT)


def test_db_store_rerun_no_duplicates(stored):
    con, ids = stored
    n = con.execute("SELECT count(*) AS n FROM economic_structures").fetchone()["n"]
    assert aenf.store(con, PILOT, OUT) == ids
    assert con.execute("SELECT count(*) AS n FROM economic_structures").fetchone()["n"] == n == len(OUT["structures"])
    assert con.execute("SELECT count(*) AS n FROM network_formation_permits").fetchone()["n"] == len(OUT["permits"])


def _structure(con, **kw):
    row = {"structure_type": "ENN", "variant": "A", "structure_name": "t", "formation_status": "PROPOSED",
           "legal_status": "PASS", "hard_constraints_pass": True, "in_pareto": True, "has_predicted": False,
           "stability_score": 80, "nfs_band": "STABLE", "synthetic": True, "estimated_network_value": 1, "input_sha256": "0" * 64,
           "model_version": "t"}
    row.update(kw)
    return con.execute(f"INSERT INTO economic_structures ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))}) "
                       "RETURNING id", tuple(row.values())).fetchone()["id"]


@pytest.mark.parametrize("kw", [
    {"legal_status": "FAIL"},                                             # inv. 12 + brána
    {"legal_status": "FAIL", "formation_status": "REJECTED"},             # inv. 12: v Pareto
    {"hard_constraints_pass": False},
    {"has_predicted": True, "in_pareto": False},                          # inv. 15
    {"has_predicted": True, "in_pareto": False, "formation_status": "READY"},
    {"formation_status": "READY", "stability_score": 74.99},
    {"formation_status": "READY", "stability_score": None, "nfs_band": None},
    {"stability_score": float("nan")},
    {"estimated_network_value": float("inf")},
    {"variant": "F"}, {"structure_type": "XXX"},
])
def test_db_structure_rules(pg_db, kw):
    with pytest.raises(psycopg.Error):
        _structure(pg_db, **kw)
    pg_db.rollback()


def test_db_valid_structures_accepted(pg_db):
    _structure(pg_db, legal_status="FAIL", formation_status="REJECTED", in_pareto=False)
    _structure(pg_db, has_predicted=True, in_pareto=False, formation_status="SCENARIO")
    _structure(pg_db, formation_status="READY", stability_score=75)
    pg_db.commit()


def test_db_inv15_predicted_candidate_refused_for_ready(pg_db):
    sid = _structure(pg_db, formation_status="READY")
    with pytest.raises(psycopg.Error, match="predicted"):
        pg_db.execute("""INSERT INTO structure_candidates (structure_id, entity_id, external_ref, proposed_role,
            participation_status, evidence_status) VALUES (%s, gen_random_uuid(), 'X', 'manufacturer', 'CANDIDATE',
            'PREDICTED')""", (sid,))
    pg_db.rollback()


def test_db_candidates_only_candidate_status(pg_db):
    sid = _structure(pg_db)
    with pytest.raises(psycopg.Error):
        pg_db.execute("""INSERT INTO structure_candidates (structure_id, entity_id, external_ref, proposed_role,
            participation_status, evidence_status) VALUES (%s, gen_random_uuid(), 'X', 'm', 'CONFIRMED',
            'VERIFIED')""", (sid,))
    pg_db.rollback()


def test_db_inv12_forbidden_relationship_refused_in_pareto(pg_db):
    sid = _structure(pg_db)
    a, b = [pg_db.execute("""INSERT INTO structure_candidates (structure_id, entity_id, external_ref, proposed_role,
        participation_status, evidence_status) VALUES (%s, gen_random_uuid(), %s, 'm', 'CANDIDATE', 'VERIFIED')
        RETURNING entity_id""", (sid, x)).fetchone()["entity_id"] for x in ("P", "Q")]
    with pytest.raises(psycopg.Error, match="legally allowed"):
        pg_db.execute("""INSERT INTO structure_relationships (structure_id, source_entity, target_entity,
            relationship_type, legal_status, valid_from) VALUES (%s,%s,%s,'COOPERATES_WITH','FORBIDDEN',NOW())""",
                      (sid, a, b))
    pg_db.rollback()


def test_db_essential_loss_maker_refused(pg_db):
    sid = _structure(pg_db)
    e = pg_db.execute("""INSERT INTO structure_candidates (structure_id, entity_id, external_ref, proposed_role,
        participation_status, evidence_status) VALUES (%s, gen_random_uuid(), 'P', 'm', 'CANDIDATE', 'VERIFIED')
        RETURNING entity_id""", (sid,)).fetchone()["entity_id"]
    with pytest.raises(psycopg.Error, match="essential"):
        pg_db.execute("""INSERT INTO participation_profiles (structure_id, entity_id, contribution_type,
            expected_benefit, expected_cost, participation_score, essential, evidence_status)
            VALUES (%s,%s,'x',10,11,50,TRUE,'VERIFIED')""", (sid, e))
    pg_db.rollback()


@pytest.mark.parametrize("cols,vals", [
    ("exclusivity_status", "'EXCLUSIVE'"),
    ("contractual_status", "'REWARD_GRANTED'"),
])
def test_db_inv14_permit_cannot_be_exclusive_or_rewarded(pg_db, cols, vals):
    sid = _structure(pg_db)
    base = {"exclusivity_status": "'NON_EXCLUSIVE'", "contractual_status": "'SEPARATE_CONTRACT_REQUIRED'"}
    base[cols] = vals
    with pytest.raises(psycopg.Error):
        pg_db.execute(f"""INSERT INTO network_formation_permits (structure_id, permit_code, permit_type, mandate_scope,
            exclusivity_status, contractual_status, valid_until, status) VALUES (%s, 'NFP-2027-0000ABCD-A', 'NFP-A', 's',
            {base['exclusivity_status']}, {base['contractual_status']}, '2027-12-31', 'RECORDED')""", (sid,))
    pg_db.rollback()


def test_db_inv14_permit_table_has_no_value_column(pg_db):
    cols = {r["column_name"] for r in pg_db.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'network_formation_permits'")}
    assert not any(w in c for c in cols for w in ("value", "amount", "credit", "reward", "price"))


@pytest.mark.parametrize("cat,status,ref", [("MOST_CREDIT", "PREDICTED", "model"),
                                            ("CONTRACTUAL_REWARD", "UNVERIFIED", "model"),
                                            ("CONTRIBUTION_VALUE", "PREDICTED", "NFP-2027-0001-A"),
                                            ("MOST_CREDIT", "VERIFIED", "nfp-2027-0001-B")])
def test_db_inv14_no_credit_or_reward_from_model_or_permit(pg_db, cat, status, ref):
    sid = _structure(pg_db)
    with pytest.raises(psycopg.Error):
        pg_db.execute("""INSERT INTO contribution_records (structure_id, entity_id, contribution_type,
            contribution_value, value_category, method, double_count_key, evidence_reference, verification_status,
            verified_at) VALUES (%s, gen_random_uuid(), 'x', 1, %s, 'DIRECT', 'k', %s, %s, %s)""",
                      (sid, cat, ref, status, "2027-01-01" if status == "VERIFIED" else None))
    pg_db.rollback()


def test_db_inv13_same_contribution_twice_refused(stored):
    con, ids = stored
    row = con.execute("SELECT * FROM contribution_records LIMIT 1").fetchone()
    with pytest.raises(psycopg.Error):
        con.execute("""INSERT INTO contribution_records (structure_id, entity_id, contribution_type,
            contribution_value, value_category, method, double_count_key, evidence_reference, verification_status)
            VALUES (%s,%s,'x',1,%s,%s,%s,'e','PREDICTED')""",
                    (row["structure_id"], row["entity_id"], row["value_category"], row["method"],
                     row["double_count_key"]))
    con.rollback()


def test_db_stored_shapley_sums_to_network_value(stored):
    con, _ = stored
    for r in con.execute("""SELECT s.estimated_network_value AS omega, sum(c.contribution_value) AS total
            FROM economic_structures s JOIN contribution_records c ON c.structure_id = s.id
            WHERE c.method = 'SHAPLEY' GROUP BY s.id, s.estimated_network_value"""):
        assert math.isclose(float(r["total"]), float(r["omega"]), rel_tol=1e-9)


@pytest.mark.parametrize("table", ["economic_structures", "structure_candidates", "structure_relationships",
                                   "formation_opportunities", "participation_profiles", "network_formation_permits",
                                   "contribution_records", "structure_scenarios"])
def test_db_history_immutable(stored, table):
    con, _ = stored
    for sql in (f"UPDATE {table} SET id = id", f"DELETE FROM {table}", f"TRUNCATE {table} CASCADE"):
        con.execute("SAVEPOINT s")
        with pytest.raises(psycopg.Error):
            con.execute(sql)
        con.execute("ROLLBACK TO SAVEPOINT s")
    con.rollback()


def test_db_stored_statuses_match_output(stored):
    con, _ = stored
    rows = {r["structure_name"]: r for r in con.execute(
        "SELECT structure_name, formation_status, in_pareto FROM economic_structures")}
    for s in OUT["structures"]:
        assert rows[s["name"]]["formation_status"] == s["status"]
        assert rows[s["name"]]["in_pareto"] == s["in_pareto"]


# --- Kontrolor v5, kolo 1 -----------------------------------------------------------------------------------------
TDATA = ROOT / "tests" / "data"


def test_k1_1_negative_omega_shapley_sums_to_omega_and_not_proposed():
    p = json.loads((TDATA / "k5_negative_omega_SYNTHETIC.json").read_text(encoding="utf-8"))
    out = aenf.run(p)
    for s in out["structures"]:
        if s["omega"] <= 0:
            assert not s["constraints"]["Omega>0"] and s["status"] in ("REJECTED", "SCENARIO")
            assert not s["in_pareto"]
    # efektivita i pro zápornou hodnotu: v(C) se neořezává nulou
    s = next(s for s in out["structures"] if s["structure_key"] == "A")
    v = aenf.coalition_value(p, "A")
    assert v(frozenset(s["members"])) == pytest.approx(s["omega"])
    r = aenf.shapley(s["members"], v)
    assert r["sum"] == pytest.approx(s["omega"])


def test_k1_2_essential_benefit_compared_unrounded():
    p = json.loads((TDATA / "k5_epe_rounding_SYNTHETIC.json").read_text(encoding="utf-8"))
    out = aenf.run(p)
    for s in out["structures"]:
        bad = [pr for pr in s["epe"]["profiles"] if pr["essential"] and pr["benefit"] < pr["cost"]]
        if bad:
            assert not s["constraints"]["EssentialBenefit>=Cost"]
            assert s["status"] == "REJECTED" and not s["in_pareto"]
    b = _s(out, "B")                                   # decentralizovaná síť (dřívější „C“ z nálezu)
    t1 = next(pr for pr in b["epe"]["profiles"] if pr["participant"] == "T1")
    assert t1["essential"] and t1["cost"] - t1["benefit"] == pytest.approx(4e-7, abs=1e-9)
    assert b["status"] == "REJECTED" and "B" not in out["pareto"]


def _cand(con, sid, ref="P", status="VERIFIED"):
    return con.execute("""INSERT INTO structure_candidates (structure_id, entity_id, external_ref, proposed_role,
        participation_status, evidence_status) VALUES (%s, gen_random_uuid(), %s, 'm', 'CANDIDATE', %s)
        RETURNING entity_id""", (sid, ref, status)).fetchone()["entity_id"]


CONTRIB = """INSERT INTO contribution_records (structure_id, entity_id, contribution_type, contribution_value,
    value_category, method, double_count_key, evidence_reference, verification_status, verified_at)
    VALUES (%s,%s,'x',1,%s,%s,%s,%s,%s,%s)"""


def test_k1_3_same_participant_contribution_twice_or_non_member_refused(pg_db):
    sid = _structure(pg_db)
    e = _cand(pg_db, sid)
    key = "t|M01|CONTRIBUTION_VALUE|SHAPLEY"
    pg_db.execute(CONTRIB, (sid, e, "CONTRIBUTION_VALUE", "SHAPLEY", key, "model", "PREDICTED", None))
    for args in ((sid, e, "CONTRIBUTION_VALUE", "SHAPLEY", "t2|M01|CONTRIBUTION_VALUE|SHAPLEY", "model", "PREDICTED",
                  None),
                 (sid, "00000000-0000-0000-0000-000000000001", "CONTRIBUTION_VALUE", "SHAPLEY",
                  "t3|X|CONTRIBUTION_VALUE|SHAPLEY", "model", "PREDICTED", None)):
        pg_db.execute("SAVEPOINT s")
        with pytest.raises(psycopg.Error):
            pg_db.execute(CONTRIB, args)
        pg_db.execute("ROLLBACK TO SAVEPOINT s")
    pg_db.rollback()


@pytest.mark.parametrize("ref", ["permit:NFP-2027-0000ABCD-A", "see nfp", "{pid}", "{pid_nodash}", "x {code} y"])
def test_k1_4_credit_or_reward_never_from_permit(pg_db, ref):
    sid = _structure(pg_db)
    e = _cand(pg_db, sid)
    pid = pg_db.execute("""INSERT INTO network_formation_permits (structure_id, permit_code, permit_type, mandate_scope,
        exclusivity_status, contractual_status, valid_until, status) VALUES (%s, 'NFP-2027-0000ABCD-A', 'NFP-A', 's',
        'NON_EXCLUSIVE', 'SEPARATE_CONTRACT_REQUIRED', '2027-12-31', 'RECORDED') RETURNING id""", (sid,)).fetchone()["id"]
    ref = ref.format(pid=pid, pid_nodash=str(pid).replace("-", "").upper(), code="nfp-2027-0000abcd-a")
    for cat in ("MOST_CREDIT", "CONTRACTUAL_REWARD", "CONTRIBUTION_VALUE"):
        pg_db.execute("SAVEPOINT s")
        with pytest.raises(psycopg.Error):
            pg_db.execute(CONTRIB, (sid, e, cat, "DIRECT", f"t|M01|{cat}|DIRECT", ref, "VERIFIED", "2027-01-01"))
        pg_db.execute("ROLLBACK TO SAVEPOINT s")
    pg_db.rollback()


@pytest.mark.parametrize("status", ["READY", "PROPOSED"])
def test_k1_5_predicted_need_refused_for_non_scenario(pg_db, status):
    sid = _structure(pg_db, formation_status=status)
    with pytest.raises(psycopg.Error, match="predicted need"):
        pg_db.execute("""INSERT INTO formation_opportunities (structure_id, opportunity_type, description, status,
            source_refs, valid_until) VALUES (%s, 'DEMAND_WITHOUT_SUPPLY', 'd', 'PREDICTED', ARRAY['M01'],
            '2027-12-31')""", (sid,))
    pg_db.rollback()


def test_k1_6_different_input_can_be_stored_in_same_db(pg_db):
    ids1 = aenf.store(pg_db, PILOT, OUT)
    p = copy.deepcopy(PILOT)
    p["participants"][0]["saving"] += 1
    out2 = aenf.run(p)
    ids2 = aenf.store(pg_db, p, out2)
    assert not (set(ids1) & set(ids2))
    sid = aenf.structure_id(out2["input_sha256"], "A")
    stored = {r["external"]: float(r["v"]) for r in pg_db.execute(
        """SELECT c.external_ref AS external, r.contribution_value AS v FROM contribution_records r
           JOIN structure_candidates c ON c.structure_id = r.structure_id AND c.entity_id = r.entity_id
           WHERE r.structure_id = %s AND r.method = 'SHAPLEY'""", (sid,))}
    assert stored == pytest.approx({c["participant"]: c["value"] for c in out2["nvd"]["A"]["contributions"]})


def test_k2_6_seed_is_not_part_of_structure_id_and_second_seed_is_refused(pg_db):
    """Kontrolor k2/6: stejný vstup s jiným semínkem nesmí vytvořit druhou kopii struktury a příspěvků."""
    assert list(inspect.signature(aenf.structure_id).parameters) == ["h", "key"]
    aenf.store(pg_db, PILOT, OUT)
    with pytest.raises(ValueError):
        aenf.store(pg_db, PILOT, aenf.run(PILOT, seed=7))
    n = pg_db.execute("SELECT count(*) AS n FROM economic_structures").fetchone()["n"]
    assert n == len(OUT["structures"])


def test_k1_7_excluded_together_fails_legal_even_without_edge():
    p = copy.deepcopy(PILOT)
    p["excluded_together"] = [["F03", "V02"]]       # oba jsou ve všech variantách
    out = aenf.run(p)
    assert all(s["legal"] == "FAIL" for s in out["structures"]) and out["pareto"] == []


def test_k1_7_forbidden_relationship_is_edge_based():
    """`forbidden_pairs` je zákaz vztahu (L_ij = 0 jako v RHE 1.2): bez přímého vztahu struktura projde."""
    a = _s(OUT, "A")
    assert {"F03", "V02"} <= set(a["members"]) and ["F03", "V02"] not in a["edges"] and a["legal"] == "PASS"


@pytest.mark.parametrize("kw", [{"has_predicted": True, "in_pareto": True, "formation_status": "SCENARIO"},
                                {"in_pareto": True, "formation_status": "SCENARIO"}])
def test_k1_8_db_pareto_never_scenario_or_predicted(pg_db, kw):
    with pytest.raises(psycopg.Error):
        _structure(pg_db, **kw)
    pg_db.rollback()


def test_k1_8_predicted_candidate_only_in_flagged_scenario(pg_db):
    sid = _structure(pg_db, formation_status="SCENARIO", in_pareto=False, has_predicted=False)
    with pytest.raises(psycopg.Error, match="predicted"):
        _cand(pg_db, sid, status="PREDICTED")
    pg_db.rollback()
    sid = _structure(pg_db, formation_status="SCENARIO", in_pareto=False, has_predicted=True)
    _cand(pg_db, sid, status="PREDICTED")
    pg_db.rollback()


def test_k1_9_missing_risk_defaults_and_huge_values_rejected():
    p = copy.deepcopy(PILOT)
    for x in p["participants"]:
        x.pop("risk")
    assert aenf.run(p)["pareto"]
    p = copy.deepcopy(PILOT)
    p["participants"][0]["saving"] = 1e308
    p["participants"][1]["saving"] = 1e308
    with pytest.raises(ValueError, match="finite"):
        aenf.run(p)


def test_k1_9_variant_names_follow_zadani():
    assert aenf.VARIANTS["B"].startswith("Decentral") and aenf.VARIANTS["C"].startswith("Regional")


# --- Kontrolor, 2. kolo --------------------------------------------------------------------------------------
@pytest.mark.parametrize("cat", ["MOST_CREDIT", "CONTRACTUAL_REWARD"])
def test_k2_1_credit_and_reward_do_not_exist_before_rhe14(pg_db, cat):
    """Kredit ani odměna nevzniká v RHE 1.3 vůbec, s jakýmkoli odkazem (i bez NFP)."""
    sid = _structure(pg_db)
    e = _cand(pg_db, sid)
    with pytest.raises(psycopg.Error):
        pg_db.execute(CONTRIB, (sid, e, cat, "DIRECT", f"t|M01|{cat}|DIRECT", "contract:123", "VERIFIED", "2027-01-01"))
    pg_db.rollback()


def test_k2_1_permit_refused_if_contribution_already_references_it(pg_db):
    """Pořadí vkládání: příspěvek s odkazem na budoucí NFP, pak NFP → NFP odmítnuto."""
    sid = _structure(pg_db)
    e = _cand(pg_db, sid)
    pg_db.execute(CONTRIB, (sid, e, "CONTRIBUTION_VALUE", "DIRECT", "t|M01|CONTRIBUTION_VALUE|DIRECT", "ref 0000ABCD", "VERIFIED",
                            "2027-01-01"))
    with pytest.raises(psycopg.Error, match="already references this permit"):
        pg_db.execute("""INSERT INTO network_formation_permits (structure_id, permit_code, permit_type, mandate_scope,
            exclusivity_status, contractual_status, valid_until, status) VALUES (%s, 'NFP-2027-0000ABCD-A', 'NFP-A',
            's', 'NON_EXCLUSIVE', 'SEPARATE_CONTRACT_REQUIRED', '2027-12-31', 'RECORDED')""", (sid,))
    pg_db.rollback()


def test_k2_2_omega_rounded_to_zero_is_not_positive():
    """Ω, které se zaokrouhlí na 0, nesmí projít podmínkou Omega>0 a nesmí být v Pareto."""
    q = json.loads((ROOT / "tests" / "data" / "k5_omega_rounding_SYNTHETIC.json").read_text(encoding="utf-8"))
    out = aenf.run(q)
    c = _s(out, "C")
    assert c["omega"] == 0 and not c["constraints"]["Omega>0"] and c["status"] == "REJECTED" and not c["in_pareto"]
    assert all(s["omega"] > 0 for s in out["structures"] if s["in_pareto"] or s["status"] in ("PROPOSED", "READY"))


@pytest.mark.parametrize("status", [None, 0])
def test_k2_2_db_refuses_proposed_without_positive_omega(pg_db, status):
    with pytest.raises(psycopg.Error):
        _structure(pg_db, estimated_network_value=status)
    pg_db.rollback()


def test_k2_3_rejected_evidence_participant_never_in_structure():
    q = copy.deepcopy(PILOT)
    next(p for p in q["participants"] if p["id"] == "T01")["evidence_status"] = "REJECTED"
    out = aenf.run(q)
    assert not any("T01" in s["members"] for s in out["structures"])
    ev = aenf.evaluate(q, "A", aenf.select_members(q, "A") + ["T01"])
    assert ev["constraints"]["NoRejectedEvidence"] is False and aenf.status_of(ev) == "REJECTED"


def test_k2_3_db_refuses_rejected_candidate_in_proposed(pg_db):
    sid = _structure(pg_db)
    with pytest.raises(psycopg.Error):
        _cand(pg_db, sid, status="REJECTED")
    pg_db.rollback()


def test_k2_4_nvd_cross_check_detects_mismatch():
    s = dict(_s(OUT, "A"))
    s["omega"] = s["omega"] + 1
    with pytest.raises(AssertionError):
        aenf.nvd(PILOT, s)


@pytest.mark.parametrize("field", ["forbidden_pairs", "excluded_together"])
def test_k2_5_self_pair_refused(field):
    q = copy.deepcopy(PILOT)
    q[field] = [["M01", "M01"]]
    with pytest.raises(ValueError, match="same participant"):
        aenf.run(q)


# --- Kontrolor, 3. kolo --------------------------------------------------------------------------------------
PERMIT = """INSERT INTO network_formation_permits (structure_id, permit_code, permit_type, mandate_scope,
    exclusivity_status, contractual_status, valid_until, status) VALUES (%s, 'NFP-2027-DEADBEEF-A', 'NFP-A', 's',
    'NON_EXCLUSIVE', 'SEPARATE_CONTRACT_REQUIRED', '2027-12-31', 'RECORDED')"""


@pytest.mark.parametrize("isolation", ["READ COMMITTED", "REPEATABLE READ", "SERIALIZABLE"])
@pytest.mark.parametrize("order", ["permit_first", "contribution_first"])
def test_k3_3_concurrent_permit_and_referencing_contribution(pg_db, isolation, order):
    """Invariant 14 i při souběhu: NFP a příspěvek s odkazem na něj nesmí být v DB oba."""
    from test_v4_enoe import _race
    sid = _structure(pg_db)
    e = _cand(pg_db, sid)
    pg_db.commit()
    p_args = (sid,)
    c_args = (sid, e, "CONTRIBUTION_VALUE", "DIRECT", "t|M01|CONTRIBUTION_VALUE|DIRECT", "mandate DEADBEEF", "VERIFIED",
              "2027-01-01")
    if order == "permit_first":
        errors = _race(pg_db.info.dsn, isolation, PERMIT, p_args, CONTRIB, c_args)
    else:
        errors = _race(pg_db.info.dsn, isolation, CONTRIB, c_args, PERMIT, p_args)
    assert len(errors) == 1
    n_p = pg_db.execute("SELECT count(*) AS n FROM network_formation_permits").fetchone()["n"]
    n_c = pg_db.execute("SELECT count(*) AS n FROM contribution_records").fetchone()["n"]
    assert n_p + n_c == 1


def test_k3_3_nfp_guard_only_from_trigger(pg_db):
    for sql in ("INSERT INTO nfp_reference_guard (guard_key) VALUES ('nfp')",
                "UPDATE nfp_reference_guard SET touched = 0", "DELETE FROM nfp_reference_guard",
                "TRUNCATE nfp_reference_guard"):
        pg_db.execute("SAVEPOINT s")
        with pytest.raises(psycopg.Error):
            pg_db.execute(sql)
        pg_db.execute("ROLLBACK TO SAVEPOINT s")
    pg_db.rollback()


def test_k3_1_nvd_has_marginal_and_shapley_and_both_are_stored(pg_db):
    for key, d in OUT["nvd"].items():
        s = _s(OUT, key)
        m = {c["participant"]: c["value"] for c in d["marginal_contributions"]}
        assert set(m) == set(s["members"])
        v = aenf.coalition_value(PILOT, s["variant"])
        p = s["members"][0]
        assert m[p] == pytest.approx(v(frozenset(s["members"])) - v(frozenset(s["members"]) - {p}), abs=1e-6)
    aenf.store(pg_db, PILOT, OUT)
    rows = pg_db.execute("""SELECT r.structure_id, r.method, count(*) AS n FROM contribution_records r
        GROUP BY 1, 2""").fetchall()
    methods = {}
    for r in rows:
        methods.setdefault(r["structure_id"], {})[r["method"]] = r["n"]
    assert methods and all(set(m) == {"SHAPLEY", "MARGINAL"} and m["SHAPLEY"] == m["MARGINAL"]
                           for m in methods.values())


MINI = {"valid_until": "2027-12-31T00:00:00", "participants": [
    {"id": "T1", "kind": "tech_supplier", "region": "R", "legal_ok": True, "evidence_status": "VERIFIED",
     "has": {"energy_tech": 1}},
    {"id": "P1", "kind": "manufacturer", "region": "R", "legal_ok": True, "evidence_status": "PREDICTED",
     "needs": {"energy_tech": 5}}]}


@pytest.mark.parametrize("ev", ["PREDICTED", "REJECTED"])
def test_k3_2_predicted_or_rejected_need_never_in_detected_gap(ev):
    q = copy.deepcopy(MINI)
    q["participants"][1]["evidence_status"] = ev
    g = aenf.gaps(q)
    det = [x for x in g if x["status"] == "DETECTED"]
    assert [(x["opportunity_type"], x["quantity"], x["source_refs"]) for x in det] == \
        [("SUPPLY_WITHOUT_DEMAND", 1.0, ["T1"])]
    pred = [x for x in g if x["status"] == "PREDICTED"]
    assert (pred == []) if ev == "REJECTED" else \
        [(x["opportunity_type"], x["quantity"]) for x in pred] == [("DEMAND_WITHOUT_SUPPLY", 4.0)]


def test_k3_2_pilot_detected_gaps_ignore_predicted_participants():
    conf = copy.deepcopy(PILOT)
    conf["participants"] = [p for p in conf["participants"] if p["evidence_status"] not in ("PREDICTED", "REJECTED")]
    det = sorted((g["capability"], g["opportunity_type"], g["quantity"]) for g in aenf.gaps(PILOT)
                 if g["status"] == "DETECTED")
    det_conf = sorted((g["capability"], g["opportunity_type"], g["quantity"]) for g in aenf.gaps(conf)
                      if g["status"] == "DETECTED")
    assert det == det_conf


# --- Kontrolor, 4. kolo --------------------------------------------------------------------------------------
def test_k4_b1_no_node_over_its_capacity_and_no_isolated_member():
    """Kapacita platí pro každý uzel, ne jen v součtu; člen bez vztahu ve struktuře není."""
    allp = {p["id"]: p for p in PILOT["participants"]}
    for s in OUT["structures"]:
        members = [allp[i] for i in s["members"]]
        edges, load = aenf._hub_and_edges(s["variant"], members)
        over = {h: l for h, l in load.items() if "capacity" in allp[h] and l > math.floor(allp[h]["capacity"])}
        linked = {x for e in edges for x in e}
        if s["status"] in ("PROPOSED", "READY") or s["in_pareto"]:
            assert over == {} and set(s["members"]) <= linked, (s["structure_key"], over)
        asg = aenf._assignments(members)
        for role, a in asg.items():
            for n in {x for x in a.values()}:
                assert sum(1 for x in a.values() if x == n) <= math.floor(allp[n]["capacity"])


def test_k4_b1_overloaded_hub_fails_node_capacity():
    """Struktura D se všemi podniky přetíží sdílenou infrastrukturu (T07, kapacita 7) a neprojde."""
    ids = sorted(set(_s(OUT, "D")["members"]) | {p["id"] for p in PILOT["participants"]
                                                 if p["kind"] == "manufacturer" and p["evidence_status"] == "VERIFIED"})
    ev = aenf.evaluate(PILOT, "D", ids)
    assert "T07" in ev["node_problems"]["overloaded"] and ev["constraints"]["NodeCapacity"] is False
    assert aenf.status_of(ev) == "REJECTED"


def test_k4_b1_epe_and_shapley_follow_real_assignment():
    """Dodavatel bez přiděleného projektu nemá přínos z marže; přínos = marže × přidělené projekty."""
    b = _s(OUT, "B")
    allp = {p["id"]: p for p in PILOT["participants"]}
    asg = aenf._assignments([allp[i] for i in b["members"]])["tech_supplier"]
    for pr in b["epe"]["profiles"]:
        if pr["kind"] == "tech_supplier":
            n = sum(1 for x in asg.values() if x == pr["participant"])
            assert n >= 1 and pr["benefit"] == pytest.approx(allp[pr["participant"]].get("margin", 0.0) * n)


def test_k4_d1_nfp_reference_with_other_separators_refused(pg_db):
    sid = _structure(pg_db)
    e = _cand(pg_db, sid)
    pid = pg_db.execute(PERMIT + " RETURNING id", (sid,)).fetchone()["id"]
    spaced = " ".join(str(pid).replace("-", "")[i:i + 4] for i in range(0, 32, 4))
    for ref in ("mandate DEAD-BEEF", "DEAD BEEF", "dead.beef", spaced):
        pg_db.execute("SAVEPOINT s")
        with pytest.raises(psycopg.Error, match="network formation permit"):
            pg_db.execute(CONTRIB, (sid, e, "CONTRIBUTION_VALUE", "DIRECT", "t|M01|CONTRIBUTION_VALUE|DIRECT", ref,
                                    "VERIFIED", "2027-01-01"))
        pg_db.execute("ROLLBACK TO SAVEPOINT s")
    pg_db.rollback()


@pytest.mark.parametrize("key", ["C|M01|saving", "C|M01|CONTRIBUTION_VALUE|COUNTERFACTUAL", "C|M01|NETWORK_VALUE|DIRECT"])
def test_k4_d2_double_count_key_bound_to_category_and_method(pg_db, key):
    sid = _structure(pg_db)
    e = _cand(pg_db, sid)
    with pytest.raises(psycopg.Error):
        pg_db.execute(CONTRIB, (sid, e, "CONTRIBUTION_VALUE", "DIRECT", key, "doc:1", "VERIFIED", "2027-01-01"))
    pg_db.rollback()


def test_k4_d3_essential_participant_outside_option_counts():
    p = copy.deepcopy(PILOT)
    next(x for x in p["participants"] if x["id"] == "I01")["outside_option"] = 500000
    c = _s(aenf.run(p), "C")
    assert c["constraints"]["EssentialBenefit>=Cost"] is False and c["status"] == "REJECTED" and not c["in_pareto"]


def test_k4_d4_stored_shapley_sums_exactly_to_stored_omega(pg_db):
    aenf.store(pg_db, PILOT, OUT)
    rows = pg_db.execute("""SELECT s.estimated_network_value AS v, sum(c.contribution_value) AS sm
        FROM economic_structures s JOIN contribution_records c ON c.structure_id = s.id AND c.method = 'SHAPLEY'
        GROUP BY s.id, s.estimated_network_value""").fetchall()
    assert rows and all(r["v"] == r["sm"] for r in rows)


def test_k4_d5_nfs_band_out_of_range_raises():
    with pytest.raises(ValueError):
        aenf.nfs_band(float("nan"))


# --- Kontrolor, 5. kolo (Lord: opravit body 2 a 3) -------------------------------------------------------------
@pytest.mark.parametrize("key", ["A", "B", "C", "D"])
def test_k5_2_assignment_never_uses_forbidden_pair_and_is_a_relationship(key):
    """Přidělení projektu je vztah: je v edges (Legal ho kontroluje) a zakázaná dvojice se nepřidělí."""
    allp = {p["id"]: p for p in PILOT["participants"]}
    s0 = _s(OUT, key)
    asg0 = aenf._assignments([allp[i] for i in s0["members"]])
    edges0 = {tuple(e) for e in s0["edges"]}
    assert all(tuple(sorted((n, m))) in edges0 for a in asg0.values() for m, n in a.items())
    m, t = sorted(asg0["tech_supplier"].items())[0]
    p = copy.deepcopy(PILOT)
    p["forbidden_pairs"].append([t, m])
    s = _s(aenf.run(p), key)
    fb = aenf._forbidden(p)
    asg = aenf._assignments([allp[i] for i in s["members"]], fb)
    assert asg["tech_supplier"].get(m) != t
    if [min(t, m), max(t, m)] in s["edges"]:          # vztah daný topologií (střed sítě): Legal ho zamítne
        assert s["legal"] == "FAIL" and not s["in_pareto"] and s["status"] == "REJECTED"
    elif s["in_pareto"] or s["status"] in ("PROPOSED", "READY"):
        assert s["legal"] == "PASS"


def test_k5_2_manufacturer_with_only_forbidden_supplier_is_left_out():
    p = copy.deepcopy(PILOT)
    techs = [x["id"] for x in p["participants"] if x["kind"] == "tech_supplier"]
    p["forbidden_pairs"] += [[t, "M01"] for t in techs]
    out = aenf.run(p)
    for s in out["structures"]:
        if s["status"] in ("PROPOSED", "READY"):
            assert "M01" not in s["members"]


def test_k5_3_regional_is_share_of_local_project_relationships():
    allp = {p["id"]: p for p in PILOT["participants"]}
    for s in OUT["structures"]:
        asg = aenf._assignments([allp[i] for i in s["members"]], aenf._forbidden(PILOT))
        pairs = [(n, m) for a in asg.values() for m, n in a.items()]
        local = sum(1 for n, m in pairs if allp[n]["region"] == allp[m]["region"])
        assert s["objectives"]["regional"] == pytest.approx(100.0 * local / len(pairs), abs=1e-6)


def test_k5_3_small_structure_d_is_dominated():
    front = [_s(OUT, k) for k in OUT["pareto"]]
    assert any(aenf.dominates(f["objectives"], _s(OUT, "D")["objectives"]) for f in front)
