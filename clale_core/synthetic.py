"""Syntetická ukázková data (SYNTHETIC). Smyšlené firmy, deterministické ze semínka."""
import csv
import sys

import numpy as np

from .scoring import ALL_FEATURES

CATEGORIES = ("energeticke_technologie", "bateriove_systemy", "recyklacni_zarizeni", "merici_technologie",
              "software", "certifikace", "logistika", "financovani")
REGIONS = ("Praha", "Stredocesky", "Jihomoravsky", "Moravskoslezsky", "Ustecky")


def companies(n: int = 20, seed: int = 7) -> list[dict]:
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(n):
        row = {"entity_key": f"SYN-{i + 1:03d}", "name": f"SYNTHETIC Firma {i + 1:03d} s.r.o.",
               "ico": f"{int(rng.integers(10_000_000, 99_999_999))}", "nace": f"C{int(rng.integers(10, 33))}",
               "region": REGIONS[int(rng.integers(len(REGIONS)))], "synthetic": 1}
        for f in ALL_FEATURES:
            # zhruba 10 % údajů chybí, aby se projevila úplnost v DAI a OPC
            row[f] = "" if rng.random() < 0.10 else f"{rng.uniform(5, 95):.1f}"
        row["n_sources"] = int(rng.integers(0, 6))
        row["recency"] = f"{rng.uniform(0.3, 1.0):.2f}"
        row["reliability"] = f"{rng.uniform(0.4, 1.0):.2f}"
        row["consistent"] = int(rng.random() > 0.2)
        row["demand_category"] = CATEGORIES[int(rng.integers(len(CATEGORIES)))]
        row["months_to_need"] = int(rng.integers(0, 61))
        row["p_need"] = f"{rng.uniform(0.1, 0.9):.2f}"
        row["volume"] = f"{rng.uniform(1, 50):.1f}"
        row["uncertainty"] = f"{rng.uniform(0.1, 0.5):.2f}"
        rows.append(row)
    return rows


def write(path: str, rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    write(sys.argv[1] if len(sys.argv) > 1 else "data/sample_entities_SYNTHETIC.csv", companies())
