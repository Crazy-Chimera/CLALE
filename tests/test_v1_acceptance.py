"""Autor testů, T-001 v1: kritéria zadání, která test_v1_core.py nepokrývá."""
import csv
from pathlib import Path

import pytest

from clale_core import db, radar

DATA = Path(__file__).resolve().parents[1] / "data" / "sample_entities_SYNTHETIC.csv"


def _radar(tmp_path):
    con = db.connect(str(tmp_path / "x.db"))
    out = tmp_path / "x.csv"
    radar.write(str(out), radar.ingest(con, radar.load(str(DATA))))
    return list(csv.DictReader(out.open(encoding="utf-8")))


def test_point5_probability_of_non_occurrence(tmp_path):
    """Bod 5: každá potřeba má horizont T0–T4 a pravděpodobnost, že se neuskuteční = 1 − p_need."""
    for r in _radar(tmp_path):
        assert r["horizon"] in ("T0", "T1", "T2", "T3", "T4", "BEYOND_T4")
        p_need, p_not = float(r["p_need"]), float(r["p_not"])
        assert 0 <= p_need <= 1 and 0 <= p_not <= 1
        assert p_not == pytest.approx(round(1 - p_need, 2), abs=1e-9)


def test_point8_every_input_row_marked_synthetic():
    """Bod 8: 20 smyšlených firem, SYNTHETIC v názvu souboru i v každém řádku."""
    assert "SYNTHETIC" in DATA.name
    rows = list(csv.DictReader(DATA.open(encoding="utf-8")))
    assert len(rows) == 20
    assert all("SYNTHETIC" in ",".join(r.values()) for r in rows)
