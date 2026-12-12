import sqlite3
from pathlib import Path

import numpy as np
import pytest

from clale_core import db, radar, scoring
from clale_core.scoring import ALL_FEATURES, OPS_WEIGHTS

DATA = Path(__file__).resolve().parents[1] / "data" / "sample_entities_SYNTHETIC.csv"


def run(tmp_path, name="a"):
    con = db.connect(str(tmp_path / f"{name}.db"))
    out = tmp_path / f"{name}.csv"
    radar.write(str(out), radar.ingest(con, radar.load(str(DATA))))
    return con, out


def test_network_is_blocked():
    import socket
    with pytest.raises(RuntimeError):
        socket.create_connection(("example.com", 80))


def test_ops_weights_sum_to_one():
    assert abs(sum(OPS_WEIGHTS.values()) - 1) < 1e-12


def test_perfect_company_gives_100():
    values = {f: 100.0 for f in ALL_FEATURES}
    s = scoring.score(values, n_sources=3, recency=1.0, reliability=1.0, consistent=True)
    assert s.ops == pytest.approx(100) and s.opc == pytest.approx(100) and s.ap == pytest.approx(100)


def test_scores_in_range_and_ap_not_above_ops():
    rng = np.random.default_rng(0)
    for _ in range(500):
        values = {f: (None if rng.random() < 0.2 else float(rng.uniform(0, 100))) for f in ALL_FEATURES}
        s = scoring.score(values, int(rng.integers(0, 6)), float(rng.uniform(0, 1)), float(rng.uniform(0, 1)),
                          bool(rng.integers(2)))
        for v in [*[x for x in s.indexes.values() if x is not None], s.ops, s.opc, s.ap]:
            assert 0 <= v <= 100
        assert s.ap <= s.ops + 1e-9


def test_out_of_range_input_rejected():
    with pytest.raises(ValueError):
        scoring.sub_index({"epi_size": 101.0}, ("epi_size",))


def test_opc_penalises_missing_and_conflict_multiplicatively():
    full = {f: 50.0 for f in ALL_FEATURES}
    base = scoring.opc(full, 3, 1.0, 1.0, True)
    assert scoring.opc(full, 3, 1.0, 1.0, False) == pytest.approx(base / 2)
    holey = dict(full, epi_size=None, rsp_adopted=None)
    assert scoring.opc(holey, 3, 1.0, 1.0, True) < base
    assert scoring.opc(full, 0, 1.0, 1.0, True) == 0


def test_missing_index_is_unknown_not_imputed():
    values = {f: 50.0 for f in ALL_FEATURES}
    for f in scoring.SUBFEATURES["UCI"]:
        values[f] = None
    s = scoring.score(values, 3, 1.0, 1.0, True)
    assert s.indexes["UCI"] is None


@pytest.mark.parametrize("months,expected", [(0, "T0"), (6, "T1"), (7, "T2"), (24, "T3"), (60, "T4"), (61, None)])
def test_horizon(months, expected):
    assert scoring.horizon(months) == expected


def test_radar_has_20_rows_sorted_by_ap(tmp_path):
    _, out = run(tmp_path)
    rows = radar.load(str(out))
    assert len(rows) == 20
    aps = [float(r["AP"]) for r in rows]
    assert aps == sorted(aps, reverse=True)
    assert all(r["label"] == "PREDICTED" for r in rows)


def test_deterministic(tmp_path):
    _, a = run(tmp_path, "a")
    _, b = run(tmp_path, "b")
    assert a.read_bytes() == b.read_bytes()


def test_prediction_cannot_be_fact(tmp_path):
    con, _ = run(tmp_path)
    for label in ("CONFIRMED", "VERIFIED"):
        with pytest.raises(sqlite3.IntegrityError):
            db.put(con, "demand_predictions", "X", entity_key="SYN-001", category="c", horizon="T1", p_need=0.5,
                   p_not=0.5, volume=1.0, uncertainty=0.1, label=label, evidence_key="EV-SYN-001")


def test_prediction_requires_evidence(tmp_path):
    con, _ = run(tmp_path)
    with pytest.raises(sqlite3.IntegrityError, match="evidence"):
        db.put(con, "demand_predictions", "X", entity_key="SYN-001", category="c", horizon="T1", p_need=0.5,
               p_not=0.5, volume=1.0, uncertainty=0.1, label="PREDICTED", evidence_key="EV-MISSING")


def test_fact_label_requires_evidence(tmp_path):
    con, _ = run(tmp_path)
    with pytest.raises(sqlite3.IntegrityError, match="evidence"):
        db.put(con, "legal_obligations", "LO-1", entity_key="SYN-001", regulation="EED", label="CONFIRMED",
               evidence_key=None)
    db.put(con, "legal_obligations", "LO-2", entity_key="SYN-001", regulation="EED", label="CONFIRMED",
           evidence_key="EV-SYN-001")


def test_history_is_kept_and_rows_immutable(tmp_path):
    con, _ = run(tmp_path)
    db.put(con, "entities", "SYN-001", name="renamed", ico="1", nace="C10", region="Praha", synthetic=1)
    hist = db.history(con, "entities", "SYN-001")
    assert [r["version"] for r in hist] == [1, 2] and hist[0]["name"].startswith("SYNTHETIC")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("UPDATE entities SET name = 'x'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("DELETE FROM entities")


def test_no_credits_in_v1(tmp_path):
    con, _ = run(tmp_path)
    assert con.execute("SELECT COUNT(*) FROM economic_credits").fetchone()[0] == 0


def test_21_tables():
    assert len(db.TABLES) == 21
