"""MOST VALUE 2.0: economic value, contribution attribution, DCI, EAC, ERC, K_AB, Phi and LVDE."""
import math
import uuid

CS_WEIGHTS = {"D": 0.25, "A": 0.25, "R": 0.20, "E": 0.15, "V": 0.15}
CONTRIBUTION_TYPES = (
    "C_DISC", "C_INT", "C_MATCH", "C_STRUCT", "C_TECH",
    "C_CAP", "C_EXEC", "C_RISK", "C_DATA", "C_VERIFY", "C_MAINT",
)
MODEL_VERSION = "most-value-2.0"


def uid(*parts):
    return uuid.uuid5(uuid.NAMESPACE_URL, "|".join(str(p) for p in parts))


def _unit(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} must be a finite number")
    value = float(value)
    if not 0 <= value <= 1:
        raise ValueError(f"{name} must be within 0 and 1")
    return value


def eav(realized, counterfactual, incremental_cost, friction_cost=0):
    values = (realized, counterfactual, incremental_cost, friction_cost)
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) or v < 0 for v in values):
        raise ValueError("EAV inputs must be finite and non-negative")
    return float(realized) - float(counterfactual) - float(incremental_cost) - float(friction_cost)


def eav_npv(cashflows, discount_rate):
    if isinstance(discount_rate, bool) or not isinstance(discount_rate, (int, float)):
        raise ValueError("discount_rate must be numeric")
    rate = float(discount_rate)
    if rate < 0:
        raise ValueError("discount_rate must be non-negative")
    total = 0.0
    for period, value in enumerate(cashflows):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ValueError("cashflows must be finite numbers")
        total += float(value) / ((1 + rate) ** period)
    return total


def contribution_score(values):
    missing = set(CS_WEIGHTS) - set(values)
    if missing:
        raise KeyError(f"missing contribution components: {sorted(missing)}")
    normalized = {k: _unit(values[k], k) for k in CS_WEIGHTS}
    return sum(CS_WEIGHTS[k] * normalized[k] for k in CS_WEIGHTS)


def contribution_shares(scores):
    if not scores:
        raise ValueError("at least one contribution score is required")
    for participant, score in scores.items():
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(float(score)) or float(score) < 0:
            raise ValueError("contribution scores must be finite and non-negative")
    total = sum(float(v) for v in scores.values())
    if total <= 0:
        raise ValueError("total contribution score must be positive")
    return {participant: float(score) / total for participant, score in scores.items()}


def evidence_confidence(strength, reliability, temporal_validity, level="E1"):
    if level not in ("E0", "E1", "E2", "E3", "E4"):
        raise ValueError("unknown evidence level")
    confidence = (_unit(strength, "strength") * _unit(reliability, "reliability")
                  * _unit(temporal_validity, "temporal_validity"))
    return confidence, level


def dci_score(duplicate_risk):
    risk = _unit(duplicate_risk, "duplicate_risk")
    return 1 - risk


def kab_score(duration, frequency, reliability, continuity, added_value):
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) or v < 0
           for v in (duration, frequency, added_value)):
        raise ValueError("K_AB inputs must be finite and non-negative")
    r = _unit(reliability, "reliability")
    c = _unit(continuity, "continuity")
    components = (min(1, float(duration) / 60), min(1, float(frequency) / 12),
                  r, c, min(1, float(added_value)))
    return 100 * sum(components) / 5


def phi_value(verified_eac, verified_erc, average_kab, node_count, diversity, resilience):
    numbers = (verified_eac, verified_erc, node_count)
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) or v < 0
           for v in numbers):
        raise ValueError("Phi inputs must be finite and non-negative")
    average_kab = _unit(float(average_kab) / 100, "average_kab")
    diversity = _unit(diversity, "diversity")
    resilience = _unit(resilience, "resilience")
    return float(verified_eac) + float(verified_erc) + (float(node_count) * average_kab
                                                         * (0.5 + 0.5 * (diversity + resilience)))


def most_value_gate(checks):
    required = ("legal_admissible", "consent_complete", "data_authorized",
                "conflict_of_interest_clear", "evidence_conflict_free", "duplicate_free")
    missing = set(required) - set(checks)
    if missing:
        raise KeyError(f"missing MOST VALUE checks: {sorted(missing)}")
    if not all(isinstance(checks[k], bool) for k in required):
        raise ValueError("MOST VALUE checks must be boolean")
    blocked = not checks["legal_admissible"] or not checks["consent_complete"] or not checks["data_authorized"]
    blocked = blocked or not checks["conflict_of_interest_clear"] or not checks["evidence_conflict_free"]
    blocked = blocked or not checks["duplicate_free"]
    if blocked:
        return "BLOCKED"
    return "PASS"


def latent_value_index(demand, supply, connection, value):
    inputs = (demand, supply, connection, value)
    return 100 * sum(_unit(v, name) for v, name in zip(inputs, ("demand", "supply", "connection", "value"))) / 4
