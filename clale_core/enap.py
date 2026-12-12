"""RHE 1.4 Economic Network Activation Protocol.

Offline, human-controlled preparation and verification. The module never sends
messages, signs contracts, executes payments or creates credits without a verified outcome.
"""
import math
import uuid

STAGES = (
    "DISCOVERED",
    "CONTACT_APPROVED",
    "INTEREST_VERIFIED",
    "OFFER_APPROVED",
    "CONTRACT_APPROVED",
    "REALIZED",
    "VERIFIED",
)
MODEL_VERSION = "enap-1.4.0"


def uid(*parts: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, "|".join(str(p) for p in parts))


def _num(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def economic_additional_value(realized, counterfactual, incremental_cost, friction_cost=0.0):
    realized = _num(realized, "realized")
    counterfactual = _num(counterfactual, "counterfactual")
    incremental = _num(incremental_cost, "incremental_cost")
    friction = _num(friction_cost, "friction_cost")
    if realized < 0 or counterfactual < 0 or incremental < 0 or friction < 0:
        raise ValueError("EAV inputs must be non-negative")
    return realized - counterfactual - incremental - friction


def create_protocol(con, structure_id: str, evidence_ids, approved_by=None,
                    approval_reference=None, model_version=MODEL_VERSION):
    evidence_ids = list(dict.fromkeys(str(x) for x in evidence_ids))
    if not evidence_ids:
        raise ValueError("evidence_ids is required")
    row = con.execute(
        "SELECT formation_status, has_predicted, legal_status, hard_constraints_pass "
        "FROM economic_structures WHERE id = %s",
        (structure_id,),
    ).fetchone()
    if not row:
        raise KeyError("unknown economic structure")
    if row["formation_status"] not in ("PROPOSED", "READY"):
        raise ValueError("activation protocol requires a proposed or ready structure")
    if row["has_predicted"] or row["legal_status"] != "PASS" or not row["hard_constraints_pass"]:
        raise ValueError("activation protocol is blocked by evidence or equilibrium constraints")
    missing = con.execute(
        "SELECT count(*) AS n FROM evidence_records WHERE id = ANY(%s)",
        (evidence_ids,),
    ).fetchone()["n"]
    if missing != len(evidence_ids):
        raise ValueError("evidence_ids contains an unknown evidence record")
    protocol_id = uid("enap", structure_id)
    con.execute(
        "INSERT INTO activation_protocols "
        "(id, structure_id, stage, status, model_version, approved_by, approval_reference, evidence_ids) "
        "VALUES (%s,%s,'DISCOVERED','PREPARING',%s,%s,%s,%s) "
        "ON CONFLICT (id) DO NOTHING",
        (protocol_id, structure_id, model_version, approved_by, approval_reference, evidence_ids),
    )
    con.commit()
    return str(protocol_id)


def record_event(con, protocol_id: str, stage: str, event_type: str, evidence_ids,
                 participant_entity_id=None, content_reference=None,
                 approved_by=None, approval_reference=None):
    if stage not in STAGES:
        raise ValueError("unknown activation stage")
    if stage == "DISCOVERED":
        raise ValueError("stage is not event-controlled")
    evidence_ids = list(dict.fromkeys(str(x) for x in evidence_ids))
    if not evidence_ids:
        raise ValueError("evidence_ids is required")
    if stage in ("CONTACT_APPROVED", "OFFER_APPROVED", "CONTRACT_APPROVED", "VERIFIED"):
        if not approved_by or not approval_reference:
            raise ValueError("human approval is required")
    missing = con.execute(
        "SELECT count(*) AS n FROM evidence_records WHERE id = ANY(%s)",
        (evidence_ids,),
    ).fetchone()["n"]
    if missing != len(evidence_ids):
        raise ValueError("evidence_ids contains an unknown evidence record")
    con.execute(
        "INSERT INTO activation_events "
        "(id, protocol_id, stage, event_type, participant_entity_id, content_reference, "
        "evidence_ids, approved_by, approval_reference, external_action_performed) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,FALSE)",
        (uid("event", protocol_id, stage, event_type, "|".join(evidence_ids)),
         protocol_id, stage, event_type, participant_entity_id, content_reference,
         evidence_ids, approved_by, approval_reference),
    )
    con.commit()
    return str(protocol_id)


def record_outcome(con, protocol_id: str, outcome_type: str, realized, counterfactual,
                   incremental_cost, friction_cost, currency, evidence_ids,
                   verified_by, approval_reference):
    eav = economic_additional_value(realized, counterfactual, incremental_cost, friction_cost)
    evidence_ids = list(dict.fromkeys(str(x) for x in evidence_ids))
    if not evidence_ids:
        raise ValueError("evidence_ids is required")
    protocol = con.execute(
        "SELECT stage, status FROM activation_protocols WHERE id = %s",
        (protocol_id,),
    ).fetchone()
    if not protocol or protocol["stage"] != "VERIFIED":
        raise ValueError("outcome requires a VERIFIED activation protocol")
    con.execute(
        "INSERT INTO activation_outcomes "
        "(id, protocol_id, economic_outcome_id, outcome_type, realized_value, counterfactual_value, "
        "incremental_cost, friction_cost, currency, verification_status, evidence_ids, verified_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'VERIFIED',%s,NOW())",
        (uid("outcome", protocol_id, outcome_type),
         protocol_id, uid("econ-outcome", protocol_id, outcome_type),
         outcome_type, realized, counterfactual, incremental_cost, friction_cost,
         currency.upper(), evidence_ids),
    )
    con.commit()
    return {"economic_outcome_id": str(uid("econ-outcome", protocol_id, outcome_type)),
            "economic_additional_value": eav}


def award_eac_v(con, protocol_id: str, contribution_id: str,
                contributor_entity_id: str, amount, share,
                approved_by: str, approval_reference: str, evidence_ids):
    amount = _num(amount, "amount")
    share = _num(share, "share")
    if amount <= 0 or not 0 < share <= 1:
        raise ValueError("credit amount and share are invalid")
    if not approved_by or not approval_reference:
        raise ValueError("human approval is required")
    evidence_ids = list(dict.fromkeys(str(x) for x in evidence_ids))
    if not evidence_ids:
        raise ValueError("evidence_ids is required")
    missing = con.execute(
        "SELECT count(*) AS n FROM evidence_records WHERE id = ANY(%s)",
        (evidence_ids,),
    ).fetchone()["n"]
    if missing != len(evidence_ids):
        raise ValueError("evidence_ids contains an unknown evidence record")
    con.execute(
        "INSERT INTO economic_activation_credits "
        "(id, contribution_id, credit_type, credit_amount, credit_status, contribution_share, "
        "approved_by, approval_reference, evidence_ids, methodology_version) "
        "VALUES (%s,%s,'EAC-V',%s,'VERIFIED',%s,%s,%s,%s,%s)",
        (uid("eac", protocol_id, contribution_id), contribution_id, amount, share,
         approved_by, approval_reference, evidence_ids, MODEL_VERSION),
    )
    con.commit()
