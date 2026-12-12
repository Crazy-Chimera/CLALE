"""Profil subjektu (RHE 1.0, RHE-03): EPI, ECI, EDI, UCI, DAI a OPC.

Dílčí vstupy indexů jsou na škále 0–100 a mají stejné váhy [GUESS]. Chybějící vstup se neodhaduje:
z průměru vypadne a sníží úplnost, tedy DAI i OPC. Index bez jediného vstupu je UNKNOWN (None).
UCI je vždy predikční veličina (štítek PREDICTED), skutečnou kapacitu potvrzuje dodavatel.
"""
SUBFEATURES: dict[str, tuple[str, ...]] = {
    "EPI": ("epi_size", "epi_turnover", "epi_employees", "epi_capacity", "epi_location", "epi_sector",
            "epi_investment", "epi_technology", "epi_suppliers", "epi_public_info"),
    "ECI": ("eci_product_range", "eci_certifications", "eci_capacity", "eci_references"),
    "EDI": ("edi_operational_need", "edi_growth", "edi_regulatory_exposure"),
    "UCI": ("uci_capacity_free", "uci_storage", "uci_byproducts"),
}
ALL_FEATURES = tuple(f for fs in SUBFEATURES.values() for f in fs)


def _check_range(name: str, v: float) -> float:
    if not 0 <= v <= 100:
        raise ValueError(f"{name}={v} is outside 0–100")
    return v


def sub_index(values: dict[str, float | None], features: tuple[str, ...]) -> float | None:
    present = [_check_range(f, values[f]) for f in features if values.get(f) is not None]
    return sum(present) / len(present) if present else None


def completeness(values: dict[str, float | None]) -> float:
    return sum(values.get(f) is not None for f in ALL_FEATURES) / len(ALL_FEATURES)


def _check_unit(**kw: float) -> None:
    for name, v in kw.items():
        if not 0 <= v <= 1:
            raise ValueError(f"{name}={v} is outside 0–1")


def dai(values: dict[str, float | None], n_sources: int, recency: float, reliability: float,
        consistent: bool) -> float:
    """Data Availability Index: průměr úplnosti, počtu zdrojů (3+ = plně), aktuálnosti, důvěryhodnosti
    a konzistence, vše 0–1, výsledek 0–100."""
    _check_unit(recency=recency, reliability=reliability)
    parts = (completeness(values), min(1.0, n_sources / 3), recency, reliability, 1.0 if consistent else 0.0)
    return 100 * sum(parts) / len(parts)


def opc(values: dict[str, float | None], n_sources: int, recency: float, reliability: float,
        consistent: bool) -> float:
    """Opportunity Confidence: součin, ne průměr. Chybějící nebo rozporná složka sníží výsledek násobně,
    takže slabé místo nejde vyvážit jinou silnou složkou. Rozpor mezi zdroji = polovina."""
    _check_unit(recency=recency, reliability=reliability)
    if n_sources == 0:
        return 0.0
    conflict_penalty = 1.0 if consistent else 0.5
    return 100 * completeness(values) * min(1.0, n_sources / 3) * recency * reliability * conflict_penalty


def profile(values: dict[str, float | None], n_sources: int, recency: float, reliability: float,
            consistent: bool) -> dict[str, float | None]:
    idx = {k: sub_index(values, fs) for k, fs in SUBFEATURES.items()}
    idx["DAI"] = dai(values, n_sources, recency, reliability, consistent)
    idx["OPC"] = opc(values, n_sources, recency, reliability, consistent)
    return idx
