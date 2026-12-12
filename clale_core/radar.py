"""Company Opportunity Radar (CLALE 3.0, oddíl IX.2).

    python -m clale_core.radar --db clale.db --input data/sample_entities_SYNTHETIC.csv --out radar.csv
"""
import argparse
import csv
import hashlib
import json
import math

from . import db
from .labels import INFERRED, PREDICTED, UNKNOWN
from .scoring import ALL_FEATURES, horizon, score

INDEXES = ("EPI", "RSP", "FDI", "DAI", "GPI", "UCI")
RADAR_FIELDS = ("rank", "entity_key", "name", "region", *INDEXES, "OPS", "OPC", "AP", "horizon",
                "demand_category", "p_need", "p_not", "label", *(f"{i}_label" for i in INDEXES))
BEYOND = "BEYOND_T4"  # potřeba dál než 60 měsíců: v databázi i v radaru stejná hodnota


def _num(v: str) -> float | None:
    return None if v == "" else float(v)


def load(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def ingest(con, rows: list[dict]) -> list[dict]:
    """Zapíše vstup do databáze se stopou zdroje a vrátí řádky radaru seřazené podle AP."""
    db.put(con, "data_sources", "SRC-SYNTHETIC", name="sample_entities_SYNTHETIC", kind="SYNTHETIC", synthetic=1)
    out = []
    for r in rows:
        key = r["entity_key"]
        if r["synthetic"] != "1" or "SYNTHETIC" not in r["name"]:
            raise ValueError(f"{key}: T-001 přijímá jen syntetická data (synthetic=1 a SYNTHETIC v názvu)")
        volume, uncertainty = float(r["volume"]), float(r["uncertainty"])
        if not 0 <= volume < math.inf:
            raise ValueError(f"{key}: volume={volume} must be a finite number >= 0")
        if not 0 <= uncertainty <= 1:
            raise ValueError(f"{key}: uncertainty={uncertainty} is outside 0–1")
        raw = json.dumps(r, sort_keys=True, ensure_ascii=False)
        ev = f"EV-{key}"
        db.put(con, "evidence_records", ev, source_key="SRC-SYNTHETIC", entity_key=key,
               claim="synthetic company profile", retrieved_at=db.now(),
               raw_hash=hashlib.sha256(raw.encode()).hexdigest(), label=UNKNOWN)
        db.put(con, "entities", key, name=r["name"], ico=r["ico"], nace=r["nace"], region=r["region"],
               synthetic=int(r["synthetic"]), label=INFERRED)
        values = {f: _num(r[f]) for f in ALL_FEATURES}
        for f, v in values.items():
            db.put(con, "entity_fundamentals", f"{key}:{f}", entity_key=key, metric=f, value=v,
                   label=UNKNOWN if v is None else INFERRED, evidence_key=ev)
        s = score(values, int(r["n_sources"]), float(r["recency"]), float(r["reliability"]),
                  bool(int(r["consistent"])))
        p_need = float(r["p_need"])
        if not 0 <= p_need <= 1:
            raise ValueError(f"{key}: p_need={p_need} is outside 0–1")
        h = horizon(float(r["months_to_need"]))
        db.put(con, "demand_predictions", f"DP-{key}", entity_key=key, category=r["demand_category"],
               horizon=h or BEYOND, p_need=p_need, p_not=1 - p_need, volume=volume,
               uncertainty=uncertainty, label=PREDICTED, evidence_key=ev)
        db.put(con, "opportunities", f"OP-{key}", entity_key=key, ops=s.ops, opc=s.opc, ap=s.ap, label=PREDICTED)
        out.append({"entity_key": key, "name": r["name"], "region": r["region"],
                    **{k: (None if v is None else round(v, 2)) for k, v in s.indexes.items()},
                    "OPS": round(s.ops, 2), "OPC": round(s.opc, 2), "AP": round(s.ap, 2), "horizon": h or BEYOND,
                    "demand_category": r["demand_category"], "p_need": p_need, "p_not": round(1 - p_need, 2),
                    "label": PREDICTED,
                    **{f"{k}_label": (UNKNOWN if v is None else INFERRED) for k, v in s.indexes.items()}})
    con.commit()
    out.sort(key=lambda x: (-x["AP"], x["entity_key"]))
    for i, x in enumerate(out, 1):
        x["rank"] = i
    return out


def write(path: str, radar: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=RADAR_FIELDS)
        w.writeheader()
        for x in radar:
            w.writerow({k: ("UNKNOWN" if x[k] is None else x[k]) for k in RADAR_FIELDS})


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    con = db.connect(a.db)
    radar = ingest(con, load(a.input))
    write(a.out, radar)
    print(f"{len(radar)} firem -> {a.out}")


if __name__ == "__main__":
    main()
