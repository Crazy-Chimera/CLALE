"""Research-Hacker Engine 1.0: skóre modulů RHE-04 až RHE-10 (čisté funkce, bez databáze).

Všechny dílčí signály jsou na škále 0–100. Váhy jsou ze specifikace RHE 1.0 a každá sada dává součet 1.
"""
import math
from dataclasses import dataclass

RIS_W = {"legal_relevance": 0.25, "sector_match": 0.20, "activity_match": 0.20, "size_match": 0.15,
         "time_proximity": 0.10, "evidence_quality": 0.10}
FDI_W = {"regulatory_signal": 0.25, "operational_signal": 0.20, "procurement_history": 0.15,
         "replacement_signal": 0.15, "sector_trend": 0.15, "supply_chain_signal": 0.10}
PFS_W = {"technical_match": 0.30, "economic_match": 0.25, "regulatory_fit": 0.15, "implementation_fit": 0.15,
         "supplier_availability": 0.15}
SCS_W = {"product_match": 0.25, "technical_capability": 0.20, "geographic_fit": 0.15, "track_record": 0.15,
         "certification": 0.10, "financial_reliability": 0.10, "data_confidence": 0.05}
SNS_W = {"demand_complementarity": 0.25, "supply_complementarity": 0.20, "geographic_proximity": 0.15,
         "regulatory_relevance": 0.15, "economic_feasibility": 0.15, "relationship_confidence": 0.10}
OPS_W = {"FDI": 0.20, "EPI": 0.15, "RIS": 0.15, "EGI": 0.15, "SNS": 0.15, "PFS": 0.10, "OPC": 0.10}
ALL_WEIGHTS = {"RIS": RIS_W, "FDI": FDI_W, "PFS": PFS_W, "SCS": SCS_W, "SNS": SNS_W, "OPS": OPS_W}

RELATIONSHIP_TYPES = ("SUPPLIES_TO", "BUYS_FROM", "PRODUCES", "INTEGRATES", "SERVICES", "FINANCES", "INSURES",
                      "CERTIFIES", "LOCATED_NEAR", "SHARES_CAPACITY_WITH", "REGULATORY_EXPOSURE_TO")
HORIZONS_M = ((6, "0-6"), (12, "6-12"), (24, "12-24"), (60, "24-60"))


def weighted(weights: dict[str, float], signals: dict[str, float]) -> float:
    missing = [k for k in weights if k not in signals]
    if missing:
        raise KeyError(f"missing signals: {missing}")
    for k in weights:
        if not 0 <= signals[k] <= 100:
            raise ValueError(f"{k}={signals[k]} is outside 0–100")
    return sum(w * signals[k] for k, w in weights.items())


# --- RHE-04 Regulatory Impact -------------------------------------------------------------
RS = ("RS0", "RS1", "RS2", "RS3", "RS4", "RS5")


def rs_class(regulation_adopted: bool, scope_identified: bool, entity_likely: bool, legal_conditions_met: bool,
             scope_evidence: bool, need_verified: bool) -> str:
    """RS0 signál → RS1 přijatý předpis → RS2 oblast působnosti → RS3 pravděpodobně dotčený podnik →
    RS4 potvrzený (jen s důkazem působnosti a splněnými právními podmínkami) → RS5 ověřená potřeba.
    Bez právní podmínky nebo bez důkazu je nejvýš RS3."""
    if not regulation_adopted:
        return "RS0"
    if not scope_identified:
        return "RS1"
    if not entity_likely:
        return "RS2"
    if not (legal_conditions_met and scope_evidence):
        return "RS3"
    return "RS5" if need_verified else "RS4"


# --- RHE-05 Future Demand -----------------------------------------------------------------
def horizon_bucket(months: float) -> str | None:
    if not months >= 0:  # záporné číslo i NaN
        raise ValueError(f"months={months} must be a number >= 0")
    for limit, name in HORIZONS_M:
        if months <= limit:
            return name
    return None


@dataclass(frozen=True)
class DemandPrediction:
    fdi: float
    horizon: str | None
    p_need: float
    p_purchase: float  # P(nákup) ≤ P(potřeba): nákup předpokládá potřebu


def predict_demand(signals: dict[str, float], months: float, p_purchase_given_need: float) -> DemandPrediction:
    if not 0 <= p_purchase_given_need <= 1:
        raise ValueError("p_purchase_given_need must be in 0–1")
    f = weighted(FDI_W, signals)
    p_need = f / 100
    return DemandPrediction(f, horizon_bucket(months), p_need, p_need * p_purchase_given_need)


# --- RHE-07 Supplier capacity classes -------------------------------------------------------
def capacity_class(publicly_declared: bool, references_documented: bool, confirmed_by_supplier: bool) -> str:
    """C0 jen veřejně deklarováno, C1 doloženo referencemi, C2 aktuální kapacitu potvrdil dodavatel.
    Jen confirmed_by_supplier dává C2."""
    if confirmed_by_supplier:
        return "C2"
    if references_documented:
        return "C1"
    if publicly_declared:
        return "C0"
    return "NONE"


VERIFIED_CAPACITY_CLASSES = ("C2",)


# --- RHE-08 Economic Gap ------------------------------------------------------------------
def egi(predicted_demand: float, capacities: list[tuple[str, float]]) -> float:
    """EGI na škále 0–100 = 100 · max(0, D − S) / max(D, 1), S = jen ověřená kapacita (C2) [GUESS v2]."""
    if not 0 <= predicted_demand < math.inf or not all(0 <= c < math.inf for _, c in capacities):
        raise ValueError("demand and capacities must be finite numbers >= 0")
    s = sum(c for cls, c in capacities if cls in VERIFIED_CAPACITY_CLASSES)
    return 100 * max(0.0, predicted_demand - s) / max(predicted_demand, 1.0)


@dataclass(frozen=True)
class SupplyHole:
    gap_units: float
    adjacent_verified_supply: float
    arbitrage_possible: bool
    needs_new_capacity: bool


def supply_hole(predicted_demand: float, local_c2: float, adjacent_c2: float) -> SupplyHole:
    """SHGA: detect a C2 supply hole and whether cross-region verified capacity can close it.

    This MVP deliberately reports units and availability instead of inventing a monetary model.
    Only C2 supplier assertions enter the verified local or adjacent capacity values.
    """
    for name, value in (("predicted_demand", predicted_demand),
                        ("local_c2", local_c2), ("adjacent_c2", adjacent_c2)):
        if not 0 <= value < math.inf:
            raise ValueError(f"{name} must be a finite number >= 0")
    gap = max(0.0, predicted_demand - local_c2)
    return SupplyHole(
        gap_units=gap,
        adjacent_verified_supply=adjacent_c2,
        arbitrage_possible=gap > 0 and adjacent_c2 > 0,
        needs_new_capacity=gap > 0 and adjacent_c2 <= 0,
    )


# --- RHE-10 Ranking + MOST gate ---------------------------------------------------------------
MOST_CHECKS = ("legal", "economic", "operational", "financial", "data_quality", "double_counting", "data_protection")


@dataclass(frozen=True)
class GateResult:
    status: str  # PASS / STOP / REVIEW
    failed: tuple[str, ...]


def most_gate(checks: dict[str, bool]) -> GateResult:
    missing = [c for c in MOST_CHECKS if c not in checks]
    if missing:
        raise KeyError(f"missing MOST checks: {missing}")
    failed = tuple(c for c in MOST_CHECKS if not checks[c])
    if "legal" in failed:
        return GateResult("STOP", failed)
    return GateResult("PASS" if not failed else "REVIEW", failed)


def ops(scores: dict[str, float]) -> float:
    return weighted(OPS_W, scores)


# --- RHE 1.1, oddíl IX: EOS, OPC, AP a pásma priority ---------------------------------------
EOS_W = {"FDI": 0.20, "EPI": 0.15, "RIS": 0.15, "EGI": 0.15, "SNS": 0.15, "PFS": 0.10, "SCS": 0.10}
ALL_WEIGHTS["EOS"] = EOS_W
BANDS = ((85.0, "P1"), (70.0, "P2"), (50.0, "P3"), (30.0, "P4"), (0.0, "P5"))
BLOCKED_BAND = "BLOCKED"


def eos(scores: dict[str, float]) -> float:
    """Economic Opportunity Score (0–100)."""
    return weighted(EOS_W, scores)


def activation_priority(eos_value: float, opc_value: float) -> float:
    """AP = EOS × OPC / 100. Obě vstupní hodnoty musí být konečná čísla 0–100, takže AP ≤ EOS."""
    for name, v in (("EOS", eos_value), ("OPC", opc_value)):
        if not 0 <= v <= 100:  # NaN podmínku nesplní
            raise ValueError(f"{name}={v} is outside 0–100")
    return eos_value * opc_value / 100


def priority_band(ap: float, blocked: bool) -> str:
    """Pásmo P1–P5 podle AP. Právní nepřípustnost nebo zásadní datový konflikt = BLOCKED bez ohledu na AP."""
    if blocked:
        return BLOCKED_BAND
    if not 0 <= ap <= 100:
        raise ValueError(f"AP={ap} is outside 0–100")
    return next(name for limit, name in BANDS if ap >= limit)


def equilibrium_status(gate: GateResult, major_data_conflict: bool) -> str:
    """MOST EQUILIBRIUM pro RHE 1.1: BLOCKED (právní STOP nebo zásadní datový konflikt), REVIEW, PASS."""
    if gate.status == "STOP" or major_data_conflict:
        return "BLOCKED"
    return gate.status


REGULATORY_STATUS = {"RS0": "UNKNOWN", "RS1": "UNKNOWN", "RS2": "POSSIBLE", "RS3": "LIKELY", "RS4": "CONFIRMED",
                     "RS5": "CONFIRMED"}
