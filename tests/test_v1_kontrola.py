"""Autor testů, T-001 v1, 2. kolo: protipříklady Kontrolora (B1–B4, D1, D3–D7) jako trvalé testy."""
import csv
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from clale_core import db, radar, scoring
from clale_core.scoring import ALL_FEATURES

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "sample_entities_SYNTHETIC.csv"

# Oddíl VIII zadání CLALE 3.0: 21 tabulek.
SECTION_VIII = {
    "entities", "entity_locations", "entity_fundamentals", "data_sources", "evidence_records",
    "regulatory_signals", "legal_obligations", "demand_predictions", "product_categories", "supply_capacities",
    "market_gaps", "opportunities", "entity_relationships", "synergy_networks", "equilibrium_assessments",
    "economic_activations", "value_contributions", "economic_credits", "prediction_outcomes", "model_versions",
    "feedback_iterations",
}


def _ingest(tmp_path, rows=None):
    con = db.connect(str(tmp_path / "k.db"))
    out = radar.ingest(con, rows if rows is not None else radar.load(str(DATA)))
    return con, out


# B1: invariant 4 nejde porušit vstupem
@pytest.mark.parametrize("n,rec,rel", [(-3, 1.0, 1.0), (3, 2.0, 1.0), (3, 1.0, 2.0), (3, float("nan"), 1.0),
                                        (1.5, 1.0, 1.0)])
def test_b1_bad_quality_inputs_rejected(n, rec, rel):
    values = {f: 50.0 for f in ALL_FEATURES}
    with pytest.raises(ValueError):
        scoring.opc(values, n, rec, rel, True)
    with pytest.raises(ValueError):
        scoring.score(values, n, rec, rel, True)


def test_b1_radar_rejects_negative_sources(tmp_path):
    rows = radar.load(str(DATA))
    rows[0]["n_sources"] = "-3"
    with pytest.raises(ValueError):
        _ingest(tmp_path, rows)


def test_b1_radar_rejects_bad_probability(tmp_path):
    rows = radar.load(str(DATA))
    rows[0]["p_need"] = "1.5"
    with pytest.raises(ValueError):
        _ingest(tmp_path, rows)


# B2: invariant 6, INSERT OR REPLACE nesmí přepsat historii
def test_b2_insert_or_replace_cannot_overwrite(tmp_path):
    con, _ = _ingest(tmp_path)
    before = [tuple(r) for r in db.history(con, "entities", "SYN-001")]
    with pytest.raises(sqlite3.IntegrityError, match="history"):
        con.execute("INSERT OR REPLACE INTO entities (key, version, created_at, name, synthetic) "
                    "VALUES ('SYN-001', 1, 'x', 'PREPSANO', 1)")
    with pytest.raises(sqlite3.IntegrityError, match="history"):
        con.execute("INSERT INTO entities (key, version, created_at, name, synthetic) "
                    "VALUES ('SYN-001', 7, 'x', 'SKOK', 1)")
    assert [tuple(r) for r in db.history(con, "entities", "SYN-001")] == before


# B3: invariant 2 platí i pro příležitosti a mezery na trhu
@pytest.mark.parametrize("label", ["CONFIRMED", "VERIFIED"])
def test_b3_opportunity_and_gap_never_fact(tmp_path, label):
    con, _ = _ingest(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "opportunities", "OP-X", entity_key="SYN-001", ops=1.0, opc=1.0, ap=0.01, label=label)
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "market_gaps", "MG-X", category="c", region="Praha", demand=1.0, supply=0.0, label=label)


# B4: skutečný čas změny
def test_b4_real_write_time(tmp_path):
    con, _ = _ingest(tmp_path)
    times = [r[0] for r in con.execute("SELECT created_at FROM entities UNION SELECT retrieved_at FROM "
                                       "evidence_records")]
    assert times and not any(t.startswith("1970") for t in times)
    assert all(t.startswith(db.now()[:4]) for t in times)


# D1: síť zablokovaná na úrovni procesu, ne jen v jedné funkci
def test_d1_fixture_blocks_dns_and_udp():
    with pytest.raises(RuntimeError):
        socket.getaddrinfo("example.com", 80)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        with pytest.raises(RuntimeError):
            s.sendto(b"x", ("192.0.2.1", 9))
        with pytest.raises(RuntimeError):
            s.connect_ex(("192.0.2.1", 9))
    finally:
        s.close()


def test_d1_cli_makes_no_socket_calls(tmp_path):
    """Radar spuštěný jako samostatný proces s audit hookem: jakákoli událost socket.* ho shodí."""
    code = (
        "import sys\n"
        "def hook(ev, args):\n"
        "    if ev.startswith('socket.'):\n"
        "        raise SystemExit('SOCKET ' + ev)\n"
        "sys.addaudithook(hook)\n"
        "from clale_core import radar\n"
        f"radar.main(['--db', r'{tmp_path / 'a.db'}', '--input', r'{DATA}', '--out', r'{tmp_path / 'a.csv'}'])\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "SOCKET" not in r.stdout + r.stderr


# D3: důkaz musí patřit stejné firmě
def test_d3_evidence_of_other_entity_rejected(tmp_path):
    con, _ = _ingest(tmp_path)
    with pytest.raises(sqlite3.IntegrityError, match="evidence"):
        db.put(con, "demand_predictions", "DP-X", entity_key="SYN-001", category="c", horizon="T1", p_need=0.5,
               p_not=0.5, volume=1.0, uncertainty=0.1, label="PREDICTED", evidence_key="EV-SYN-002")


# D4: kredity jsou v T-001 vypnuté i v databázi
def test_d4_credits_rejected_by_db(tmp_path):
    con, _ = _ingest(tmp_path)
    with pytest.raises(sqlite3.IntegrityError, match="credits"):
        db.put(con, "economic_credits", "EAC-1", contribution_key="X", amount=1.0)


# D5: štítek u entity, důkazu a u každého indexu v radaru
def test_d5_labels_everywhere(tmp_path):
    con, out = _ingest(tmp_path)
    for t in ("entities", "evidence_records"):
        assert "label" in [r[1] for r in con.execute(f"PRAGMA table_info({t})")]
        assert con.execute(f"SELECT COUNT(*) FROM {t} WHERE label IS NULL").fetchone()[0] == 0
    path = tmp_path / "r.csv"
    radar.write(str(path), out)
    for row in csv.DictReader(path.open(encoding="utf-8")):
        for i in radar.INDEXES:
            assert row[f"{i}_label"] == ("UNKNOWN" if row[i] == "UNKNOWN" else "INFERRED")


# D6: NaN v horizontu je chyba, ne tichý BEYOND_T4
def test_d6_nan_horizon_rejected():
    with pytest.raises(ValueError):
        scoring.horizon(float("nan"))


# D7: skutečné tabulky v databázi = oddíl VIII
def test_d7_database_has_exactly_section_viii_tables(tmp_path):
    con, _ = _ingest(tmp_path)
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                       "AND name NOT LIKE 'sqlite_%'")}
    assert names == SECTION_VIII


# --- 2. kolo Kontrolora -------------------------------------------------------------
def test_k2_1_replace_through_id_cannot_delete_history(tmp_path):
    """Invarianty 6 a 3: REPLACE přes id nesmaže žádnou verzi ani důkaz."""
    con, _ = _ingest(tmp_path)
    for table, key in (("entities", "SYN-001"), ("evidence_records", "EV-SYN-001")):
        before = [tuple(r) for r in db.history(con, table, key)]
        rid = before[0][0]
        cols = [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
        # kompletní platný řádek s další verzí, kolize jen na id
        sel = ", ".join("version + 1" if c == "version" else c for c in cols)
        with pytest.raises(sqlite3.IntegrityError, match="history"):
            con.execute(f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) SELECT {sel} FROM {table} "
                        f"WHERE id = {rid}")
        assert [tuple(r) for r in db.history(con, table, key)] == before
    orphans = con.execute("SELECT COUNT(*) FROM demand_predictions d WHERE NOT EXISTS "
                          "(SELECT 1 FROM evidence_records e WHERE e.key = d.evidence_key)").fetchone()[0]
    assert orphans == 0


def test_k2_1_replace_with_other_entity_id(tmp_path):
    con, _ = _ingest(tmp_path)
    rid = db.history(con, "entities", "SYN-002")[0]["id"]
    with pytest.raises(sqlite3.IntegrityError, match="history"):
        con.execute("INSERT OR REPLACE INTO entities (id, key, version, created_at, name, synthetic) "
                    f"VALUES ({rid}, 'SYN-001', 2, 'x', 'PREPSANO', 1)")
    assert len(db.history(con, "entities", "SYN-002")) == 1


@pytest.mark.parametrize("ops,opc,ap", [(500, 50, 50), (50, -5, 10), (50, 50, 60), (50, 50, 900)])
def test_k2_3_opportunity_ranges_enforced_by_db(tmp_path, ops, opc, ap):
    con, _ = _ingest(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "opportunities", "OP-X", entity_key="SYN-001", ops=ops, opc=opc, ap=ap, label="PREDICTED")


def test_k2_4_fact_with_other_entity_evidence_rejected(tmp_path):
    con, _ = _ingest(tmp_path)
    with pytest.raises(sqlite3.IntegrityError, match="evidence"):
        db.put(con, "legal_obligations", "LO-X", entity_key="SYN-001", regulation="EED", label="CONFIRMED",
               evidence_key="EV-SYN-002")
    with pytest.raises(sqlite3.IntegrityError, match="evidence"):
        db.put(con, "entity_fundamentals", "EF-X", entity_key="SYN-001", metric="m", value=1.0, label="VERIFIED",
               evidence_key="EV-SYN-002")
    db.put(con, "legal_obligations", "LO-Y", entity_key="SYN-001", regulation="EED", label="CONFIRMED",
           evidence_key="EV-SYN-001")


def test_k2_5_horizon_value_enforced_by_db(tmp_path):
    con, _ = _ingest(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "demand_predictions", "DP-X", entity_key="SYN-001", category="c", horizon="ZITRA", p_need=0.5,
               p_not=0.5, volume=1.0, uncertainty=0.1, label="PREDICTED", evidence_key="EV-SYN-001")


@pytest.mark.parametrize("field,value", [("volume", "-5"), ("uncertainty", "nan"), ("uncertainty", "1.5"),
                                         ("synthetic", "0")])
def test_k2_6_radar_rejects_bad_rows(tmp_path, field, value):
    rows = radar.load(str(DATA))
    rows[0][field] = value
    with pytest.raises(ValueError):
        _ingest(tmp_path, rows)


def test_k2_7_fixture_blocks_name_resolution():
    with pytest.raises(RuntimeError):
        socket.gethostbyname("example.com")


# --- 3. kolo Kontrolora (drobné) -------------------------------------------------------
@pytest.mark.parametrize("field,value", [("volume", "inf"), ("name", "Firma 001 s.r.o.")])
def test_k3_radar_rejects_infinite_volume_and_unmarked_name(tmp_path, field, value):
    rows = radar.load(str(DATA))
    rows[0][field] = value
    with pytest.raises(ValueError):
        _ingest(tmp_path, rows)


def test_k3_db_rejects_infinite_volume(tmp_path):
    con, _ = _ingest(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "demand_predictions", "DP-X", entity_key="SYN-001", category="c", horizon="T1", p_need=0.5,
               p_not=0.5, volume=float("inf"), uncertainty=0.1, label="PREDICTED", evidence_key="EV-SYN-001")
