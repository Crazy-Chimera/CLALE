"""Autor testů, T-001 v2: protipříklady Kontrolora (kolo 1) jako trvalé testy."""
import math
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from clale_core import cycle, db, rhe

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "SYNTHETIC"
P = {"source_id": "T", "retrieved_at": "2026-12-12", "raw_record_hash": "h"}


@pytest.fixture
def con(tmp_path):
    c = db.connect(str(tmp_path / "k.db"))
    cycle.research_hacker_cycle(c, cycle.load_world(str(DATA)))
    return c


def _exposure(con, **kw):
    cols = dict(entity_key="B004", regulation_key="EED", ris=50.0, rs_class="RS3", scope_evidence_key=None,
                label="INFERRED")
    cols.update(kw)
    prov = dict(P, verification_status=cols.pop("vs", None))
    db.put(con, "entity_regulatory_exposure", "X", prov, **cols)


# B1: predikce (RS3, UCI, C0/C1, FDI) nikdy jako fakt, ani přes verification_status
@pytest.mark.parametrize("kw", [dict(label="VERIFIED"), dict(label="CONFIRMED"), dict(vs="VERIFIED")])
def test_b1_rs3_never_fact(con, kw):
    with pytest.raises(sqlite3.IntegrityError):
        _exposure(con, **kw)


def test_b1_uci_never_fact(con):
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "entity_fundamentals", "B004:uci_x", P, entity_key="B004", metric="uci_x", value=1.0,
               label="VERIFIED", evidence_key="EV-B004")
    labels = {r["label"] for r in db.current(con, "entity_fundamentals") if r["metric"].startswith("uci_")}
    assert labels <= {"PREDICTED", "UNKNOWN"} and labels


@pytest.mark.parametrize("cls", ["C0", "C1", "NONE"])
def test_b1_c0_c1_never_verified(con, cls):
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "supplier_capacities", "S-X", dict(P, verification_status="VERIFIED"), supplier_key="S001",
               category_key="c", capacity=1.0, capacity_class=cls, confirmed_by_supplier=0)


def test_b1_fdi_prediction_never_verified_status(con):
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "demand_predictions", "DP-X", dict(P, verification_status="CONFIRMED"), entity_key="B004",
               demand_category="c", prediction_horizon="0-6", fdi=50.0, probability=0.5, purchase_probability=0.2,
               model_version="t", label="PREDICTED", evidence_key="EV-B004")


# B2: RS4 jen s důkazem působnosti téže firmy
def test_b2_rs4_with_other_entity_evidence_rejected(con):
    other = next(r["key"] for r in db.current(con, "evidence_records")
                 if r["key"].startswith("EV-SCOPE-") and r["entity_key"] != "B004")
    with pytest.raises(sqlite3.IntegrityError, match="evidence"):
        _exposure(con, rs_class="RS4", scope_evidence_key=other, label="VERIFIED")


def test_b2_rs4_with_general_company_record_rejected(con):
    with pytest.raises(sqlite3.IntegrityError, match="evidence"):
        _exposure(con, rs_class="RS4", scope_evidence_key="EV-B004", label="VERIFIED")


def test_b2_pipeline_rs4_rows_use_scope_evidence(con):
    rows = [r for r in db.current(con, "entity_regulatory_exposure") if r["rs_class"] in ("RS4", "RS5")]
    assert rows
    for r in rows:
        ev = con.execute("SELECT claim, entity_key FROM evidence_records WHERE key = ?",
                         (r["scope_evidence_key"],)).fetchone()
        assert ev["entity_key"] == r["entity_key"] and ev["claim"].startswith("regulation scope:")


# B3: prázdná provenience
@pytest.mark.parametrize("field", ["source_id", "retrieved_at", "raw_record_hash"])
def test_b3_empty_provenance_rejected(con, field):
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "product_categories", "PC-X", dict(P, **{field: "  "}), name="x")


# B4: rozsahy v DB, NaN a nekonečno
@pytest.mark.parametrize("table,cols", [
    ("entity_regulatory_exposure", dict(entity_key="B004", regulation_key="EED", ris=150.0, rs_class="RS2",
                                        label="INFERRED")),
    ("suppliers", dict(entity_key="S001", scs=-5.0)),
    ("market_gaps", dict(category_key="c", region="Praha", horizon="0-6", demand=1.0, verified_supply=0.0,
                         egi=250.0, label="PREDICTED")),
    ("synergy_networks", dict(name="n", members="a", sns=999.0, label="PREDICTED")),
    ("demand_predictions", dict(entity_key="B004", demand_category="c", prediction_horizon="0-6", fdi=500.0,
                                probability=0.5, purchase_probability=0.2, model_version="t", label="PREDICTED",
                                evidence_key="EV-B004")),
])
def test_b4_scores_out_of_range_rejected(con, table, cols):
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, table, "X", P, **cols)


def test_b4_horizon_value_enforced_by_db(con):
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "demand_predictions", "DP-X", P, entity_key="B004", demand_category="c",
               prediction_horizon="ZITRA", fdi=50.0, probability=0.5, purchase_probability=0.2, model_version="t",
               label="PREDICTED", evidence_key="EV-B004")


@pytest.mark.parametrize("d,caps", [(math.inf, []), (math.nan, []), (10.0, [("C2", math.inf)])])
def test_b4_egi_rejects_non_finite(d, caps):
    with pytest.raises(ValueError):
        rhe.egi(d, caps)


def test_b4_horizon_nan_rejected():
    with pytest.raises(ValueError):
        rhe.horizon_bucket(math.nan)


# B5: příkaz přesně podle zadání (bez --out) projde a dá osm radarů
def test_b5_cli_as_in_contract(tmp_path):
    r = subprocess.run([sys.executable, "-m", "clale_core.cycle", "--db", str(tmp_path / "c.db"), "--input",
                        str(DATA)], cwd=tmp_path, capture_output=True, text=True, env={"PYTHONPATH": str(ROOT)})
    assert r.returncode == 0, r.stderr
    assert len(list((tmp_path / "radary").glob("*.csv"))) == 8


# D1: vazby mají platnost a jen povolený typ
def test_d1_relationships_valid_from_and_type(con):
    rows = db.current(con, "entity_relationships")
    assert rows and all(r["valid_from"] for r in rows)
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "entity_relationships", "R-X", P, source_key="S001", target_key="B004",
               relationship_type="KAMARADI", confidence=50.0, label="PREDICTED", evidence_key="EV-B004")


# D5: CLI nevolá síť (audit hook v samostatném procesu)
def test_d5_cli_makes_no_socket_calls(tmp_path):
    code = (
        "import sys\n"
        "def hook(ev, args):\n"
        "    if ev.startswith('socket.'):\n"
        "        raise SystemExit('SOCKET ' + ev)\n"
        "sys.addaudithook(hook)\n"
        "from clale_core import cycle\n"
        f"cycle.main(['--db', r'{tmp_path / 'a.db'}', '--input', r'{DATA}', '--out', r'{tmp_path / 'o'}'])\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "SOCKET" not in r.stdout + r.stderr


# --- 2. kolo Kontrolora ---------------------------------------------------------------
def _stop_world():
    w = cycle.load_world(str(DATA))
    for sig in w["buyer_signals"].values():
        sig["most"]["legal"] = False
    return w


def test_n1_all_stop_run_overwrites_old_map(tmp_path):
    out = tmp_path / "radary"
    cycle.write_reports(str(out), cycle.research_hacker_cycle(db.connect(str(tmp_path / "a.db")),
                                                              cycle.load_world(str(DATA))))
    assert len((out / "company_opportunity_map.csv").read_text(encoding="utf-8").splitlines()) > 1
    written = cycle.write_reports(str(out), cycle.research_hacker_cycle(db.connect(str(tmp_path / "b.db")),
                                                                        _stop_world()))
    assert len(written) == 8 and len(list(out.glob("*.csv"))) == 8
    lines = (out / "company_opportunity_map.csv").read_text(encoding="utf-8").splitlines()
    assert lines == [",".join(cycle.OPP_FIELDS)]


def test_n2_rs4_with_scope_evidence_of_other_regulation_rejected(con):
    ev = next(r for r in db.current(con, "evidence_records") if r["key"].startswith("EV-SCOPE-"))
    reg = next(x for x in ("EED", "PPWR", "CBAM") if f" {x} " not in ev["claim"])
    with pytest.raises(sqlite3.IntegrityError, match="evidence"):
        _exposure(con, entity_key=ev["entity_key"], regulation_key=reg, rs_class="RS4", scope_evidence_key=ev["key"],
                  label="VERIFIED")


def test_n3_uci_verification_status_never_fact(con):
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "entity_fundamentals", "B004:uci_x", dict(P, verification_status="VERIFIED"), entity_key="B004",
               metric="uci_x", value=1.0, label="PREDICTED", evidence_key="EV-B004")


@pytest.mark.parametrize("blank", ["\t", "\n", "\xa0", " \t\xa0 "])
@pytest.mark.parametrize("field", ["source_id", "retrieved_at", "raw_record_hash"])
def test_n4_whitespace_provenance_rejected(con, field, blank):
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "product_categories", "PC-X", dict(P, **{field: blank}), name="x")


@pytest.mark.parametrize("vs", ["verified", "Confirmed", "OK"])
def test_n5_verification_status_is_enumerated(con, vs):
    with pytest.raises(sqlite3.IntegrityError):
        _exposure(con, vs=vs)


def test_n6_opportunity_scores_and_confidence_in_range(con):
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "opportunity_scores", "OS-X", P, opportunity_key="OP-B004", component="EGI", value=500.0)
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "demand_predictions", "DP-X", P, entity_key="B004", demand_category="c",
               prediction_horizon="0-6", fdi=50.0, probability=0.5, purchase_probability=0.2,
               confidence_score=500.0, model_version="t", label="PREDICTED", evidence_key="EV-B004")


@pytest.mark.parametrize("missing", ["valid_from", "evidence_key"])
def test_n7_relationship_needs_validity_and_evidence(con, missing):
    # jinak platný záznam (i se stavem ověření), chybí jen testované pole
    prov = dict(P, valid_from="2026-12-12", verification_status="PREDICTED")
    cols = dict(source_key="S001", target_key="B004", relationship_type="SUPPLIES_TO", confidence=50.0,
                label="PREDICTED", evidence_key="EV-B004")
    if missing == "valid_from":
        prov.pop("valid_from")
    else:
        cols.pop("evidence_key")
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "entity_relationships", "R-X", prov, **cols)


def test_n8_cli_reports_files_actually_written(tmp_path):
    import json
    w = _stop_world()
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "world.json").write_text(json.dumps(w), encoding="utf-8")
    r = subprocess.run([sys.executable, "-m", "clale_core.cycle", "--db", str(tmp_path / "c.db"), "--input",
                        str(tmp_path / "in"), "--out", str(tmp_path / "o")], cwd=tmp_path, capture_output=True,
                       text=True, env={"PYTHONPATH": str(ROOT)})
    assert r.returncode == 0, r.stderr
    n = len(list((tmp_path / "o").glob("*.csv")))
    assert n == 8 and r.stdout.startswith(f"{n} radarů")


# --- 3. kolo Kontrolora ---------------------------------------------------------------
def _scope_ev(con):
    return next(r for r in db.current(con, "evidence_records") if r["key"].startswith("EV-SCOPE-"))


def _reg_of(ev):
    return ev["claim"].split()[2]


def test_k3_b1_scope_evidence_judged_by_current_version(con):
    ev = _scope_ev(con)
    reg = _reg_of(ev)
    other = next(x for x in ("EED", "PPWR", "CBAM") if x != reg)
    # nová verze důkazu už mluví o jiném předpisu: stará verze nesmí stačit
    db.put(con, "evidence_records", ev["key"], P, entity_key=ev["entity_key"],
           claim=f"regulation scope: {other} applies to {ev['entity_key']} (synthetic)")
    with pytest.raises(sqlite3.IntegrityError, match="evidence"):
        _exposure(con, entity_key=ev["entity_key"], regulation_key=reg, rs_class="RS4", scope_evidence_key=ev["key"],
                  label="VERIFIED")


@pytest.mark.parametrize("bad_key", ["%", "E_D", "eed", "XYZ"])
def test_k3_b1_regulation_key_no_wildcards_and_must_exist(con, bad_key):
    ev = _scope_ev(con)
    with pytest.raises(sqlite3.IntegrityError):
        _exposure(con, entity_key=ev["entity_key"], regulation_key=bad_key, rs_class="RS4",
                  scope_evidence_key=ev["key"], label="VERIFIED")


UNICODE_BLANKS = [" ", "　", "​", "﻿", "\u0085", "\u001c", " ", "⁠", " ",
                  " ", "\t ​"]


@pytest.mark.parametrize("blank", UNICODE_BLANKS)
@pytest.mark.parametrize("field", ["source_id", "retrieved_at", "raw_record_hash"])
def test_k3_b2_unicode_blank_provenance_rejected(con, field, blank):
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "product_categories", "PC-X", dict(P, **{field: blank}), name="x")


@pytest.mark.parametrize("metric", ["uci", "uci-x", " uci_capacity_free", "​uci_capacity_free", "nevim"])
def test_k3_d1_unknown_metric_rejected(con, metric):
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "entity_fundamentals", "F-X", P, entity_key="B004", metric=metric, value=1.0, label="VERIFIED",
               evidence_key="EV-B004")


def test_k3_d1_known_uci_metric_never_fact(con):
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "entity_fundamentals", "F-X", P, entity_key="B004", metric="uci_capacity_free", value=1.0,
               label="VERIFIED", evidence_key="EV-B004")


@pytest.mark.parametrize("change", [dict(evidence_key="NOPE"), dict(evidence_key="　"),
                                    dict(valid_from="zitra"), dict(valid_from=" "),
                                    dict(verification_status=None)])
def test_k3_d2_relationship_validity_evidence_status(con, change):
    prov = dict(P, valid_from="2026-12-12", verification_status="PREDICTED")
    cols = dict(source_key="S001", target_key="B004", relationship_type="SUPPLIES_TO", confidence=50.0,
                label="PREDICTED", evidence_key="EV-B004")
    for k, v in change.items():
        (prov if k in prov else cols)[k] = v
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "entity_relationships", "R-X", prov, **cols)


def test_k3_d2_valid_relationship_accepted(con):
    db.put(con, "entity_relationships", "R-OK", dict(P, valid_from="2026-12-12", verification_status="PREDICTED"),
           source_key="S001", target_key="B004", relationship_type="SUPPLIES_TO", confidence=50.0, label="PREDICTED",
           evidence_key="EV-B004")


@pytest.mark.parametrize("value", [None, float("nan")])
def test_k3_d3_opportunity_score_not_null_or_nan(con, value):
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "opportunity_scores", "OS-X", P, opportunity_key="OP-B004", component="EGI", value=value)
