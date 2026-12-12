"""Skóre CLALE 3.0 (oddíly II a IV): EPI, RSP, FDI, DAI, GPI, UCI, OPS, OPC, AP a horizonty T0–T4.

Dílčí vstupy indexů jsou na škále 0–100 a mají stejné váhy [GUESS, zadání v1]. Chybějící vstup se
neodhaduje: z průměru vypadne a sníží úplnost, tedy DAI i OPC. Index bez jediného vstupu je UNKNOWN
a do OPS přispěje nulou (konzervativně, nic se nepřimýšlí).
"""
from dataclasses import dataclass

SUBFEATURES: dict[str, tuple[str, ...]] = {
    "EPI": ("epi_size", "epi_turnover", "epi_employees", "epi_capacity", "epi_location", "epi_sector",
            "epi_investment", "epi_technology", "epi_suppliers", "epi_public_info"),
    "RSP": ("rsp_adopted", "rsp_scope_match", "rsp_deadline_proximity", "rsp_national_measure"),
    "FDI": ("fdi_regulatory", "fdi_operational", "fdi_investment", "fdi_sector_trend"),
    "GPI": ("gpi_infrastructure", "gpi_energy", "gpi_transport", "gpi_supplier_proximity", "gpi_labour",
            "gpi_programmes"),
    "UCI": ("uci_capacity_free", "uci_storage", "uci_byproducts"),
}
ALL_FEATURES = tuple(f for fs in SUBFEATURES.values() for f in fs)

OPS_WEIGHTS = {"EPI": 0.20, "RSP": 0.20, "FDI": 0.25, "GPI": 0.10, "DAI": 0.10, "UCI": 0.15}

HORIZONS = (("T0", 0), ("T1", 6), ("T2", 12), ("T3", 24), ("T4", 60))


def _check_range(name: str, v: float) -> float:
    if not 0 <= v <= 100:
        raise ValueError(f"{name}={v} is outside 0–100")
    return v


def sub_index(values: dict[str, float | None], features: tuple[str, ...]) -> float | None:
    present = [_check_range(f, values[f]) for f in features if values.get(f) is not None]
    return sum(present) / len(present) if present else None


def completeness(values: dict[str, float | None]) -> float:
    return sum(values.get(f) is not None for f in ALL_FEATURES) / len(ALL_FEATURES)


def _check_quality(n_sources: int, recency: float, reliability: float) -> None:
    """Vstupy kvality dat: počet zdrojů je celé číslo ≥ 0, aktuálnost a důvěryhodnost jsou v 0–1.
    Chrání invariant 4 (DAI, OPC a AP v rozsahu 0–100)."""
    if isinstance(n_sources, bool) or not isinstance(n_sources, int) or n_sources < 0:
        raise ValueError(f"n_sources={n_sources!r} must be an integer >= 0")
    for name, v in (("recency", recency), ("reliability", reliability)):
        if not 0 <= v <= 1:  # NaN tuto podmínku nesplní, takže také skončí chybou
            raise ValueError(f"{name}={v} is outside 0–1")


def dai(values: dict[str, float | None], n_sources: int, recency: float, reliability: float,
        consistent: bool) -> float:
    """Data Availability Index: průměr úplnosti, počtu zdrojů (3+ = plně), aktuálnosti, důvěryhodnosti
    a konzistence, vše 0–1, výsledek 0–100."""
    _check_quality(n_sources, recency, reliability)
    parts = (completeness(values), min(1.0, n_sources / 3), recency, reliability, 1.0 if consistent else 0.0)
    return 100 * sum(parts) / len(parts)


def opc(values: dict[str, float | None], n_sources: int, recency: float, reliability: float,
        consistent: bool) -> float:
    """Opportunity Confidence: součin, ne průměr. Každá chybějící nebo rozporná složka sníží výsledek
    násobně, takže slabé místo nejde vyvážit jinou silnou složkou. Rozpor mezi zdroji = polovina."""
    _check_quality(n_sources, recency, reliability)
    if n_sources == 0:
        return 0.0
    conflict_penalty = 1.0 if consistent else 0.5
    return 100 * completeness(values) * min(1.0, n_sources / 3) * recency * reliability * conflict_penalty


def ops(indexes: dict[str, float | None]) -> float:
    return sum(w * (indexes[k] if indexes[k] is not None else 0.0) for k, w in OPS_WEIGHTS.items())


def ap(ops_value: float, opc_value: float) -> float:
    return ops_value * opc_value / 100


def horizon(months_to_need: float) -> str | None:
    """T0 = potřeba už existuje, T1 0–6 m, T2 6–12 m, T3 12–24 m, T4 24–60 m, nad 60 m žádný horizont."""
    if not months_to_need >= 0:  # záporné číslo i NaN
        raise ValueError(f"months_to_need={months_to_need} must be a number >= 0")
    for name, limit in HORIZONS:
        if months_to_need <= limit:
            return name
    return None


@dataclass(frozen=True)
class Scored:
    indexes: dict
    ops: float
    opc: float
    ap: float


def score(values: dict[str, float | None], n_sources: int, recency: float, reliability: float,
          consistent: bool) -> Scored:
    idx = {k: sub_index(values, fs) for k, fs in SUBFEATURES.items()}
    idx["DAI"] = dai(values, n_sources, recency, reliability, consistent)
    o = ops(idx)
    c = opc(values, n_sources, recency, reliability, consistent)
    return Scored(idx, o, c, ap(o, c))
