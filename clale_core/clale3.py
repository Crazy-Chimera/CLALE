"""Deterministic CLALE 3.0 scoring, activation, credit, and feedback primitives."""
import hashlib
import json
import math

from . import db, rhe
from .schema import ACTIVATION_STAGES

GPI_WEIGHTS = {
    "industrial_infrastructure": 1 / 7,
    "energy_access": 1 / 7,
    "transport_access": 1 / 7,
    "supplier_proximity": 1 / 7,
    "labor_availability": 1 / 7,
    "investment_programs": 1 / 7,
    "cross_border_links": 1 / 7,
}
OPPORTUNITY_WEIGHTS = {
    "EPI": 0.20,
    "RSP": 0.20,
    "FDI": 0.25,
    "GPI": 0.10,
    "DAI": 0.10,
    "UCI": 0.15,
}
OUTCOME_VALUES = {"ACTUALIZED": 1.0, "NOT_ACTUALIZED": 0.0}


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode("utf-8")).hexdigest()


def geographic_potential(signals: dict[str, float]) -> float:
    """GPI, using an equal-weight MVP baseline over the seven geographic dimensions."""
    return rhe.weighted(GPI_WEIGHTS, signals)


def opportunity_score(scores: dict[str, float]) -> float:
    """CLALE 3.0 OPS formula; kept separate from RHE 1.x scoring."""
    return rhe.weighted(OPPORTUNITY_WEIGHTS, scores)


def economic_synergy_multiplier(verified_new_opportunities: int, origin_projects: int) -> float:
    """Verified new opportunities generated per originating project."""
    if type(verified_new_opportunities) is not int or verified_new_opportunities < 0:
        raise ValueError("verified_new_opportunities must be a non-negative integer")
    if type(origin_projects) is not int or origin_projects <= 0:
        raise ValueError("origin_projects must be a positive integer")
    return verified_new_opportunities / origin_projects


def economic_synergy_multiplier_for(con, originating_project_keys) -> float:
    """Derive ESM only from distinct opportunities with a verified result."""
    origins = set(originating_project_keys)
    if not origins:
        raise ValueError("at least one originating project is required")
    rows = con.execute(f"""
        SELECT DISTINCT a.opportunity_key
        FROM economic_results r
        JOIN activations a ON a.key = r.activation_key
          AND a.version = (SELECT MAX(ax.version) FROM activations ax WHERE ax.key = a.key)
        JOIN opportunities o ON o.key = a.opportunity_key
          AND o.version = (SELECT MAX(ox.version) FROM opportunities ox WHERE ox.key = o.key)
        JOIN evidence_current ea ON ea.key = a.evidence_key
          AND ea.entity_key = o.entity_key AND ea.verification_status = 'VERIFIED'
        JOIN evidence_current er ON er.key = r.evidence_key
          AND er.entity_key = o.entity_key AND er.verification_status = 'VERIFIED'
        WHERE r.version = (SELECT MAX(rx.version) FROM economic_results rx WHERE rx.key = r.key)
          AND r.verification_status = 'VERIFIED'
          AND a.stage = 'VERIFIED' AND a.verification_status = 'VERIFIED' AND o.gate <> 'STOP'
          AND a.origin_project_key IN ({','.join('?' for _ in origins)})
    """, tuple(sorted(origins))).fetchall()
    new_opportunities = {row["opportunity_key"] for row in rows} - origins
    return len(new_opportunities) / len(origins)


def activation_index(verified_stages) -> float:
    """VAI from contiguous, evidenced activation stages; no evidence means zero."""
    stages = set(verified_stages)
    unknown = stages - set(ACTIVATION_STAGES)
    if unknown:
        raise ValueError(f"unknown activation stages: {sorted(unknown)}")
    completed = 0
    for stage in ACTIVATION_STAGES:
        if stage not in stages:
            break
        completed += 1
    if stages != set(ACTIVATION_STAGES[:completed]):
        raise ValueError("verified activation stages must be contiguous")
    return 100 * completed / len(ACTIVATION_STAGES)


def record_activation_stage(con, opportunity_key: str, stage: str, evidence_key: str, provenance: dict,
                            origin_project_key: str | None = None) -> int:
    if stage not in ACTIVATION_STAGES:
        raise ValueError(f"unknown activation stage: {stage}")
    if provenance.get("verification_status") != "VERIFIED":
        raise ValueError("activation stage requires verified evidence")
    index = ACTIVATION_STAGES.index(stage)
    current = con.execute(
        "SELECT stage FROM activations WHERE opportunity_key = ? "
        "AND version = (SELECT MAX(a2.version) FROM activations a2 WHERE a2.key = activations.key) "
        "AND verification_status = 'VERIFIED'", (opportunity_key,)
    ).fetchall()
    completed = {row["stage"] for row in current}
    if any(required not in completed for required in ACTIVATION_STAGES[:index]):
        raise ValueError(f"activation stage {stage} requires all prior verified stages")
    origins = {row["origin_project_key"] for row in con.execute(
        "SELECT origin_project_key FROM activations WHERE opportunity_key = ? "
        "AND version = (SELECT MAX(a2.version) FROM activations a2 WHERE a2.key = activations.key)",
        (opportunity_key,)
    ).fetchall() if row["origin_project_key"]}
    if origins and origin_project_key not in origins:
        raise ValueError("activation origin project cannot change between stages")
    key = f"ACT:{opportunity_key}:{stage}"
    latest = con.execute(
        "SELECT version, raw_record_hash, evidence_key, origin_project_key FROM activations "
        "WHERE key = ? ORDER BY version DESC LIMIT 1", (key,)
    ).fetchone()
    if (latest and latest["raw_record_hash"] == provenance["raw_record_hash"]
            and latest["evidence_key"] == evidence_key
            and latest["origin_project_key"] == origin_project_key):
        return latest["version"]
    return db.put(con, "activations", key, provenance, opportunity_key=opportunity_key, stage=stage,
                  origin_project_key=origin_project_key, evidence_key=evidence_key)


def activation_index_for(con, opportunity_key: str) -> float:
    current = con.execute(
        "SELECT a.stage FROM activations a "
        "JOIN opportunities o ON o.key = a.opportunity_key "
        " AND o.version = (SELECT MAX(ox.version) FROM opportunities ox WHERE ox.key = o.key) "
        "JOIN evidence_current e ON e.key = a.evidence_key AND e.entity_key = o.entity_key "
        " AND e.verification_status = 'VERIFIED' "
        "WHERE a.opportunity_key = ? AND o.gate <> 'STOP' AND a.verification_status = 'VERIFIED' "
        "AND a.version = (SELECT MAX(a2.version) FROM activations a2 WHERE a2.key = a.key)",
        (opportunity_key,)
    ).fetchall()
    return activation_index(row["stage"] for row in current)


def record_verified_result(con, result_key: str, activation_key: str, value: float, evidence_key: str,
                           provenance: dict) -> int:
    if provenance.get("verification_status") != "VERIFIED":
        raise ValueError("economic result requires verified evidence")
    if not math.isfinite(value) or value <= 0:
        raise ValueError("verified economic value must be finite and positive")
    activation = con.execute(
        "SELECT stage FROM activations WHERE key = ? AND version = "
        "(SELECT MAX(version) FROM activations WHERE key = ?)",
        (activation_key, activation_key)
    ).fetchone()
    if not activation or activation["stage"] != "VERIFIED":
        raise ValueError("economic result requires a verified activation")
    return db.put(con, "economic_results", result_key, provenance,
                  activation_key=activation_key, value=value, evidence_key=evidence_key)


def award_credit(con, result_key: str, contributor_key: str, amount: float, contribution_share: float,
                 approved_by: str, approval_reference: str, provenance: dict) -> int:
    """Append an approved EAC allocation; the database enforces value and share caps."""
    if provenance.get("verification_status") != "VERIFIED":
        raise ValueError("economic credit requires verified provenance")
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("credit amount must be finite and positive")
    if not math.isfinite(contribution_share) or not 0 < contribution_share <= 1:
        raise ValueError("contribution_share must be in (0, 1]")
    if not contributor_key.strip() or not approved_by.strip() or not approval_reference.strip():
        raise ValueError("contributor and human approval references are required")
    return db.put(con, "economic_credits", f"CREDIT:{result_key}:{contributor_key}", provenance,
                  result_key=result_key, amount=amount, contributor_key=contributor_key,
                  contribution_share=contribution_share, approved_by=approved_by,
                  approval_reference=approval_reference)


def record_prediction_outcome(con, prediction_key: str, actualized: bool, evidence_key: str,
                              provenance: dict) -> int:
    if provenance.get("verification_status") != "VERIFIED":
        raise ValueError("prediction outcome requires verified evidence")
    if type(actualized) is not bool:
        raise ValueError("actualized must be a boolean")
    prediction = con.execute(
        "SELECT 1 FROM demand_predictions WHERE key = ? AND version = "
        "(SELECT MAX(version) FROM demand_predictions WHERE key = ?)",
        (prediction_key, prediction_key)
    ).fetchone()
    if not prediction:
        raise KeyError(f"unknown demand prediction {prediction_key}")
    outcome = "ACTUALIZED" if actualized else "NOT_ACTUALIZED"
    return db.put(con, "prediction_outcomes", f"OUTCOME:{prediction_key}", provenance,
                  prediction_key=prediction_key, outcome=outcome, evidence_key=evidence_key)


def evaluate_rise(con, iteration: int, provenance: dict) -> dict:
    """Score realized predictions and persist feedback without silently changing model parameters."""
    if type(iteration) is not int or iteration < 1:
        raise ValueError("iteration must be a positive integer")
    if not provenance.get("source_id") or not provenance.get("retrieved_at"):
        raise ValueError("RISE feedback requires source provenance")
    rows = con.execute("""
        SELECT p.key, p.probability, o.outcome
        FROM demand_predictions p
        JOIN prediction_outcomes o ON o.prediction_key = p.key
        WHERE p.version = (SELECT MAX(px.version) FROM demand_predictions px WHERE px.key = p.key)
          AND o.version = (SELECT MAX(ox.version) FROM prediction_outcomes ox WHERE ox.key = o.key)
          AND o.verification_status = 'VERIFIED'
    """).fetchall()
    if not rows:
        raise ValueError("RISE requires at least one prediction with a verified outcome")
    samples = []
    for row in rows:
        probability = row["probability"]
        if not math.isfinite(probability) or not 0 <= probability <= 1:
            raise ValueError(f"invalid probability for prediction {row['key']}")
        if row["outcome"] not in OUTCOME_VALUES:
            raise ValueError(f"unsupported outcome for prediction {row['key']}: {row['outcome']}")
        actual = OUTCOME_VALUES[row["outcome"]]
        samples.append((probability, actual))
    summary = {
        "iteration": iteration,
        "outcome_count": len(samples),
        "brier_score": sum((p - y) ** 2 for p, y in samples) / len(samples),
        "threshold_accuracy": sum((p >= 0.5) == bool(y) for p, y in samples) / len(samples),
        "model_update_applied": False,
    }
    summary_json = json.dumps(summary, sort_keys=True, separators=(",", ":"))
    feedback_provenance = {
        **provenance,
        "raw_record_hash": _digest({
            "summary": summary,
            "outcomes": [(row["key"], row["outcome"]) for row in rows],
        }),
        "verification_status": "UNVERIFIED",
    }
    key = f"RISE:{iteration}"
    latest = con.execute(
        "SELECT raw_record_hash FROM feedback_iterations WHERE key = ? ORDER BY version DESC LIMIT 1", (key,)
    ).fetchone()
    if not latest or latest["raw_record_hash"] != feedback_provenance["raw_record_hash"]:
        db.put(con, "feedback_iterations", key, feedback_provenance, iteration=iteration, summary=summary_json)
    return summary


def record_approved_model_version(con, name: str, params: dict, approved_by: str,
                                  approval_reference: str, provenance: dict) -> int:
    if provenance.get("verification_status") != "VERIFIED":
        raise ValueError("model version requires verified approval provenance")
    if not name.strip() or not approved_by.strip() or not approval_reference.strip():
        raise ValueError("model name and approval references are required")
    version_params = json.dumps(
        {"parameters": params, "approved_by": approved_by, "approval_reference": approval_reference},
        sort_keys=True, separators=(",", ":"))
    return db.put(con, "model_versions", name, provenance, name=name, params=version_params)


def dashboard_snapshot(con) -> dict:
    """Return a machine-readable CLALE 3.0 overview for dashboards and scheduled reports."""
    current_counts = {
        "entities": "entities",
        "opportunities": "opportunities",
        "predictions": "demand_predictions",
        "outcomes": "prediction_outcomes",
        "credits": "economic_credits",
        "feedback_iterations": "feedback_iterations",
    }
    counts = {}
    for metric, table in current_counts.items():
        counts[metric] = con.execute(
            f"SELECT COUNT(*) FROM {table} t WHERE t.version = "
            f"(SELECT MAX(x.version) FROM {table} x WHERE x.key = t.key)"
        ).fetchone()[0]
    counts["verified_activations"] = con.execute(
        "SELECT COUNT(*) FROM activations a "
        "JOIN opportunities o ON o.key = a.opportunity_key "
        " AND o.version = (SELECT MAX(ox.version) FROM opportunities ox WHERE ox.key = o.key) "
        "JOIN evidence_current e ON e.key = a.evidence_key AND e.entity_key = o.entity_key "
        " AND e.verification_status = 'VERIFIED' "
        "WHERE a.stage = 'VERIFIED' AND o.gate <> 'STOP' "
        "AND a.verification_status = 'VERIFIED' "
        "AND a.version = (SELECT MAX(x.version) FROM activations x WHERE x.key = a.key)"
    ).fetchone()[0]
    counts["verified_results"] = con.execute(
        "SELECT COUNT(*) FROM economic_results r "
        "JOIN activations a ON a.key = r.activation_key "
        " AND a.version = (SELECT MAX(ax.version) FROM activations ax WHERE ax.key = a.key) "
        "JOIN opportunities o ON o.key = a.opportunity_key "
        " AND o.version = (SELECT MAX(ox.version) FROM opportunities ox WHERE ox.key = o.key) "
        "JOIN evidence_current ea ON ea.key = a.evidence_key AND ea.entity_key = o.entity_key "
        " AND ea.verification_status = 'VERIFIED' "
        "JOIN evidence_current er ON er.key = r.evidence_key AND er.entity_key = o.entity_key "
        " AND er.verification_status = 'VERIFIED' "
        "WHERE o.gate <> 'STOP' AND a.stage = 'VERIFIED' AND a.verification_status = 'VERIFIED' "
        "AND r.verification_status = 'VERIFIED' "
        "AND r.version = (SELECT MAX(x.version) FROM economic_results x WHERE x.key = r.key)"
    ).fetchone()[0]
    credit_total = con.execute(
        "SELECT COALESCE(SUM(c.amount), 0) FROM economic_credits c "
        "JOIN economic_results r ON r.key = c.result_key "
        " AND r.version = (SELECT MAX(rx.version) FROM economic_results rx WHERE rx.key = r.key) "
        "JOIN activations a ON a.key = r.activation_key "
        " AND a.version = (SELECT MAX(ax.version) FROM activations ax WHERE ax.key = a.key) "
        "JOIN opportunities o ON o.key = a.opportunity_key "
        " AND o.version = (SELECT MAX(ox.version) FROM opportunities ox WHERE ox.key = o.key) "
        "JOIN evidence_current ea ON ea.key = a.evidence_key AND ea.entity_key = o.entity_key "
        " AND ea.verification_status = 'VERIFIED' "
        "JOIN evidence_current er ON er.key = r.evidence_key AND er.entity_key = o.entity_key "
        " AND er.verification_status = 'VERIFIED' "
        "WHERE c.version = (SELECT MAX(x.version) FROM economic_credits x WHERE x.key = c.key) "
        "AND o.gate <> 'STOP' AND a.stage = 'VERIFIED' AND a.verification_status = 'VERIFIED' "
        "AND r.verification_status = 'VERIFIED'"
    ).fetchone()[0]
    latest = con.execute(
        "SELECT summary FROM feedback_iterations f WHERE f.version = "
        "(SELECT MAX(x.version) FROM feedback_iterations x WHERE x.key = f.key) "
        "ORDER BY f.iteration DESC LIMIT 1"
    ).fetchone()
    return {
        "counts": counts,
        "economic_credits_total": credit_total,
        "latest_rise": json.loads(latest["summary"]) if latest else None,
    }
