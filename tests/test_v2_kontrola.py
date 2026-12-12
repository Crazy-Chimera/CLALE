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


# B5: příkaz přesně podle zadání (bez --out) projde a dá 7 radarů
def test_b5_cli_as_in_contract(tmp_path):
    r = subprocess.run([sys.executable, "-m", "clale_core.cycle", "--db", str(tmp_path / "c.db"), "--input",
                        str(DATA)], cwd=tmp_path, capture_output=True, text=True, env={"PYTHONPATH": str(ROOT)})
    assert r.returncode == 0, r.stderr
    assert len(list((tmp_path / "radary").glob("*.csv"))) == 7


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
