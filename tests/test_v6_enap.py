"""T-001 v6 / M4: RHE 1.4 ENAP. Invarianty 16–20 a přijímací příkaz."""
import ast
import copy
import io
import json
from contextlib import redirect_stdout
from pathlib import Path

import psycopg
import pytest

from clale_core import enap, enap_synthetic

ROOT = Path(__file__).resolve().parents[1]
PILOT = json.loads((ROOT / "data" / "SYNTHETIC" / "pilot_30.json").read_text(encoding="utf-8"))
OUT = enap.run(PILOT)


def _c(out, key):
    return next(c for c in out["cases"] if c["key"] == key)


@pytest.fixture
def stored(pg_db):
    ids = enap.store(pg_db, PILOT, OUT)
    return pg_db, ids


def _try(con, sql, args=(), match=None):
    con.execute("SAVEPOINT s")
    with pytest.raises(psycopg.Error, match=match):
        con.execute(sql, args)
    con.execute("ROLLBACK TO SAVEPOINT s")


def _actor(con):
    con.execute("SELECT set_config('clale.actor', 'test', true)")


# --- data a přijímací příkaz ------------------------------------------------------------------------------
def test_pilot_is_generated_and_synthetic():
    assert enap_synthetic.build() == PILOT
    kinds = {}
    for p in PILOT["participants"]:
        kinds[p["kind"]] = kinds.get(p["kind"], 0) + 1
    assert kinds == {"manufacturer": 20, "tech_supplier": 4, "energy_specialist": 2, "integrator": 2,
                     "finance": 1, "verifier": 1}
    assert PILOT["synthetic"] is True and all("SYNTHETIC" in p["name"] for p in PILOT["participants"])


def test_acceptance_cli_case1_settled_case2_stops_before_active():
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert enap.main(["--pilot", str(ROOT / "data" / "SYNTHETIC" / "pilot_30.json")]) == 0
    out = json.loads(buf.getvalue())
    c1, c2 = _c(out, "CASE-1"), _c(out, "CASE-2")
    assert c1["path"][0] == "DISCOVERED" and c1["path"][-2:] == ["SETTLED", "CLOSED"]
    assert c1["path"] == enap.MAIN
    assert c1["outcome"]["EAV"] == 200000.0 and c1["outcome"]["EAV_activation"] == 230000.0
    assert c1["credits"] and all(x["EAC-P"]["label"].startswith("PROVISIONAL") for x in c1["credits"])
    assert c2["stopped_before"] == "ACTIVE" and "ACTIVE" not in c2["path"] and c2["AAG"]["status"] == "BLOCKED"
    assert "consents" in c2["AAG"]["unmet_conditions"]


def test_acceptance_cli_store_shows_audit_and_eac(pg_db, capsys):
    assert enap.main(["--pilot", str(ROOT / "data" / "SYNTHETIC" / "pilot_30.json"), "--dsn", pg_db.info.dsn,
                      "--store"]) == 0
    out = json.loads(capsys.readouterr().out)
    c1, c2 = _c(out, "CASE-1"), _c(out, "CASE-2")
    assert [a["to"] for a in c1["audit"]][-3:] == ["VERIFYING", "SETTLED", "CLOSED"]
    assert all(a["actor"] for a in c1["audit"])
    assert {e["type"] for e in c1["eac_export"]} == {"EAC-P", "EAC-V", "EAC-S"}
    assert [a["to"] for a in c2["audit"]][-1] == "APPROVED" and c2["eac_export"] == []
    d1, d2 = c1["phase_durations_s"], c2["phase_durations_s"]
    assert all(v is not None and v >= 0 for v in d1.values())
    assert d2["APPROVED->ACTIVE"] is None and d2["DISCOVERED->CONTACTED"] is not None


def test_deterministic():
    assert json.dumps(enap.run(PILOT), sort_keys=True) == json.dumps(OUT, sort_keys=True)


# --- indexy ------------------------------------------------------------------------------------------------
def test_ovi_mean_and_low_ovi_stays_validating():
    assert enap.ovi({"DQ": 50, "EV": 60, "CV": 70, "DV": 80, "LV": 90}) == 70.0
    p = copy.deepcopy(PILOT)
    p["cases"][0]["evidence"] = {"DQ": 40, "EV": 40, "CV": 40, "DV": 40, "LV": 40}
    c = _c(enap.run(p), "CASE-1")
    assert c["path"] == ["DISCOVERED", "VALIDATING"] and c["stopped_before"] == "QUALIFIED"


def test_pri_missing_information_is_neutral_not_negative():
    base = {k: 80 for k in enap.PRI_INPUTS}
    miss = dict(base, information_credibility=None)
    zero = dict(base, information_credibility=0)
    assert enap.pri(miss) > enap.pri(zero) and enap.pri(miss) == pytest.approx((80 * 6 + 50) / 7)


def test_esn_three_variants_not_binding():
    e = OUT["cases"][0]["ESN"]
    assert set(e["variants"]) == {"A", "B", "C"} and e["binding"] is False
    assert e["recommended"] == max(e["variants"], key=lambda k: e["variants"][k]["score"])


@pytest.mark.parametrize("fail,status", [(None, "PASS"), ("financing_ready", "CONDITIONAL_PASS"),
                                         ("execution_risk", "CONDITIONAL_PASS"), ("regulatory", "BLOCKED"),
                                         ("consents", "BLOCKED"), ("most_equilibrium", "BLOCKED")])
def test_aag_nine_checks(fail, status):
    checks = {c: True for c in enap.AAG_CHECKS}
    if fail:
        checks[fail] = False
    g = enap.aag(checks)
    assert g["status"] == status and set(g["checks"]) == set(enap.AAG_CHECKS)
    assert g["unmet_conditions"] == ([fail] if fail else [])


def test_aag_missing_check_raises():
    with pytest.raises(ValueError):
        enap.aag({"regulatory": True})


def test_eav_both_formulas():
    v = enap.eav({"realized": 400, "counterfactual": 120, "incremental_cost": 80, "activation_cost": 30,
                  "friction_cost": 20})
    assert v == {"EAV": 200.0, "EAV_activation": 230.0}


def test_dci_never_exceeds_eav_and_refuses_duplicates():
    cs = [{"participant": "A", "type": "SUPPLY", "MC": 1000, "EV": 1000, "R": 100, "E": 100},
          {"participant": "B", "type": "SUPPLY", "MC": 1000, "EV": 1000, "R": 100, "E": 100}]
    out = enap.dci(cs, 500)
    assert sum(c["CV"] for c in out) <= 500 and all(c["scaled"] for c in out)
    assert enap.dci(cs, -10)[0]["CV"] == 0
    with pytest.raises(ValueError):
        enap.dci(cs + [cs[0]], 5000)


def test_eai_blocking_outside_average():
    most = {d: 90 for d in enap.MOST_DIMS}
    assert enap.eai(most, {"missing_consent": False})["EAI"] == 90
    e = enap.eai(most, {"missing_consent": True})
    assert e["EAI"] == 0 and e["status"] == "BLOCKED"


def test_eae_draft_has_all_elements_and_is_not_sent():
    d = OUT["cases"][0]["drafts"]["M01"]
    for k in ("prepared_by", "why_contacted", "data_used", "verified", "assumptions", "expected_cooperation",
              "how_to_respond"):
        assert d[k]
    assert d["status"] == "DRAFT_NOT_SENT"


def test_etf_friction_ids_and_value():
    f = OUT["cases"][0]["ETF"][0]
    assert f["friction_id"].startswith("FRICTION-2027-") and f["worth_removing"] is True
    assert OUT["cases"][1]["ETF"][0]["worth_removing"] is False


def test_kpi():
    k = OUT["KPI"]
    assert k["ACR"] == 50.0 and k["EVR"] == 100.0 and k["EAV"] == 200000.0
    for name in ("OVI", "PRI", "EAE", "ENR", "SCR", "ACR", "EVR", "EAV"):
        assert k[name] is not None


def test_python_transitions_equal_db(pg_db):
    db = {(r["from_status"], r["to_status"]) for r in pg_db.execute("SELECT * FROM enap_transitions").fetchall()}
    assert db == enap.TRANSITIONS


# --- invariant 20: nic se neodesílá --------------------------------------------------------------------------
def test_inv20_no_send_function_and_no_network_imports():
    forbidden = {"smtplib", "httpx", "requests", "urllib", "http", "aiohttp", "socket", "email"}
    for name in ("enap.py", "enap_synthetic.py"):
        tree = ast.parse((ROOT / "clale_core" / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not {a.name.split(".")[0] for a in node.names} & forbidden
            if isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] not in forbidden
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert not any(w in node.name.lower() for w in ("send", "mail", "post", "notify", "dispatch"))


# --- invariant 16 ------------------------------------------------------------------------------------------
def test_inv16_case2_cannot_become_active(stored):
    con, ids = stored
    cid = ids["CASE-2"]
    _actor(con)
    _try(con, "UPDATE activation_cases SET status = 'ACTIVE' WHERE id = %s", (cid,), match="AAG = PASS")
    # i s AAG PASS: chybí souhlas nezbytného T02
    con.execute("""INSERT INTO activation_approvals (activation_case_id, approval_type, status, checks,
        methodology_version) VALUES (%s, 'AAG', 'PASS', %s, 'm')""",
                (cid, json.dumps({c: True for c in enap.AAG_CHECKS})))
    _try(con, "UPDATE activation_cases SET status = 'ACTIVE' WHERE id = %s", (cid,), match="consent")
    con.rollback()


def test_inv16_latest_aag_counts(stored):
    con, ids = stored
    cid = ids["CASE-2"]
    _actor(con)
    con.execute("UPDATE activation_participants SET consent_status = 'GRANTED', consent_reference = 'doc:c', "
                "participation_status = 'CONFIRMED' WHERE activation_case_id = %s", (cid,))
    for st, unmet in (("PASS", []), ("BLOCKED", ["regulatory"])):
        con.execute("""INSERT INTO activation_approvals (activation_case_id, approval_type, status, checks,
            unmet_conditions, methodology_version) VALUES (%s, 'AAG', %s, %s, %s, 'm')""",
                    (cid, st, json.dumps({c: True for c in enap.AAG_CHECKS}), unmet))
    _try(con, "UPDATE activation_cases SET status = 'ACTIVE' WHERE id = %s", (cid,), match="latest AAG is BLOCKED")
    con.execute("""INSERT INTO activation_approvals (activation_case_id, approval_type, status, checks,
        methodology_version) VALUES (%s, 'AAG', 'PASS', %s, 'm')""",
                (cid, json.dumps({c: True for c in enap.AAG_CHECKS})))
    con.execute("UPDATE activation_cases SET status = 'ACTIVE' WHERE id = %s", (cid,))
    con.rollback()


@pytest.mark.parametrize("frm,to", [("DISCOVERED", "ACTIVE"), ("DISCOVERED", "QUALIFIED"),
                                    ("DISCOVERED", "SETTLED"), ("DISCOVERED", "CLOSED")])
def test_inv16_illegal_transitions_refused(pg_db, frm, to):
    _actor(pg_db)
    cid = pg_db.execute("""INSERT INTO activation_cases (opportunity_id, case_name, methodology_version, synthetic)
        VALUES (gen_random_uuid(), 'x', 'm', TRUE) RETURNING id""").fetchone()["id"]
    _try(pg_db, "UPDATE activation_cases SET status = %s WHERE id = %s", (to, cid), match="not allowed")
    pg_db.rollback()


def test_case_must_start_discovered_and_needs_actor(pg_db):
    _try(pg_db, """INSERT INTO activation_cases (opportunity_id, case_name, methodology_version, synthetic)
        VALUES (gen_random_uuid(), 'x', 'm', TRUE)""", match="clale.actor")
    _actor(pg_db)
    _try(pg_db, """INSERT INTO activation_cases (opportunity_id, case_name, methodology_version, synthetic, status)
        VALUES (gen_random_uuid(), 'x', 'm', TRUE, 'ACTIVE')""", match="DISCOVERED")
    pg_db.rollback()


def test_contacted_needs_human_send_and_draft(pg_db):
    _actor(pg_db)
    cid = pg_db.execute("""INSERT INTO activation_cases (opportunity_id, case_name, methodology_version, synthetic,
        validation_score) VALUES (gen_random_uuid(), 'x', 'm', TRUE, 80) RETURNING id""").fetchone()["id"]
    for s in ("VALIDATING", "QUALIFIED", "MATCHING", "CONTACT_PENDING"):
        pg_db.execute("UPDATE activation_cases SET status = %s WHERE id = %s", (s, cid))
    pid = pg_db.execute("""INSERT INTO activation_participants (activation_case_id, entity_id, external_ref,
        economic_role, essential) VALUES (%s, gen_random_uuid(), 'P', 'm', TRUE) RETURNING id""",
                        (cid,)).fetchone()["id"]
    _try(pg_db, "UPDATE activation_cases SET status = 'CONTACTED' WHERE id = %s", (cid,), match="sent by a human")
    _try(pg_db, """INSERT INTO engagement_events (activation_case_id, participant_id, event_type, sent_by,
        communication_reference) VALUES (%s, %s, 'SENT_BY_HUMAN', 'Jan', 'doc:m1')""", (cid, pid),
         match="before a draft")
    _try(pg_db, """INSERT INTO engagement_events (activation_case_id, participant_id, event_type, draft)
        VALUES (%s, %s, 'DRAFT_PREPARED', '{"prepared_by": "x"}')""", (cid, pid), match="required communication")
    _try(pg_db, """INSERT INTO engagement_events (activation_case_id, participant_id, event_type)
        VALUES (%s, %s, 'SENT_BY_HUMAN')""", (cid, pid))
    pg_db.rollback()


def test_suspended_returns_only_to_previous_status(stored):
    con, ids = stored
    cid = ids["CASE-2"]
    _actor(con)
    con.execute("UPDATE activation_cases SET status = 'SUSPENDED' WHERE id = %s", (cid,))
    _try(con, "UPDATE activation_cases SET status = 'MATCHING' WHERE id = %s", (cid,), match="returns only to")
    con.execute("UPDATE activation_cases SET status = 'APPROVED' WHERE id = %s", (cid,))
    con.rollback()


def test_case_fields_immutable_and_history_append_only(stored):
    con, ids = stored
    _actor(con)
    _try(con, "UPDATE activation_cases SET case_name = 'y' WHERE id = %s", (ids["CASE-1"],), match="only status")
    _try(con, "UPDATE activation_cases SET validation_score = 1 WHERE id = %s", (ids["CASE-1"],),
         match="only while validating")
    for t in ("activation_case_history", "engagement_events", "activation_approvals", "contractual_records",
              "economic_outcomes", "outcome_contributions", "economic_activation_credits", "settlement_records",
              "activation_frictions", "activation_participant_history"):
        _try(con, f"DELETE FROM {t}")
        _try(con, f"TRUNCATE {t} CASCADE")
    _try(con, "DELETE FROM activation_cases")
    con.rollback()


# --- invarianty 17 a 18 -----------------------------------------------------------------------------------
def _contribution(con, ids):
    return con.execute("""SELECT x.* FROM outcome_contributions x WHERE x.activation_case_id = %s
        ORDER BY x.id LIMIT 1""", (ids["CASE-1"],)).fetchone()


CREDIT = """INSERT INTO economic_activation_credits (contribution_id, credit_type, credit_amount, credit_status,
    methodology_version) VALUES (%s, %s, %s, %s, 'm')"""


def test_inv17_no_credit_without_verified_outcome(stored):
    con, ids = stored
    _actor(con)
    cid = ids["CASE-2"]
    # případ 2 nikdy nebyl ACTIVE: výsledek ani nejde založit
    _try(con, """INSERT INTO economic_outcomes (activation_case_id, outcome_type, realized_value,
        counterfactual_value, incremental_cost, unit, valuation_method, methodology_version, verification_status)
        VALUES (%s, 'x', 10, 0, 0, 'EUR', 'm', 'm', 'PREDICTED')""", (cid,), match="not ACTIVE")
    con.rollback()


def test_inv17_predicted_outcome_gives_no_credit(pg_db):
    _actor(pg_db)
    ids = enap.store(pg_db, PILOT, OUT)
    cid = ids["CASE-1"]
    # nový případ dovedený do ACTIVE, výsledek jen PREDICTED
    p = copy.deepcopy(PILOT)
    p["cases"] = [dict(copy.deepcopy(PILOT["cases"][0]), key="CASE-X", settle=False)]
    p["cases"][0]["outcome"] = None
    out = enap.run(p)
    xid = enap.store(pg_db, p, out)["CASE-X"]
    _actor(pg_db)
    pid = pg_db.execute("SELECT id FROM activation_participants WHERE activation_case_id = %s LIMIT 1",
                        (xid,)).fetchone()["id"]
    oid = pg_db.execute("""INSERT INTO economic_outcomes (activation_case_id, outcome_type, realized_value,
        counterfactual_value, incremental_cost, unit, valuation_method, methodology_version, verification_status)
        VALUES (%s, 'x', 1000, 0, 0, 'EUR', 'm', 'm', 'PREDICTED') RETURNING id""", (xid,)).fetchone()["id"]
    kid = pg_db.execute("""INSERT INTO outcome_contributions (activation_case_id, economic_outcome_id, participant_id,
        contribution_type, marginal_contribution, evidenced_impact, responsibility_risk, evidence_quality,
        measured_contribution, evidence_reference, verification_status, methodology_version)
        VALUES (%s, %s, %s, 'SUPPLY', 10, 10, 50, 50, 10, 'doc:x', 'VERIFIED', 'm') RETURNING id""",
                        (xid, oid, pid)).fetchone()["id"]
    _try(pg_db, CREDIT, (kid, "EAC-P", 1, "PROVISIONAL"), match="not VERIFIED")
    assert cid != xid
    pg_db.rollback()


@pytest.mark.parametrize("ref", ["nfp:NFP-2027-0000ABCD-A", "NFP-2027-0000ABCD-A", "contact:email", "x", "",
                                 "doc:", "model:shapley"])
def test_inv17_contribution_evidence_only_allowed_format(stored, ref):
    con, ids = stored
    c = _contribution(con, ids)
    _try(con, """INSERT INTO outcome_contributions (activation_case_id, economic_outcome_id, participant_id,
        contribution_type, marginal_contribution, evidenced_impact, responsibility_risk, evidence_quality,
        measured_contribution, evidence_reference, verification_status, methodology_version)
        VALUES (%s, %s, %s, 'COORDINATION', 1, 1, 50, 50, 1, %s, 'VERIFIED', 'm')""",
         (c["activation_case_id"], c["economic_outcome_id"], c["participant_id"], ref))
    con.rollback()


def test_inv18_one_credit_per_type_and_sum_not_above_eav(stored):
    con, ids = stored
    c = _contribution(con, ids)
    _try(con, CREDIT, (c["id"], "EAC-P", 1, "PROVISIONAL"), match="duplicate key")
    _try(con, """INSERT INTO outcome_contributions (activation_case_id, economic_outcome_id, participant_id,
        contribution_type, marginal_contribution, evidenced_impact, responsibility_risk, evidence_quality,
        measured_contribution, evidence_reference, verification_status, methodology_version)
        VALUES (%s, %s, %s, 'COORDINATION', 1, 1, 50, 50, 100000, 'doc:x', 'VERIFIED', 'm')""",
         (c["activation_case_id"], c["economic_outcome_id"], c["participant_id"]), match="exceed EAV")
    _try(con, """INSERT INTO outcome_contributions (activation_case_id, economic_outcome_id, participant_id,
        contribution_type, marginal_contribution, evidenced_impact, responsibility_risk, evidence_quality,
        measured_contribution, evidence_reference, verification_status, methodology_version)
        VALUES (%s, %s, %s, %s, 1, 1, 50, 50, 1, 'doc:x', 'VERIFIED', 'm')""",
         (c["activation_case_id"], c["economic_outcome_id"], c["participant_id"], c["contribution_type"]),
         match="duplicate key")
    total = con.execute("""SELECT o.eav, sum(k.credit_amount) AS s FROM economic_activation_credits k
        JOIN outcome_contributions x ON x.id = k.contribution_id JOIN economic_outcomes o ON o.id = x.economic_outcome_id
        WHERE k.credit_type = 'EAC-V' GROUP BY o.eav""").fetchone()
    assert total["s"] <= total["eav"]
    con.rollback()


def test_inv18_credit_chain_p_then_v_then_s(stored):
    con, ids = stored
    _actor(con)
    c = _contribution(con, ids)
    # nový příspěvek bez kreditů: V bez P, S bez vypořádání, kredit nad příspěvek
    kid = con.execute("""INSERT INTO outcome_contributions (activation_case_id, economic_outcome_id, participant_id,
        contribution_type, marginal_contribution, evidenced_impact, responsibility_risk, evidence_quality,
        measured_contribution, evidence_reference, verification_status, methodology_version)
        VALUES (%s, %s, %s, 'COORDINATION', 100, 100, 50, 50, 100, 'doc:x', 'VERIFIED', 'm') RETURNING id""",
                      (c["activation_case_id"], c["economic_outcome_id"], c["participant_id"])).fetchone()["id"]
    _try(con, CREDIT, (kid, "EAC-V", 100, "VERIFIED"), match="needs an EAC-P")
    _try(con, CREDIT, (kid, "EAC-P", 101, "PROVISIONAL"), match="exceeds the measured")
    _try(con, CREDIT, (kid, "EAC-P", 100, "VERIFIED"))
    con.execute(CREDIT, (kid, "EAC-P", 100, "PROVISIONAL"))
    con.execute(CREDIT, (kid, "EAC-V", 100, "VERIFIED"))
    _try(con, CREDIT, (kid, "EAC-S", 100, "SETTLED"), match="completed settlement")
    con.rollback()


def test_inv18_unverified_contribution_gives_no_credit(stored):
    con, ids = stored
    c = _contribution(con, ids)
    kid = con.execute("""INSERT INTO outcome_contributions (activation_case_id, economic_outcome_id, participant_id,
        contribution_type, marginal_contribution, evidenced_impact, responsibility_risk, evidence_quality,
        measured_contribution, evidence_reference, verification_status, methodology_version)
        VALUES (%s, %s, %s, 'COORDINATION', 1, 1, 50, 50, 1, 'doc:x', 'UNVERIFIED', 'm') RETURNING id""",
                      (c["activation_case_id"], c["economic_outcome_id"], c["participant_id"])).fetchone()["id"]
    _try(con, CREDIT, (kid, "EAC-P", 1, "PROVISIONAL"), match="contribution is not VERIFIED")
    con.rollback()


def test_settlement_only_for_eac_v_and_has_no_amount(stored):
    con, ids = stored
    k = con.execute("SELECT id FROM economic_activation_credits WHERE credit_type = 'EAC-P' LIMIT 1").fetchone()
    _try(con, """INSERT INTO settlement_records (credit_id, settlement_type, settlement_reference, settlement_status)
        VALUES (%s, 'INTERNAL_RECORD', 'doc:s', 'PENDING')""", (k["id"],), match="only an EAC-V")
    cols = {r["column_name"] for r in con.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'settlement_records'")}
    assert not {"amount", "value", "settlement_amount"} & cols
    con.rollback()


# --- invariant 19 ------------------------------------------------------------------------------------------
def test_inv19_eac_p_never_exported_as_verified(stored):
    con, ids = stored
    rows = enap.eac_export(con, ids["CASE-1"])
    p = [r for r in rows if r["type"] == "EAC-P"]
    assert p and all(r["verified_amount"] is None and r["label"].startswith("PROVISIONAL") for r in p)
    assert all(r["verified_amount"] is not None for r in rows if r["type"] in ("EAC-V", "EAC-S"))
    rep = enap.report(OUT)
    for c in rep["cases"]:
        for x in c["credits"]:
            assert x["EAC-P"]["label"].startswith("PROVISIONAL")


# --- souběh ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("isolation", ["READ COMMITTED", "REPEATABLE READ", "SERIALIZABLE"])
def test_concurrent_consent_withdrawal_and_activation(pg_db, isolation):
    """Odvolání souhlasu souběžně s přechodem do ACTIVE: nikdy nevznikne ACTIVE bez platného souhlasu."""
    from test_v4_enoe import _race
    ids = enap.store(pg_db, PILOT, OUT)
    cid = ids["CASE-2"]
    _actor(pg_db)
    pg_db.execute("UPDATE activation_participants SET consent_status = 'GRANTED', consent_reference = 'doc:c', "
                  "participation_status = 'CONFIRMED' WHERE activation_case_id = %s", (cid,))
    pg_db.execute("""INSERT INTO activation_approvals (activation_case_id, approval_type, status, checks,
        methodology_version) VALUES (%s, 'AAG', 'PASS', %s, 'm')""",
                  (cid, json.dumps({c: True for c in enap.AAG_CHECKS})))
    pg_db.commit()
    pid = pg_db.execute("SELECT id FROM activation_participants WHERE activation_case_id = %s AND essential "
                        "ORDER BY id LIMIT 1", (cid,)).fetchone()["id"]
    act = ("UPDATE activation_cases SET status = 'ACTIVE' WHERE id = %s "
           "AND set_config('clale.actor', 'a', true) IS NOT NULL")
    wd = ("UPDATE activation_participants SET consent_status = 'WITHDRAWN' WHERE id = %s "
          "AND set_config('clale.actor', 'b', true) IS NOT NULL")
    _race(pg_db.info.dsn, isolation, wd, (pid,), act, (cid,))
    row = pg_db.execute("SELECT status FROM activation_cases WHERE id = %s", (cid,)).fetchone()
    cons = pg_db.execute("SELECT consent_status FROM activation_participants WHERE id = %s", (pid,)).fetchone()
    assert not (row["status"] == "ACTIVE" and cons["consent_status"] != "GRANTED")
