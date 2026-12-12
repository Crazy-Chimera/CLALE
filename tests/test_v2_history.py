"""Autor testů, T-001 v2: poučení z Kontrolora v1 přenesená na schéma RHE 1.0 (26 tabulek)."""
import sqlite3
from pathlib import Path

import pytest

from clale_core import cycle, db

DATA = Path(__file__).resolve().parents[1] / "data" / "SYNTHETIC"
P = {"source_id": "T", "retrieved_at": "2026-12-12", "raw_record_hash": "h"}


@pytest.fixture
def con(tmp_path):
    c = db.connect(str(tmp_path / "h.db"))
    cycle.research_hacker_cycle(c, cycle.load_world(str(DATA)))
    return c


def _replace_same_id(con, table, key):
    rid = db.history(con, table, key)[0]["id"]
    cols = [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
    sel = ", ".join("version + 1" if c == "version" else c for c in cols)
    con.execute(f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) SELECT {sel} FROM {table} WHERE id = {rid}")


@pytest.mark.parametrize("table,key", [("entities", "B004"), ("evidence_records", "EV-B004")])
def test_replace_through_id_cannot_delete_history(con, table, key):
    before = [tuple(r) for r in db.history(con, table, key)]
    with pytest.raises(sqlite3.IntegrityError, match="history"):
        _replace_same_id(con, table, key)
    assert [tuple(r) for r in db.history(con, table, key)] == before


def test_replace_through_id_without_recursive_triggers(con):
    con.execute("PRAGMA recursive_triggers = OFF")
    with pytest.raises(sqlite3.IntegrityError, match="history"):
        _replace_same_id(con, "evidence_records", "EV-B004")


def test_version_skip_and_key_version_replace_rejected(con):
    with pytest.raises(sqlite3.IntegrityError, match="history"):
        con.execute("INSERT OR REPLACE INTO entities (key, version, created_at, name, role, synthetic, source_id, "
                    "retrieved_at, raw_record_hash) VALUES ('B004', 1, 'x', 'PREPSANO', 'buyer', 1, 'T', 'x', 'h')")
    with pytest.raises(sqlite3.IntegrityError, match="history"):
        con.execute("INSERT INTO entities (key, version, created_at, name, role, synthetic, source_id, "
                    "retrieved_at, raw_record_hash) VALUES ('B004', 9, 'x', 'SKOK', 'buyer', 1, 'T', 'x', 'h')")


def test_real_write_time(con):
    times = {r[0] for r in con.execute("SELECT created_at FROM entities")}
    assert times and not any(t.startswith("1970") for t in times)
    assert all(t[:4] == db.now()[:4] for t in times)


def test_prediction_evidence_must_be_same_entity(con):
    row = dict(db.current(con, "demand_predictions")[0])
    other = next(r["key"] for r in db.current(con, "evidence_records") if r["entity_key"] != row["entity_key"])
    with pytest.raises(sqlite3.IntegrityError, match="evidence"):
        db.put(con, "demand_predictions", "DP-X", P, entity_key=row["entity_key"],
               demand_category=row["demand_category"], prediction_horizon=row["prediction_horizon"], fdi=50.0,
               probability=0.5, purchase_probability=0.3, model_version="t", label="PREDICTED",
               evidence_key=other)


def test_fact_evidence_must_be_same_entity(con):
    with pytest.raises(sqlite3.IntegrityError, match="evidence"):
        db.put(con, "legal_obligations", "LO-X", P, entity_key="B004", regulation_key="EED", label="CONFIRMED",
               evidence_key="EV-B005")
    db.put(con, "legal_obligations", "LO-Y", P, entity_key="B004", regulation_key="EED", label="CONFIRMED",
           evidence_key="EV-B004")


def test_credits_rejected_by_db(con):
    with pytest.raises(sqlite3.IntegrityError, match="credits"):
        db.put(con, "economic_credits", "EAC-1", P, result_key="X", amount=1.0)


@pytest.mark.parametrize("ops", [-1.0, 100.5, 900.0])
def test_opportunity_ops_range_enforced_by_db(con, ops):
    with pytest.raises(sqlite3.IntegrityError):
        db.put(con, "opportunities", "OP-X", P, entity_key="B004", ops=ops, gate="PASS", label="PREDICTED")
