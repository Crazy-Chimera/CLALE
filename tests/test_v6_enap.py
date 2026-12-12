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
    con.execute("""INSERT INTO enap_approvals (activation_case_id, approval_type, status, checks,
        methodology_version) VALUES (%s, 'AAG', 'PASS', %s, 'm')""",
                (cid, json.dumps({c: True for c in enap.AAG_CHECKS})))
    _try(con, "UPDATE activation_cases SET status = 'ACTIVE' WHERE id = %s", (cid,), match="consent")
    con.rollback()


def test_inv16_latest_aag_counts(stored):
    con, ids = stored
    cid = ids["CASE-2"]
    _actor(con)
    con.execute("UPDATE enap_participants SET consent_status = 'GRANTED', consent_reference = 'doc:c', "
                "participation_status = 'CONFIRMED' WHERE activation_case_id = %s", (cid,))
    for st, unmet in (("PASS", []), ("BLOCKED", ["regulatory"])):
        con.execute("""INSERT INTO enap_approvals (activation_case_id, approval_type, status, checks,
            unmet_conditions, methodology_version) VALUES (%s, 'AAG', %s, %s, %s, 'm')""",
                    (cid, st, json.dumps({c: c not in unmet for c in enap.AAG_CHECKS}), unmet))
    _try(con, "UPDATE activation_cases SET status = 'ACTIVE' WHERE id = %s", (cid,), match="latest AAG is BLOCKED")
    con.execute("""INSERT INTO enap_approvals (activation_case_id, approval_type, status, checks,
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
    pid = pg_db.execute("""INSERT INTO enap_participants (activation_case_id, entity_id, external_ref,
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
    for t in ("activation_case_history", "engagement_events", "enap_approvals", "contractual_records",
              "economic_outcomes", "outcome_contributions", "enap_credits", "settlement_records",
              "activation_frictions", "enap_participant_history"):
        _try(con, f"DELETE FROM {t}")
        _try(con, f"TRUNCATE {t} CASCADE")
    _try(con, "DELETE FROM activation_cases")
    con.rollback()


# --- invarianty 17 a 18 -----------------------------------------------------------------------------------
def _contribution(con, ids):
    return con.execute("""SELECT x.* FROM outcome_contributions x WHERE x.activation_case_id = %s
        ORDER BY x.id LIMIT 1""", (ids["CASE-1"],)).fetchone()


CREDIT = """INSERT INTO enap_credits (contribution_id, credit_type, credit_amount, credit_status,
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
    pid = pg_db.execute("SELECT id FROM enap_participants WHERE activation_case_id = %s LIMIT 1",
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
    _actor(con)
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
    total = con.execute("""SELECT o.eav, sum(k.credit_amount) AS s FROM enap_credits k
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
    _actor(con)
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
    _actor(con)
    k = con.execute("SELECT id FROM enap_credits WHERE credit_type = 'EAC-P' LIMIT 1").fetchone()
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
    pg_db.execute("UPDATE enap_participants SET consent_status = 'GRANTED', consent_reference = 'doc:c', "
                  "participation_status = 'CONFIRMED' WHERE activation_case_id = %s", (cid,))
    pg_db.execute("""INSERT INTO enap_approvals (activation_case_id, approval_type, status, checks,
        methodology_version) VALUES (%s, 'AAG', 'PASS', %s, 'm')""",
                  (cid, json.dumps({c: True for c in enap.AAG_CHECKS})))
    pg_db.commit()
    pid = pg_db.execute("SELECT id FROM enap_participants WHERE activation_case_id = %s AND essential "
                        "ORDER BY id LIMIT 1", (cid,)).fetchone()["id"]
    act = ("UPDATE activation_cases SET status = 'ACTIVE' WHERE id = %s "
           "AND set_config('clale.actor', 'a', true) IS NOT NULL")
    wd = ("UPDATE enap_participants SET consent_status = 'WITHDRAWN' WHERE id = %s "
          "AND set_config('clale.actor', 'b', true) IS NOT NULL")
    _race(pg_db.info.dsn, isolation, wd, (pid,), act, (cid,))
    row = pg_db.execute("SELECT status FROM activation_cases WHERE id = %s", (cid,)).fetchone()
    cons = pg_db.execute("SELECT consent_status FROM enap_participants WHERE id = %s", (pid,)).fetchone()
    assert not (row["status"] == "ACTIVE" and cons["consent_status"] != "GRANTED")


# --- Kontrolor v6, kolo 1: blokující nálezy 1–7 a drobné ------------------------------------------------------
import threading  # noqa: E402

from clale_core import pg  # noqa: E402

AAG_ALL = {c: True for c in enap.AAG_CHECKS}


def _race_tx(dsn, isolation, first, second):
    """Dvě transakce: každá je seznam (sql, args). Obě zapíšou dřív, než kterákoli potvrdí. Vrací chyby."""
    c1, c2 = pg.connect(dsn), pg.connect(dsn)
    errors = []
    written, go = threading.Event(), threading.Event()
    try:
        for c in (c1, c2):
            c.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
            c.execute("SELECT 1")
        for sql, args in first:
            c1.execute(sql, args)

        def run2():
            try:
                for sql, args in second:
                    c2.execute(sql, args)
                written.set()
                go.wait(5)
                c2.commit()
            except psycopg.Error as e:
                errors.append(e)
                c2.rollback()

        t = threading.Thread(target=run2)
        t.start()
        written.wait(1)
        go.set()
        try:
            c1.commit()
        except psycopg.Error as e:
            errors.append(e)
            c1.rollback()
        t.join(30)
    finally:
        c1.close()
        c2.close()
    return errors


ACT = ("SELECT set_config('clale.actor', 'race test', true)", ())


def _case2_ready(con, cid):
    """CASE-2 (APPROVED): T02 dá souhlas a vznikne AAG PASS, takže přechod do ACTIVE je jinak povolený."""
    _actor(con)
    con.execute("UPDATE enap_participants SET consent_status = 'GRANTED', consent_reference = 'doc:c', "
                "participation_status = 'CONFIRMED' WHERE activation_case_id = %s", (cid,))
    con.execute("""INSERT INTO enap_approvals (activation_case_id, approval_type, status, checks,
        methodology_version) VALUES (%s, 'AAG', 'PASS', %s, 'm')""", (cid, json.dumps(AAG_ALL)))
    con.commit()


def test_k6_1_history_cannot_be_forged(stored):
    con, ids = stored
    _actor(con)
    for sql, args in (
            ("""INSERT INTO activation_case_history (activation_case_id, from_status, to_status, actor)
                VALUES (%s, 'SUSPENDED', 'ACTIVE', 'x')""", (ids["CASE-2"],)),
            ("""INSERT INTO enap_participant_history (participant_id, engagement_status, consent_status,
                participation_status, actor) SELECT id, 'INTERESTED', 'GRANTED', 'CONFIRMED', 'x'
                FROM enap_participants WHERE activation_case_id = %s LIMIT 1""", (ids["CASE-2"],))):
        _try(con, sql, args, match="maintained by triggers only")
    con.rollback()


def test_k6_1_suspended_returns_only_to_real_previous_status(stored):
    con, ids = stored
    cid = ids["CASE-2"]                       # APPROVED
    _actor(con)
    con.execute("UPDATE activation_cases SET status = 'SUSPENDED' WHERE id = %s", (cid,))
    _try(con, "UPDATE activation_cases SET status = 'ACTIVE' WHERE id = %s", (cid,), match="returns only to")
    con.execute("UPDATE activation_cases SET status = 'APPROVED' WHERE id = %s", (cid,))
    con.rollback()


@pytest.mark.parametrize("status,unmet,checks", [
    ("PASS", [], {c: False for c in enap.AAG_CHECKS}),
    ("PASS", [], dict(AAG_ALL, consents=False)),
    ("CONDITIONAL_PASS", ["evidence"], dict(AAG_ALL, regulatory=False, evidence=False)),
    ("BLOCKED", ["regulatory"], dict(AAG_ALL, regulatory=False, evidence=False)),
    ("PASS", [], dict(AAG_ALL, consents="yes"))])
def test_k6_2_aag_must_match_checks(stored, status, unmet, checks):
    con, ids = stored
    _actor(con)
    _try(con, """INSERT INTO enap_approvals (activation_case_id, approval_type, status, checks, unmet_conditions,
        methodology_version) VALUES (%s, 'AAG', %s, %s, %s, 'm')""",
         (ids["CASE-2"], status, json.dumps(checks), unmet), match="do not match the checks")
    con.rollback()


def test_k6_2_aag_python_and_db_agree(stored):
    con, ids = stored
    _actor(con)
    for checks in (AAG_ALL, dict(AAG_ALL, evidence=False), dict(AAG_ALL, consents=False, evidence=False)):
        g = enap.aag(checks)
        con.execute("""INSERT INTO enap_approvals (activation_case_id, approval_type, status, checks,
            unmet_conditions, methodology_version) VALUES (%s, 'AAG', %s, %s, %s, 'm')""",
                    (ids["CASE-2"], g["status"], json.dumps(g["checks"]), g["unmet_conditions"]))
    con.rollback()


ACTIVATE = ("UPDATE activation_cases SET status = 'ACTIVE' WHERE id = %s",)
NEW_ESSENTIAL = """INSERT INTO enap_participants (activation_case_id, entity_id, external_ref, economic_role, essential)
    VALUES (%s, gen_random_uuid(), 'M99', 'manufacturer', TRUE)"""
BLOCK_AAG = """INSERT INTO enap_approvals (activation_case_id, approval_type, status, checks, unmet_conditions,
    methodology_version) VALUES (%s, 'AAG', 'BLOCKED', %s, '{regulatory}', 'm')"""


def _bad_active(con, cid):
    """ACTIVE případ s podstatným účastníkem bez souhlasu, nebo s posledním AAG jiným než PASS."""
    r = con.execute("""SELECT status,
        EXISTS (SELECT 1 FROM enap_participants p WHERE p.activation_case_id = c.id AND p.essential
                AND (p.consent_status <> 'GRANTED' OR p.participation_status <> 'CONFIRMED')) AS no_consent,
        (SELECT status FROM enap_approvals a WHERE a.activation_case_id = c.id AND a.approval_type = 'AAG'
         ORDER BY seq DESC LIMIT 1) AS aag
        FROM activation_cases c WHERE id = %s""", (cid,)).fetchone()
    return r["status"] == "ACTIVE" and (r["no_consent"] or r["aag"] != "PASS"), r


@pytest.mark.parametrize("isolation", ["READ COMMITTED", "REPEATABLE READ", "SERIALIZABLE"])
@pytest.mark.parametrize("order", ["activate_first", "other_first"])
@pytest.mark.parametrize("other", ["participant", "aag_blocked"])
def test_k6_3_4_race_activation(pg_db, isolation, order, other):
    ids = enap.store(pg_db, PILOT, OUT)
    cid = ids["CASE-2"]
    _case2_ready(pg_db, cid)
    act = [ACT, (ACTIVATE[0], (cid,))]
    oth = [ACT, (NEW_ESSENTIAL, (cid,))] if other == "participant" else \
        [ACT, (BLOCK_AAG, (cid, json.dumps(dict(AAG_ALL, regulatory=False))))]
    first, second = (act, oth) if order == "activate_first" else (oth, act)
    errors = _race_tx(pg_db.info.dsn, isolation, first, second)
    pg_db.rollback()
    bad, r = _bad_active(pg_db, cid)
    # jediné sériové pořadí, kde ACTIVE s pozdějším BLOCKED vznikne oprávněně: aktivace potvrzená dřív,
    # nové hodnocení AAG až po ní (READ COMMITTED počká a zapíše se za aktivaci)
    later_assessment = other == "aag_blocked" and order == "activate_first" and not errors
    assert not bad or later_assessment, (r, errors)
    if later_assessment:
        assert isolation == "READ COMMITTED"
    if other == "participant":
        assert len(errors) == 1, errors      # účastník po aktivaci nebo aktivace s novým bez souhlasu: jedno selže


def _outcome(con, ids):
    return con.execute("SELECT id, eav FROM economic_outcomes WHERE activation_case_id = %s",
                       (ids["CASE-1"],)).fetchone()


CONTRIB = """INSERT INTO outcome_contributions (activation_case_id, economic_outcome_id, participant_id,
    contribution_type, marginal_contribution, evidenced_impact, responsibility_risk, evidence_quality,
    measured_contribution, evidence_reference, verification_status, methodology_version)
    SELECT %s, %s, id, 'COORDINATION', 1, 1, 50, 50, %s, 'doc:k6', 'VERIFIED', 'm'
    FROM enap_participants WHERE activation_case_id = %s AND external_ref = %s"""


@pytest.mark.parametrize("isolation", ["READ COMMITTED", "REPEATABLE READ", "SERIALIZABLE"])
def test_k6_5_race_contributions_over_eav(pg_db, isolation):
    ids = enap.store(pg_db, PILOT, OUT)
    cid = ids["CASE-1"]
    o = _outcome(pg_db, ids)
    used = pg_db.execute("SELECT sum(measured_contribution) s FROM outcome_contributions WHERE economic_outcome_id"
                         " = %s", (o["id"],)).fetchone()["s"]
    room = o["eav"] - used
    amount = room * 3 / 4                 # každý zvlášť se vejde, oba dohromady ne
    a = [ACT, (CONTRIB, (cid, o["id"], amount, cid, "M02"))]
    b = [ACT, (CONTRIB, (cid, o["id"], amount, cid, "M03"))]
    errors = _race_tx(pg_db.info.dsn, isolation, a, b)
    pg_db.rollback()
    assert len(errors) == 1, errors
    total = pg_db.execute("SELECT sum(measured_contribution) s FROM outcome_contributions WHERE "
                          "economic_outcome_id = %s", (o["id"],)).fetchone()["s"]
    assert total <= o["eav"]


@pytest.mark.parametrize("isolation", ["READ COMMITTED", "REPEATABLE READ", "SERIALIZABLE"])
def test_k6_5_race_credits_within_eav(pg_db, isolation):
    """Dva EAC-P kredity k novým příspěvkům: součet kreditů typu nikdy nepřekročí EAV."""
    ids = enap.store(pg_db, PILOT, OUT)
    cid = ids["CASE-1"]
    o = _outcome(pg_db, ids)
    used = pg_db.execute("SELECT sum(measured_contribution) s FROM outcome_contributions WHERE economic_outcome_id"
                         " = %s", (o["id"],)).fetchone()["s"]
    room = o["eav"] - used
    kids = []
    _actor(pg_db)
    for ref in ("M02", "M03"):
        kids.append(pg_db.execute(CONTRIB + " RETURNING id", (cid, o["id"], room / 2, cid, ref)).fetchone()["id"])
    pg_db.commit()
    credit = """INSERT INTO enap_credits (contribution_id, credit_type, credit_amount, credit_status,
        methodology_version) VALUES (%s, 'EAC-P', %s, 'PROVISIONAL', 'm')"""
    errors = _race_tx(pg_db.info.dsn, isolation, [ACT, (credit, (kids[0], room / 2))],
                      [ACT, (credit, (kids[1], room / 2))])
    pg_db.rollback()
    for t in ("EAC-P", "EAC-V", "EAC-S"):
        s = pg_db.execute("""SELECT COALESCE(sum(k.credit_amount), 0) s FROM enap_credits k
            JOIN outcome_contributions c ON c.id = k.contribution_id
            WHERE c.economic_outcome_id = %s AND k.credit_type = %s""", (o["id"], t)).fetchone()["s"]
        assert s <= o["eav"], (t, s, errors)


def _unverified_pilot(status="MEASURED"):
    p = copy.deepcopy(PILOT)
    case = next(c for c in p["cases"] if c["key"] == "CASE-1")
    case["outcome"]["verification_status"] = status
    return p


@pytest.mark.parametrize("status", ["MEASURED", "PREDICTED", "REJECTED", None])
def test_k6_6_unverified_outcome_gives_no_credits_in_python(status):
    p = _unverified_pilot(status)
    if status is None:
        del next(c for c in p["cases"] if c["key"] == "CASE-1")["outcome"]["verification_status"]
    r = _c(enap.run(p), "CASE-1")
    assert r["credits"] == [] and r["contributions"] == []
    assert r["stopped_before"] == "SETTLED" and "SETTLED" not in r["path"]


def test_k6_6_unverified_contribution_gives_no_credit_in_python():
    p = copy.deepcopy(PILOT)
    case = next(c for c in p["cases"] if c["key"] == "CASE-1")
    case["contributions"][0]["verification_status"] = "UNVERIFIED"
    r = _c(enap.run(p), "CASE-1")
    assert case["contributions"][0]["participant"] not in {x["participant"] for x in r["credits"]}


def test_k6_6_store_unverified_outcome(pg_db):
    p = _unverified_pilot()
    out = enap.run(p)
    ids = enap.store(pg_db, p, out)
    cid = ids["CASE-1"]
    row = pg_db.execute("SELECT status FROM activation_cases WHERE id = %s", (cid,)).fetchone()
    assert row["status"] == "VERIFYING"
    o = pg_db.execute("SELECT verification_status FROM economic_outcomes WHERE activation_case_id = %s",
                      (cid,)).fetchone()
    assert o["verification_status"] == "MEASURED"
    n = pg_db.execute("""SELECT count(*) n FROM enap_credits k JOIN outcome_contributions c
        ON c.id = k.contribution_id WHERE c.activation_case_id = %s""", (cid,)).fetchone()["n"]
    assert n == 0


def _sent(con, cid, actor, sent_by, ref):
    pid = con.execute("SELECT id FROM enap_participants WHERE activation_case_id = %s LIMIT 1",
                      (cid,)).fetchone()["id"]
    con.execute("SELECT set_config('clale.actor', %s, true)", (actor,))
    con.execute("""INSERT INTO engagement_events (activation_case_id, participant_id, event_type, sent_by,
        communication_reference) VALUES (%s, %s, 'SENT_BY_HUMAN', %s, %s)""", (cid, pid, sent_by, ref))


@pytest.mark.parametrize("actor,sent_by", [("clale-enap (SYNTHETIC pilot)", "clale-enap (SYNTHETIC pilot)"),
                                           ("ENAP automat", "ENAP automat"), ("bot", "bot"),
                                           ("Jana Novakova", "Petr Svoboda")])
def test_k6_7_sent_by_human_needs_the_human_actor(stored, actor, sent_by):
    con, ids = stored
    con.execute("SAVEPOINT s")
    with pytest.raises(psycopg.Error, match="recorded by the human"):
        _sent(con, ids["CASE-2"], actor, sent_by, "synthetic:msg-x")
    con.rollback()


def test_k6_7_synthetic_reference_only_in_synthetic_case(pg_db):
    _actor(pg_db)
    cid = pg_db.execute("""INSERT INTO activation_cases (opportunity_id, case_name, methodology_version, synthetic)
        VALUES (gen_random_uuid(), 'real', 'm', FALSE) RETURNING id""").fetchone()["id"]
    pid = pg_db.execute("""INSERT INTO enap_participants (activation_case_id, entity_id, external_ref, economic_role,
        essential) VALUES (%s, gen_random_uuid(), 'X1', 'manufacturer', TRUE) RETURNING id""", (cid,)).fetchone()["id"]
    draft = _c(OUT, "CASE-1")["drafts"]["M01"]
    pg_db.execute("""INSERT INTO engagement_events (activation_case_id, participant_id, event_type, draft)
        VALUES (%s, %s, 'DRAFT_PREPARED', %s)""", (cid, pid, json.dumps(draft)))
    pg_db.execute("SAVEPOINT s")
    with pytest.raises(psycopg.Error, match="synthetic reference"):
        _sent(pg_db, cid, "Jana Novakova", "Jana Novakova", "synthetic:msg-x1")
    pg_db.rollback()


def test_k6_7_store_records_sending_as_the_human(stored):
    con, ids = stored
    rows = con.execute("""SELECT DISTINCT sent_by FROM engagement_events WHERE event_type = 'SENT_BY_HUMAN'""").fetchall()
    assert rows and all(not any(w in r["sent_by"].lower() for w in ("clale", "enap", "bot", "automat", "system"))
                        for r in rows)


def test_k6_cli_without_store_has_audit_trail():
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert enap.main(["--pilot", str(ROOT / "data" / "SYNTHETIC" / "pilot_30.json")]) == 0
    rep = json.loads(buf.getvalue())
    for c in rep["cases"]:
        steps = [(a["from"], a["to"]) for a in c["audit"] if a["actor"]]
        assert steps == list(zip(c["path"], c["path"][1:]))
        assert all(a["reason"] for a in c["audit"])
    c2 = next(c for c in rep["cases"] if c["key"] == "CASE-2")
    assert c2["audit"][-1]["to"] == "ACTIVE" and c2["audit"][-1]["reason"].startswith("blocked")


def test_k6_minor_second_verified_outcome_refused(pg_db):
    p = _unverified_pilot()
    ids = enap.store(pg_db, p, enap.run(p))
    cid = ids["CASE-1"]
    _actor(pg_db)
    ins = """INSERT INTO economic_outcomes (activation_case_id, outcome_type, realized_value, counterfactual_value,
        incremental_cost, currency, unit, valuation_method, methodology_version, verification_status, verified_by,
        verification_reference, verified_at) VALUES (%s, 'ENERGY_SAVINGS', 10, 1, 1, 'EUR', 'EUR', 'm', 'm',
        'VERIFIED', 'V', 'doc:v', NOW())"""
    pg_db.execute(ins, (cid,))
    _try(pg_db, ins, (cid,), match="economic_outcomes_one_verified")
    pg_db.rollback()


def test_k6_minor_no_participant_added_in_disputed(pg_db):
    p = _unverified_pilot()
    ids = enap.store(pg_db, p, enap.run(p))
    cid = ids["CASE-1"]                      # VERIFYING
    _actor(pg_db)
    pg_db.execute("UPDATE activation_cases SET status = 'DISPUTED' WHERE id = %s", (cid,))
    _try(pg_db, NEW_ESSENTIAL, (cid,), match="before the case is ACTIVE")
    pg_db.rollback()


def test_k6_minor_verifier_does_not_contribute_to_own_verification():
    for c in PILOT["cases"]:
        o = c.get("outcome")
        if o:
            verifier = o["verified_by"].split()[0]
            assert verifier not in {x["participant"] for x in c["contributions"]}


# --- Kontrolor v6, kolo 2 -------------------------------------------------------------------------------------
def test_k6b_1_approval_order_and_time_set_by_server(stored):
    con, ids = stored
    cid = ids["CASE-2"]
    _case2_ready(con, cid)
    _actor(con)
    con.execute("""INSERT INTO enap_approvals (activation_case_id, approval_type, status, checks, methodology_version,
        seq, approved_at) VALUES (%s, 'AAG', 'PASS', %s, 'm', 1000000000000000, '2001-01-01')""",
                (cid, json.dumps(AAG_ALL)))
    con.execute(BLOCK_AAG, (cid, json.dumps(dict(AAG_ALL, regulatory=False))))
    row = con.execute("SELECT max(seq) m, min(approved_at) t FROM enap_approvals WHERE activation_case_id = %s",
                      (cid,)).fetchone()
    assert row["m"] < 1000000000000000 and row["t"].year > 2001
    _try(con, "UPDATE activation_cases SET status = 'ACTIVE' WHERE id = %s", (cid,), match="latest AAG is BLOCKED")
    con.rollback()


def test_k6b_1_event_time_set_by_server(stored):
    con, ids = stored
    _actor(con)
    pid = con.execute("SELECT id FROM enap_participants WHERE activation_case_id = %s LIMIT 1",
                      (ids["CASE-2"],)).fetchone()["id"]
    t = con.execute("""INSERT INTO engagement_events (activation_case_id, participant_id, event_type, draft,
        event_timestamp) VALUES (%s, %s, 'DRAFT_PREPARED', %s, '1999-01-01') RETURNING event_timestamp""",
                    (ids["CASE-2"], pid, json.dumps(_c(OUT, "CASE-1")["drafts"]["M01"]))).fetchone()
    assert t["event_timestamp"].year > 1999
    con.rollback()


def _real_case(con):
    """Nesyntetický případ s jedním podstatným účastníkem a konceptem zprávy."""
    _actor(con)
    cid = con.execute("""INSERT INTO activation_cases (opportunity_id, case_name, methodology_version, synthetic)
        VALUES (gen_random_uuid(), 'real', 'm', FALSE) RETURNING id""").fetchone()["id"]
    pid = con.execute("""INSERT INTO enap_participants (activation_case_id, entity_id, external_ref, economic_role,
        essential) VALUES (%s, gen_random_uuid(), 'X1', 'manufacturer', TRUE) RETURNING id""", (cid,)).fetchone()["id"]
    return cid, pid


@pytest.mark.parametrize("ref", ["synthetic:fake-consent", "SYNTHETIC:fake", " synthetic:x"])
def test_k6b_2_synthetic_consent_only_in_synthetic_case(pg_db, ref):
    cid, pid = _real_case(pg_db)
    _try(pg_db, """UPDATE enap_participants SET consent_status = 'GRANTED', consent_reference = %s WHERE id = %s""",
         (ref, pid), match="synthetic reference")
    pg_db.rollback()


@pytest.mark.parametrize("table,sql", [
    ("enap_approvals", """INSERT INTO enap_approvals (activation_case_id, approval_type, status, evidence_reference,
        methodology_version) VALUES (%(cid)s, 'VERIFICATION', 'APPROVED', 'synthetic:fake-audit', 'm')"""),
    ("contractual_records", """INSERT INTO contractual_records (activation_case_id, contract_type, parties, subject,
        document_reference, contract_status, jurisdiction) VALUES (%(cid)s, 'NDA', '{X1}', 's',
        'synthetic:fake-contract', 'DRAFT', 'CZ')""")])
def test_k6b_2_synthetic_refs_refused_in_real_case(pg_db, table, sql):
    cid, _ = _real_case(pg_db)
    _try(pg_db, sql, {"cid": cid}, match="synthetic reference")
    pg_db.rollback()


def test_k6b_2_store_still_works_for_synthetic_cases(stored):
    con, ids = stored
    n = con.execute("SELECT count(*) n FROM enap_participants WHERE consent_reference LIKE 'synthetic:%'").fetchone()
    assert n["n"] > 0


def test_k6b_d1_later_refused_verification_blocks_eac_v(pg_db):
    p = copy.deepcopy(PILOT)
    case = next(c for c in p["cases"] if c["key"] == "CASE-1")
    case["settle"] = False
    out = enap.run(p)
    ids = enap.store(pg_db, p, out)
    cid = ids["CASE-1"]
    _actor(pg_db)
    pg_db.execute("""INSERT INTO enap_approvals (activation_case_id, approval_type, status, evidence_reference,
        methodology_version) VALUES (%s, 'VERIFICATION', 'REFUSED', 'doc:refused', 'm')""", (cid,))
    # nový příspěvek a jeho EAC-P projdou, EAC-V po pozdějším REFUSED ne
    o = _outcome(pg_db, ids)
    used = pg_db.execute("SELECT sum(measured_contribution) s FROM outcome_contributions WHERE economic_outcome_id"
                         " = %s", (o["id"],)).fetchone()["s"]
    new = pg_db.execute(CONTRIB + " RETURNING id", (cid, o["id"], (o["eav"] - used) / 2, cid, "M02")).fetchone()["id"]
    pg_db.execute("""INSERT INTO enap_credits (contribution_id, credit_type, credit_amount, credit_status,
        methodology_version) VALUES (%s, 'EAC-P', 1, 'PROVISIONAL', 'm')""", (new,))
    _try(pg_db, """INSERT INTO enap_credits (contribution_id, credit_type, credit_amount, credit_status,
        methodology_version) VALUES (%s, 'EAC-V', 1, 'VERIFIED', 'm')""", (new,), match="latest VERIFICATION")
    pg_db.rollback()


def test_k6b_d2_no_credit_for_declined_participant(stored):
    con, ids = stored
    cid = ids["CASE-1"]
    o = _outcome(con, ids)
    used = con.execute("SELECT sum(measured_contribution) s FROM outcome_contributions WHERE economic_outcome_id"
                       " = %s", (o["id"],)).fetchone()["s"]
    _actor(con)
    con.execute("UPDATE enap_participants SET participation_status = 'DECLINED' WHERE activation_case_id = %s "
                "AND external_ref = 'M02'", (cid,))
    new = con.execute(CONTRIB + " RETURNING id", (cid, o["id"], (o["eav"] - used) / 2, cid, "M02")).fetchone()["id"]
    _try(con, """INSERT INTO enap_credits (contribution_id, credit_type, credit_amount, credit_status,
        methodology_version) VALUES (%s, 'EAC-P', 1, 'PROVISIONAL', 'm')""", (new,), match="confirmed participation")
    con.rollback()


def test_k6b_d2_verified_outcome_type_case_insensitive(pg_db):
    p = _unverified_pilot()
    ids = enap.store(pg_db, p, enap.run(p))
    cid = ids["CASE-1"]
    _actor(pg_db)
    ins = """INSERT INTO economic_outcomes (activation_case_id, outcome_type, realized_value, counterfactual_value,
        incremental_cost, currency, unit, valuation_method, methodology_version, verification_status, verified_by,
        verification_reference, verified_at) VALUES (%s, %s, 10, 1, 1, 'EUR', 'EUR', 'm', 'm',
        'VERIFIED', 'V', 'doc:v', NOW())"""
    pg_db.execute(ins, (cid, "savings"))
    _try(pg_db, ins, (cid, " Savings"), match="economic_outcomes_one_verified")
    pg_db.rollback()


def test_k6b_d4_response_needs_a_sent_message(pg_db):
    cid, pid = _real_case(pg_db)
    _try(pg_db, """INSERT INTO engagement_events (activation_case_id, participant_id, event_type, response_status,
        communication_reference) VALUES (%s, %s, 'RESPONSE_RECORDED', 'INTERESTED', 'doc:reply')""", (cid, pid),
         match="needs a message sent by a human")
    pg_db.rollback()


# --- Kontrolor v6, kolo 3 (N1–N5) a revize PR 7 ---------------------------------------------------------------
def test_k6c_n1_setval_cannot_reorder_aag(stored):
    con, ids = stored
    cid = ids["CASE-2"]
    _case2_ready(con, cid)
    _actor(con)
    con.execute("SELECT setval(pg_get_serial_sequence('enap_approvals', 'seq'), 1000000)")
    con.execute("""INSERT INTO enap_approvals (activation_case_id, approval_type, status, checks, methodology_version)
        VALUES (%s, 'AAG', 'PASS', %s, 'm')""", (cid, json.dumps(AAG_ALL)))
    con.execute("SELECT setval(pg_get_serial_sequence('enap_approvals', 'seq'), 10)")
    con.execute(BLOCK_AAG, (cid, json.dumps(dict(AAG_ALL, regulatory=False))))
    _try(con, "UPDATE activation_cases SET status = 'ACTIVE' WHERE id = %s", (cid,), match="latest AAG is BLOCKED")
    con.rollback()


@pytest.mark.parametrize("variant", ["savings\t", "savings ", "Savings.", "sav ings", "SAVINGS"])
def test_k6c_n2_outcome_type_normalised(pg_db, variant):
    p = _unverified_pilot()
    ids = enap.store(pg_db, p, enap.run(p))
    cid = ids["CASE-1"]
    _actor(pg_db)
    ins = """INSERT INTO economic_outcomes (activation_case_id, outcome_type, realized_value, counterfactual_value,
        incremental_cost, currency, unit, valuation_method, methodology_version, verification_status, verified_by,
        verification_reference, verified_at) VALUES (%s, %s, 10, 1, 1, 'EUR', 'EUR', 'm', 'm',
        'VERIFIED', 'V', 'doc:v', NOW())"""
    pg_db.execute(ins, (cid, "savings"))
    _try(pg_db, ins, (cid, variant), match="economic_outcomes_one_verified")
    pg_db.rollback()


def test_k6c_n3_later_failed_settlement_blocks_eac_s(stored):
    con, ids = stored
    cid = ids["CASE-1"]
    o = _outcome(con, ids)
    used = con.execute("SELECT sum(measured_contribution) s FROM outcome_contributions WHERE economic_outcome_id"
                       " = %s", (o["id"],)).fetchone()["s"]
    _actor(con)
    kid = con.execute(CONTRIB + " RETURNING id", (cid, o["id"], (o["eav"] - used) / 2, cid, "M02")).fetchone()["id"]
    ins = """INSERT INTO enap_credits (contribution_id, credit_type, credit_amount, credit_status, methodology_version)
        VALUES (%s, %s, 1, %s, 'm') RETURNING id"""
    con.execute(ins, (kid, "EAC-P", "PROVISIONAL"))
    v = con.execute(ins, (kid, "EAC-V", "VERIFIED")).fetchone()["id"]
    for st in ("COMPLETED", "FAILED"):
        con.execute("""INSERT INTO settlement_records (credit_id, settlement_type, settlement_reference,
            settlement_status, settled_at) VALUES (%s, 'INTERNAL_RECORD', 'doc:s', %s, NOW())""", (v, st))
    _try(con, ins, (kid, "EAC-S", "SETTLED"), match="completed settlement")
    con.rollback()


def test_k6c_n4_audit_times_set_by_server(stored):
    con, ids = stored
    cid = ids["CASE-1"]
    o = _outcome(con, ids)
    used = con.execute("SELECT sum(measured_contribution) s FROM outcome_contributions WHERE economic_outcome_id"
                       " = %s", (o["id"],)).fetchone()["s"]
    _actor(con)
    kid = con.execute(CONTRIB + " RETURNING id, recorded_at",
                      (cid, o["id"], (o["eav"] - used) / 2, cid, "M02")).fetchone()
    k = con.execute("""INSERT INTO enap_credits (contribution_id, credit_type, credit_amount, credit_status,
        methodology_version, issued_at) VALUES (%s, 'EAC-P', 1, 'PROVISIONAL', 'm', '1999-01-01')
        RETURNING issued_at""", (kid["id"],)).fetchone()
    f = con.execute("""INSERT INTO activation_frictions (friction_code, activation_case_id, friction_type,
        friction_cost, removal_cost, currency, status, recorded_at) SELECT 'FRICTION-2027-0000BEEF', %s,
        friction_type, 1, 1, 'EUR', status, '1999-01-01' FROM activation_frictions WHERE activation_case_id = %s
        LIMIT 1 RETURNING recorded_at""", (cid, cid)).fetchone()
    assert k["issued_at"].year > 1999 and f["recorded_at"].year > 1999
    con.rollback()


@pytest.mark.parametrize("sql", [
    """INSERT INTO enap_approvals (activation_case_id, approval_type, status, evidence_reference,
        methodology_version) VALUES (%(cid)s, 'VERIFICATION', 'APPROVED', 'doc:v', 'm')""",
    """INSERT INTO contractual_records (activation_case_id, contract_type, parties, subject,
        document_reference, contract_status, jurisdiction) VALUES (%(cid)s, 'NDA', '{X1}', 's', 'doc:c', 'DRAFT', 'CZ')"""])
def test_k6c_n5_writes_need_an_actor(stored, sql):
    con, ids = stored
    con.execute("SELECT set_config('clale.actor', '', true)")
    _try(con, sql, {"cid": ids["CASE-1"]}, match="clale.actor")
    con.rollback()


def test_pr7_evr_counts_only_verified_outcomes():
    r = enap.run(_unverified_pilot())
    assert r["KPI"]["EVR"] == 0.0
    assert enap.run(PILOT)["KPI"]["EVR"] > 0


def test_pr7_store_only_engagement_with_evidence(pg_db):
    p = copy.deepcopy(PILOT)
    case = next(c for c in p["cases"] if c["key"] == "CASE-1")
    case["engagement"][1]["sent_by_human"] = None           # tomu nikdo nic neposlal
    case["engagement"][2]["response_reference"] = None      # odpověď bez odkazu
    out = enap.run(p)
    ids = enap.store(pg_db, p, out)
    cid = ids["CASE-1"]
    n = pg_db.execute("""SELECT event_type, count(*) n FROM engagement_events WHERE activation_case_id = %s
        GROUP BY event_type""", (cid,)).fetchall()
    counts = {r["event_type"]: r["n"] for r in n}
    k = len(case["engagement"])
    assert counts["SENT_BY_HUMAN"] == k - 1 and counts["RESPONSE_RECORDED"] == k - 2
    assert pg_db.execute("SELECT status FROM activation_cases WHERE id = %s", (cid,)).fetchone()["status"] == "CLOSED"
