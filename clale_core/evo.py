"""CLALE RHE 1.5 Economic Value Orchestrator (EVO). Offline deterministic MVP."""
import math
import uuid

MODEL_VERSION = "evo-1.5.0"
LVI_WEIGHTS = {"demand": 0.20, "supply": 0.20, "regulatory": 0.15,
               "complementarity": 0.15, "geography": 0.15, "activation": 0.15}


def uid(*parts):
    return uuid.uuid5(uuid.NAMESPACE_URL, "|".join(str(p) for p in parts))


def _score(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} must be a finite number")
    value = float(value)
    if not 0 <= value <= 100:
        raise ValueError(f"{name} must be within 0 and 100")
    return value


def latent_value_index(signals):
    missing = set(LVI_WEIGHTS) - set(signals)
    if missing:
        raise KeyError(f"missing LVI components: {sorted(missing)}")
    return sum(LVI_WEIGHTS[k] * _score(signals[k], k) for k in LVI_WEIGHTS)


def unused_capacity(total_usable, available):
    if isinstance(total_usable, bool) or isinstance(available, bool):
        raise ValueError("capacity values must be numeric")
    for name, value in (("total_usable", total_usable), ("available", available)):
        if not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) < 0:
            raise ValueError(f"{name} must be finite and non-negative")
    if available > total_usable:
        raise ValueError("available capacity cannot exceed usable capacity")
    if float(total_usable) == 0:
        return 0.0
    return 100 * float(available) / float(total_usable)


def economic_complementarity(product_fit, capacity_fit, market_fit, timing_fit):
    values = (product_fit, capacity_fit, market_fit, timing_fit)
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v))
           or not 0 <= float(v) <= 1 for v in values):
        raise ValueError("ECI components must be finite numbers within 0 and 1")
    return float(product_fit) * float(capacity_fit) * float(market_fit) * float(timing_fit)


def activation_probability(readiness, regulatory_admissible, contract_ready,
                          financial_available, timing_ready):
    values = (readiness, contract_ready, financial_available, timing_ready)
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v))
           or not 0 <= float(v) <= 1 for v in values):
        raise ValueError("EAP components must be finite numbers within 0 and 1")
    if not isinstance(regulatory_admissible, bool):
        raise ValueError("regulatory_admissible must be boolean")
    if not regulatory_admissible:
        return 0.0
    return float(readiness) * float(contract_ready) * float(financial_available) * float(timing_ready)


def opportunity_priority(lvi, eap, opc, most_score, regulatory_admissible=True):
    for name, value in (("lvi", lvi), ("opc", opc), ("most_score", most_score)):
        _score(value, name)
    if not isinstance(eap, (int, float)) or isinstance(eap, bool) or not math.isfinite(float(eap)):
        raise ValueError("eap must be finite")
    if not 0 <= float(eap) <= 1:
        raise ValueError("eap must be within 0 and 1")
    if not isinstance(regulatory_admissible, bool):
        raise ValueError("regulatory_admissible must be boolean")
    if not regulatory_admissible:
        return 0.0
    return float(lvi) * float(eap) * float(opc) * float(most_score) / 10000


def market_gap_index(demand_gap, supply_availability, connectivity, activation_feasibility):
    values = (demand_gap, supply_availability, connectivity, activation_feasibility)
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v))
           or not 0 <= float(v) <= 1 for v in values):
        raise ValueError("MGI components must be finite numbers within 0 and 1")
    return float(demand_gap) * float(supply_availability) * float(connectivity) * float(activation_feasibility)


def portfolio_category(lvi, eap, uncertainty=0.0, regulatory_driven=False, latent_network=False):
    lvi = _score(lvi, "lvi")
    if not 0 <= eap <= 1:
        raise ValueError("eap must be within 0 and 1")
    if not 0 <= uncertainty <= 1:
        raise ValueError("uncertainty must be within 0 and 1")
    if uncertainty >= 0.7:
        return "High Uncertainty"
    if regulatory_driven:
        return "Regulatory Driven"
    if latent_network:
        return "Latent Network"
    if eap >= 0.8 and lvi >= 70:
        return "Immediate"
    if eap >= 0.5:
        return "Near Future"
    return "Strategic"


def rank_opportunities(opportunities):
    if not isinstance(opportunities, list):
        raise ValueError("opportunities must be a list")
    return sorted(opportunities, key=lambda item: (-float(item["eop"]), str(item["id"])))
