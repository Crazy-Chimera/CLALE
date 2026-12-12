"""Autor testů, T-001 v3 (RHE 1.1 nad PostgreSQL): invarianty 1–9 a přijímací kritéria."""
import ast
import json
import subprocess
import sys
import uuid
from pathlib import Path

import psycopg
import pytest

from clale_core import ciod, normalize, rhe

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "SYNTHETIC"
WORLD = ciod.load_world(str(DATA))


@pytest.fixture
def ran(pg_db):
    return pg_db, ciod.run(pg_db, WORLD)


def _one(con, sql, params=()):
    return con.execute(sql, params).fetchone()


# --- normalizace (bod 3) ----------------------------------------------------------------------
@pytest.mark.parametrize("ico,ok", [("00006947", True), ("00006948", False), ("0000694", False), ("abcdefgh", False),
                                    (None, False)])
def test_ico_checksum(ico, ok):
    assert normalize.ico_valid(ico) is ok


@pytest.mark.parametrize("lei,ok", [("5493001KJTIIGC8Y1R12", True), ("5493001KJTIIGC8Y1R13", False),
                                    ("5493001kjtiigc8y1r12", False), ("5493001KJTIIGC8Y1R1", False)])
def test_lei_checksum(lei, ok):
    assert normalize.lei_valid(lei) is ok


@pytest.mark.parametrize("vat,ok", [("CZ00006947", True), ("CZ00006948", False), ("SK00006947", False),
                                    ("CZ1234567890", True), ("CZ123", False)])
def test_cz_vat(vat, ok):
    assert normalize.cz_vat_valid(vat) is ok


def test_synthetic_ids_valid_and_marked():
    for e in WORLD["entities"]:
        assert normalize.ico_valid(e["ico"]) and normalize.cz_vat_valid(e["vat"]), e["key"]
        assert e["lei"] is None or normalize.lei_valid(e["lei"]), e["key"]
        assert e["name"].startswith("SYNTHETIC")
    assert WORLD["source"]["license_status"] == "SYNTHETIC"


def test_invalid_identifier_is_rejected_not_used_for_merge(pg_db):
    world = json.loads(json.dumps(WORLD))
    b = next(e for e in world["entities"] if e["key"] == "B005")
    world["entities"].append({**b, "key": "B099", "ico": b["ico"][:7] + str((int(b["ico"][7]) + 1) % 10),
                              "lei": None, "vat": None, "name": "SYNTHETIC Jina 099 s.r.o.", "domain": "x.example",
                              "address": "Jinde 9"})
    world["buyer_signals"]["B099"] = world["buyer_signals"]["B005"]
    ciod.run(pg_db, world)
    row = _one(pg_db, "SELECT verification_status FROM entity_identifiers WHERE identifier_value = %s",
               (world["entities"][-1]["ico"],))
    assert row["verification_status"] == "REJECTED"


# --- invariant 1: source_records nejde přepsat ani smazat ---------------------------------
@pytest.mark.parametrize("sql", ["UPDATE source_records SET record_type = 'x' WHERE id = %s",
                                 "DELETE FROM source_records WHERE id = %s"])
def test_inv1_source_records_append_only(ran, sql):
    con, _ = ran
    rid = _one(con, "SELECT id FROM source_records LIMIT 1")["id"]
    with pytest.raises(psycopg.Error, match="append-only"):
        con.execute(sql, (rid,))
    con.rollback()


def test_inv1_truncate_refused(ran):
    con, _ = ran
    with pytest.raises(psycopg.Error, match="append-only"):
        con.execute("TRUNCATE source_records CASCADE")
    con.rollback()


def test_inv1_raw_record_kept_unchanged(ran):
    con, _ = ran
    raw = _one(con, "SELECT raw_data FROM source_records WHERE external_id = 'B001'")["raw_data"]
    assert raw["raw_record"] == next(e for e in WORLD["entities"] if e["key"] == "B001")


# --- invariant 2: konfliktní identifikátor nikdy nesloučí -----------------------------------
def test_inv2_conflict_never_merges(ran):
    con, rep = ran
    audit = {(r["a"], r["b"]): r for r in rep["entity_resolution_audit"]}
    assert audit[("B003", "B033")]["decision"] == "BLOCKED"
    assert {audit[("B001", "B031")]["decision"], audit[("B002", "B032")]["decision"]} == {"AUTO_MERGE"}
    ents = {r["legal_name"] for r in con.execute("SELECT legal_name FROM entities")}
    b3 = next(e for e in WORLD["entities"] if e["key"] == "B003")["name"]
    assert sum(1 for r in con.execute("SELECT 1 FROM entities WHERE legal_name = %s", (b3,))) == 2
    assert len(ents) == 31 + 12 - 1  # B003 a B033 mají stejný název, ale jsou 2 subjekty


# --- invariant 3: predikce nikdy VERIFIED, CONFIRMED jen s důkazem ---------------------------
def test_inv3_prediction_never_verified(ran):
    con, _ = ran
    dp = _one(con, "SELECT * FROM demand_predictions LIMIT 1")
    for status in ("VERIFIED", "CONFIRMED", "PARTIALLY_VERIFIED"):
        with pytest.raises(psycopg.Error):
            con.execute("""INSERT INTO demand_predictions (entity_id, evidence_ids, model_version, riec_status)
                VALUES (%s, %s, 't', %s)""", (dp["entity_id"], dp["evidence_ids"], status))
        con.rollback()


@pytest.mark.parametrize("ev", ["none", "other_entity", "missing"])
def test_inv3_prediction_needs_own_evidence(ran, ev):
    con, _ = ran
    dp = _one(con, "SELECT * FROM demand_predictions LIMIT 1")
    other = _one(con, "SELECT id FROM evidence_records WHERE entity_id <> %s LIMIT 1", (dp["entity_id"],))["id"]
    ids = {"none": [], "other_entity": [other], "missing": [uuid.uuid4()]}[ev]
    with pytest.raises(psycopg.Error):
        con.execute("INSERT INTO demand_predictions (entity_id, evidence_ids, model_version) VALUES (%s, %s, 't')",
                    (dp["entity_id"], ids))
    con.rollback()


def _exposure(con, status, evidence_ids):
    row = _one(con, "SELECT entity_id, rule_id FROM entity_regulatory_exposure LIMIT 1")
    con.execute("""INSERT INTO entity_regulatory_exposure (entity_id, rule_id, regulatory_status, evidence_ids)
        VALUES (%s, %s, %s, %s)""", (row["entity_id"], row["rule_id"], status, evidence_ids))
    return row


def test_inv3_confirmed_without_scope_evidence_refused(ran):
    con, _ = ran
    row = _one(con, "SELECT entity_id FROM entity_regulatory_exposure LIMIT 1")
    own = [r["id"] for r in con.execute("SELECT id FROM evidence_records WHERE entity_id = %s "
                                        "AND evidence_type <> 'regulation_scope'", (row["entity_id"],))]
    for ids in ([], own, None):
        with pytest.raises(psycopg.Error, match="evidence"):
            _exposure(con, "CONFIRMED", ids)
        con.rollback()


def test_inv3_confirmed_with_scope_of_other_regulation_or_entity_refused(ran):
    con, _ = ran
    scope = _one(con, """SELECT e.id, e.entity_id, x.rule_id FROM evidence_records e
        JOIN entity_regulatory_exposure x ON x.entity_id = e.entity_id
        WHERE e.evidence_type = 'regulation_scope' LIMIT 1""")
    assert scope, "syntetická data obsahují aspoň jeden CONFIRMED"
    other_rule = _one(con, "SELECT id FROM regulatory_rules WHERE id <> %s LIMIT 1", (scope["rule_id"],))["id"]
    with pytest.raises(psycopg.Error, match="evidence"):
        con.execute("""INSERT INTO entity_regulatory_exposure (entity_id, rule_id, regulatory_status, evidence_ids)
            VALUES (%s, %s, 'CONFIRMED', %s)""", (scope["entity_id"], other_rule, [scope["id"]]))
    con.rollback()
    other_ent = _one(con, "SELECT id FROM entities WHERE id <> %s LIMIT 1", (scope["entity_id"],))["id"]
    with pytest.raises(psycopg.Error, match="evidence"):
        con.execute("""INSERT INTO entity_regulatory_exposure (entity_id, rule_id, regulatory_status, evidence_ids)
            VALUES (%s, %s, 'CONFIRMED', %s)""", (other_ent, scope["rule_id"], [scope["id"]]))
    con.rollback()


def test_inv3_pipeline_confirmed_only_from_rs4_rs5(ran):
    con, rep = ran
    statuses = {r["Regulatorní stav"] for r in rep["opportunity_reports"]}
    assert "CONFIRMED" in statuses and statuses <= {"UNKNOWN", "POSSIBLE", "LIKELY", "CONFIRMED"}
    assert rhe.REGULATORY_STATUS["RS3"] == "LIKELY"


# --- invariant 4: BLOCKED nikdy v P1–P5 --------------------------------------------------------
def test_inv4_blocked_never_in_band(ran):
    con, rep = ran
    bad = _one(con, """SELECT count(*) c FROM opportunities
        WHERE (equilibrium_status = 'BLOCKED') <> (priority_band = 'BLOCKED')""")["c"]
    assert bad == 0
    radar = rep["company_opportunity_radar"]
    blocked = [r for r in radar if r["band"] == "BLOCKED"]
    assert blocked and all(r["equilibrium"] == "BLOCKED" for r in blocked)
    assert [r["band"] == "BLOCKED" for r in radar] == sorted(r["band"] == "BLOCKED" for r in radar)


def test_inv4_major_data_conflict_blocks():
    gate = rhe.most_gate({c: True for c in rhe.MOST_CHECKS})
    assert rhe.equilibrium_status(gate, major_data_conflict=True) == "BLOCKED"
    assert rhe.priority_band(99.0, blocked=True) == "BLOCKED"


def test_inv4_db_refuses_blocked_with_band_and_wrong_band(ran):
    con, _ = ran
    o = _one(con, "SELECT * FROM opportunities WHERE priority_band <> 'BLOCKED' LIMIT 1")
    for eq, band, ap in (("BLOCKED", "P1", 90), ("PASS", "P1", 40), ("PASS", "BLOCKED", 40)):
        with pytest.raises(psycopg.Error):
            con.execute("""INSERT INTO opportunities (title, primary_entity_id, opportunity_priority_score, confidence,
                equilibrium_status, activation_priority, priority_band) VALUES ('x', %s, 95, 95, %s, %s, %s)""",
                        (o["primary_entity_id"], eq, ap, band))
        con.rollback()


# --- invariant 5: bez potvrzení dodavatele nikdy C2 -------------------------------------------
def test_inv5_c2_needs_supplier_confirmation(ran):
    con, _ = ran
    assert _one(con, """SELECT count(*) c FROM supplier_capacity_assertions
        WHERE capacity_class = 'C2' AND NOT confirmed_by_supplier""")["c"] == 0
    row = _one(con, "SELECT supplier_entity_id, product_id FROM supplier_capacity_assertions LIMIT 1")
    with pytest.raises(psycopg.Error):
        con.execute("""INSERT INTO supplier_capacity_assertions (supplier_entity_id, product_id, capacity_class,
            confirmed_by_supplier) VALUES (%s, %s, 'C2', FALSE)""", (row["supplier_entity_id"], row["product_id"]))
    con.rollback()
    assert rhe.egi(10, [("C1", 50), ("C0", 50)]) == 100


# --- invariant 6: report vede ke konkrétnímu source_record -----------------------------------
def test_inv6_report_traces_to_source_records(ran):
    con, rep = ran
    ids = {str(r["id"]) for r in con.execute("SELECT id FROM source_records")}
    for r in rep["opportunity_reports"]:
        kinds = {d["record_type"] for d in r["Důkazy"]}
        assert {"company_record", "opportunity_signals"} <= kinds, r["Identifikátor"]
        assert all(d["source_record_id"] in ids for d in r["Důkazy"])
    assert _one(con, "SELECT count(*) c FROM evidence_records WHERE source_record_id IS NULL")["c"] == 0


def test_inv6_evidence_without_source_record_refused(ran):
    con, _ = ran
    with pytest.raises(psycopg.Error):
        con.execute("""INSERT INTO evidence_records (evidence_type, claim, verification_status)
            VALUES ('x', 'y', 'UNVERIFIED')""")
    con.rollback()


# --- invariant 7: rozsahy, váhy, AP ≤ EOS, příklad z oddílu IX --------------------------------
def test_inv7_example_from_section_ix():
    assert rhe.activation_priority(88, 80) == pytest.approx(70.4)
    assert rhe.priority_band(70.4, False) == "P2"


@pytest.mark.parametrize("ap,band", [(100, "P1"), (85, "P1"), (84.99, "P2"), (70, "P2"), (69.99, "P3"), (50, "P3"),
                                     (49.99, "P4"), (30, "P4"), (29.99, "P5"), (0, "P5")])
def test_inv7_band_edges(ap, band):
    assert rhe.priority_band(ap, False) == band


def test_inv7_weights_and_ranges(ran):
    _, rep = ran
    assert sum(rhe.EOS_W.values()) == pytest.approx(1.0)
    for r in rep["company_opportunity_radar"]:
        for k in ("EOS", "OPC", "AP", "FDI", "EPI", "RIS", "EGI", "SNS", "PFS", "SCS"):
            assert 0 <= r[k] <= 100, (k, r)
        assert r["AP"] <= r["EOS"]


@pytest.mark.parametrize("eos,opc", [(101, 50), (50, -1), (float("nan"), 50), (50, float("inf"))])
def test_inv7_ap_rejects_bad_input(eos, opc):
    with pytest.raises(ValueError):
        rhe.activation_priority(eos, opc)


def test_inv7_db_refuses_ap_above_eos(ran):
    con, _ = ran
    o = _one(con, "SELECT primary_entity_id FROM opportunities LIMIT 1")
    with pytest.raises(psycopg.Error):
        con.execute("""INSERT INTO opportunities (title, primary_entity_id, opportunity_priority_score, confidence,
            equilibrium_status, activation_priority, priority_band) VALUES ('x', %s, 40, 95, 'PASS', 60, 'P3')""",
                    (o["primary_entity_id"],))
    con.rollback()


# --- invariant 8: determinismus ----------------------------------------------------------------
def test_inv8_deterministic_two_databases(pg_db, pg_db2):
    a = json.dumps(ciod.run(pg_db, WORLD), sort_keys=True, default=str)
    b = json.dumps(ciod.run(pg_db2, WORLD), sort_keys=True, default=str)
    assert a == b


def test_inv8_rerun_same_db_no_duplicates(ran):
    con, rep = ran
    n = _one(con, "SELECT count(*) c FROM source_records")["c"]
    again = ciod.run(con, WORLD)
    assert _one(con, "SELECT count(*) c FROM source_records")["c"] == n
    assert json.dumps(again, sort_keys=True, default=str) == json.dumps(rep, sort_keys=True, default=str)


# --- invariant 9: žádná síť ------------------------------------------------------------------
FORBIDDEN = {"smtplib", "httpx", "requests", "urllib", "http", "aiohttp", "socket"}


def test_inv9_no_network_imports():
    for p in (ROOT / "clale_core").glob("*.py"):
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else (
                [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            assert not any(n.split(".")[0] in FORBIDDEN for n in names), (p.name, names)


def test_inv9_cli_only_unix_socket(tmp_path, pg_db):
    """CLI v samostatném procesu: povolený je jen unixový socket k lokálnímu PostgreSQL."""
    dbname = pg_db.info.dbname
    code = (
        "import sys, socket\n"
        "def hook(ev, args):\n"
        "    if ev == 'socket.connect' and args[0].family != socket.AF_UNIX:\n"
        "        raise SystemExit('NETWORK ' + repr(args[1]))\n"
        "    if ev in ('socket.getaddrinfo', 'socket.gethostbyname', 'socket.sendto'):\n"
        "        raise SystemExit('NETWORK ' + ev)\n"
        "sys.addaudithook(hook)\n"
        "from clale_core import ciod\n"
        f"ciod.main(['--input', r'{DATA}', '--out', r'{tmp_path / 'r'}', '--dsn', "
        f"'host=/tmp/pg port=5433 user=postgres dbname={dbname}'])\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (tmp_path / "r" / "company_opportunity_radar.csv").exists()


# --- přijetí: CLI, reporty, radar podle AP -----------------------------------------------------
def test_acceptance_cli_reports(tmp_path, pg_db):
    ciod.main(["--input", str(DATA), "--out", str(tmp_path / "rep"), "--dsn",
               f"host=/tmp/pg port=5433 user=postgres dbname={pg_db.info.dbname}"])
    md = sorted((tmp_path / "rep" / "opportunities").glob("*.md"))
    js = sorted((tmp_path / "rep" / "opportunities").glob("*.json"))
    assert len(md) == len(js) == 31
    rep = json.loads(js[0].read_text(encoding="utf-8"))
    for field in ("Identifikátor", "Podnik", "Identifikace", "Region", "Sektor", "Regulatorní oblast",
                  "Regulatorní stav", "Ekonomická potřeba", "Předpokládaný horizont", "Pravděpodobnost potřeby",
                  "Odhad investice", "Doporučená technologie", "Potenciální dodavatelé", "Doložená kapacita", "EOS",
                  "OPC", "AP", "MOST EQUILIBRIUM", "Doporučený další krok", "Důkazy", "Poslední aktualizace"):
        assert field in rep, field
    import csv
    rows = list(csv.DictReader((tmp_path / "rep" / "company_opportunity_radar.csv").open(encoding="utf-8")))
    open_rows = [float(r["AP"]) for r in rows if r["band"] != "BLOCKED"]
    assert open_rows == sorted(open_rows, reverse=True)


# --- 1. kolo Kontrolora v3 ---------------------------------------------------------------------
def _confirmed(con):
    return _one(con, """SELECT x.*, e.id AS scope_id FROM entity_regulatory_exposure x
        JOIN evidence_records e ON e.id = ANY(x.evidence_ids) AND e.evidence_type = 'regulation_scope'
        WHERE x.regulatory_status = 'CONFIRMED' LIMIT 1""")


@pytest.mark.parametrize("sql", [
    "UPDATE evidence_records SET verification_status = 'REJECTED' WHERE id = %(ev)s",
    "DELETE FROM evidence_records WHERE id = %(ev)s",
    "UPDATE evidence_records SET entity_id = (SELECT id FROM entities WHERE id <> entity_id LIMIT 1) WHERE id = %(ev)s",
    "UPDATE regulatory_rules SET regulation_id = (SELECT id FROM regulations WHERE id <> regulation_id LIMIT 1) "
    "WHERE id = %(rule)s",
    "UPDATE regulations SET legal_reference = 'X' WHERE id = (SELECT regulation_id FROM regulatory_rules "
    "WHERE id = %(rule)s)",
])
def test_k1_b1_confirmed_evidence_cannot_change_afterwards(ran, sql):
    con, _ = ran
    c = _confirmed(con)
    with pytest.raises(psycopg.Error, match="history"):
        con.execute(sql, {"ev": c["scope_id"], "rule": c["rule_id"]})
    con.rollback()


def test_k1_b2_scope_of_regulation_with_longer_reference_refused(ran):
    con, _ = ran
    c = _confirmed(con)
    ref = _one(con, """SELECT r.legal_reference FROM regulatory_rules rr JOIN regulations r ON r.id = rr.regulation_id
        WHERE rr.id = %s""", (c["rule_id"],))["legal_reference"]
    prefix = ref.rsplit(" ", 1)[0]  # např. "Directive (EU)" je slovní předponou "Directive (EU) 2023/1791"
    reg = _one(con, "INSERT INTO regulations (legal_reference) VALUES (%s) RETURNING id", (prefix,))["id"]
    rule = _one(con, "INSERT INTO regulatory_rules (regulation_id) VALUES (%s) RETURNING id", (reg,))["id"]
    with pytest.raises(psycopg.Error, match="evidence"):
        con.execute("""INSERT INTO entity_regulatory_exposure (entity_id, rule_id, regulatory_status, evidence_ids)
            VALUES (%s, %s, 'CONFIRMED', %s)""", (c["entity_id"], rule, [c["scope_id"]]))
    con.rollback()


def test_k1_b3_db_refuses_ap_above_eos_by_a_cent(ran):
    con, _ = ran
    o = _one(con, "SELECT id FROM opportunities WHERE priority_band <> 'BLOCKED' LIMIT 1")
    with pytest.raises(psycopg.Error):
        con.execute("""UPDATE opportunities SET opportunity_priority_score = 50, confidence = 100,
            activation_priority = 50.01, priority_band = 'P3' WHERE id = %s""", (o["id"],))
    con.rollback()


@pytest.mark.parametrize("table", ["demand_predictions", "entity_relationships"])
def test_k1_d1_null_inside_evidence_ids_refused(ran, table):
    con, _ = ran
    row = _one(con, f"SELECT id FROM {table} LIMIT 1")
    with pytest.raises(psycopg.Error):
        con.execute(f"UPDATE {table} SET evidence_ids = '{{NULL}}' WHERE id = %s", (row["id"],))
    con.rollback()


# --- 2. kolo Kontrolora v3 ---------------------------------------------------------------------
def test_k2_n1_scope_evidence_bound_to_regulation_id_not_text(ran):
    """Předpis B = 'A applies to ...': důkaz B nesmí potvrdit předpis A (vazba přes ID, ne přes text)."""
    con, _ = ran
    c = _confirmed(con)
    ref = _one(con, """SELECT r.legal_reference, r.id FROM regulatory_rules rr JOIN regulations r
        ON r.id = rr.regulation_id WHERE rr.id = %s""", (c["rule_id"],))
    longer = _one(con, "INSERT INTO regulations (legal_reference) VALUES (%s) RETURNING id",
                  (ref["legal_reference"] + " applies to Annex II",))["id"]
    short = _one(con, "INSERT INTO regulations (legal_reference) VALUES ('Reg X') RETURNING id")["id"]
    rule_short = _one(con, "INSERT INTO regulatory_rules (regulation_id) VALUES (%s) RETURNING id", (short,))["id"]
    sr = _one(con, "SELECT source_record_id FROM evidence_records WHERE id = %s", (c["scope_id"],))["source_record_id"]
    claims = (f"regulation scope [{longer}]: Reg X applies to Annex II applies to K",  # nový formát s ID
              "regulation scope: Reg X applies to Annex II applies to K")              # textový formát z kola 1
    for claim in claims:
        ev = _one(con, """INSERT INTO evidence_records (entity_id, source_record_id, evidence_type, claim,
            verification_status) VALUES (%s, %s, 'regulation_scope', %s, 'VERIFIED') RETURNING id""",
                  (c["entity_id"], sr, claim))["id"]
        con.execute("SAVEPOINT s")
        with pytest.raises(psycopg.Error, match="evidence"):
            con.execute("""INSERT INTO entity_regulatory_exposure (entity_id, rule_id, regulatory_status,
                evidence_ids) VALUES (%s, %s, 'CONFIRMED', %s)""", (c["entity_id"], rule_short, [ev]))
        con.execute("ROLLBACK TO SAVEPOINT s")
    con.rollback()


@pytest.mark.parametrize("table", ["entity_regulatory_exposure", "supplier_offers"])
def test_k2_n2_null_inside_other_evidence_arrays_refused(ran, table):
    con, _ = ran
    row = _one(con, f"SELECT id, evidence_ids FROM {table} LIMIT 1")
    with pytest.raises(psycopg.Error):
        con.execute(f"UPDATE {table} SET evidence_ids = %s WHERE id = %s", (list(row["evidence_ids"]) + [None],
                                                                            row["id"]))
    con.rollback()


@pytest.mark.parametrize("which", ["missing", "unrelated_entity"])
def test_k2_n2_relationship_evidence_must_exist_and_belong(ran, which):
    con, _ = ran
    rel = _one(con, "SELECT * FROM entity_relationships LIMIT 1")
    other = _one(con, """SELECT id FROM evidence_records WHERE entity_id NOT IN (%s, %s) LIMIT 1""",
                 (rel["source_entity_id"], rel["target_entity_id"]))["id"]
    ids = [uuid.uuid4()] if which == "missing" else [other]
    with pytest.raises(psycopg.Error, match="evidence"):
        con.execute("UPDATE entity_relationships SET evidence_ids = %s WHERE id = %s", (ids, rel["id"]))
    con.rollback()
