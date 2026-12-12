import json
import sqlite3

import pytest

from clale_core import clale3, db


P = {
    "source_id": "TEST",
    "retrieved_at": "2026-12-12T00:00:00Z",
    "raw_record_hash": "e" * 64,
    "verification_status": "VERIFIED",
}


def _prediction(con, key, probability):
    db.put(con, "evidence_records", f"EV:{key}", P, entity_key="ENTITY", claim=f"prediction source {key}")
    db.put(con, "demand_predictions", key, {**P, "verification_status": "PREDICTED"},
           entity_key="ENTITY", demand_category="energy",
           predicted_need="energy", prediction_horizon="6-12", fdi=probability * 100,
           probability=probability, purchase_probability=probability / 2, model_version="test",
           label="PREDICTED", evidence_key=f"EV:{key}")


def _opportunity(con, key):
    db.put(con, "opportunities", key, {**P, "verification_status": "PREDICTED"},
           entity_key="ENTITY", ops=80, gate="PASS", label="PREDICTED")
    db.put(con, "evidence_records", f"EV:{key}", P, entity_key="ENTITY", claim=f"activation evidence {key}")


def test_gpi_uses_all_geographic_dimensions_and_bounds():
    signals = {key: 100.0 for key in clale3.GPI_WEIGHTS}
    assert clale3.geographic_potential(signals) == pytest.approx(100)
    signals["energy_access"] = 0.0
    assert clale3.geographic_potential(signals) == pytest.approx(100 * 6 / 7)
    with pytest.raises(KeyError):
        clale3.geographic_potential({"energy_access": 50})


def test_clale3_ops_uses_specified_formula():
    assert clale3.opportunity_score({name: 100.0 for name in clale3.OPPORTUNITY_WEIGHTS}) == pytest.approx(100)
    assert clale3.opportunity_score({name: 0.0 for name in clale3.OPPORTUNITY_WEIGHTS}) == 0


@pytest.mark.parametrize(("opportunities", "projects", "expected"), [(0, 3, 0), (6, 3, 2)])
def test_economic_synergy_multiplier(opportunities, projects, expected):
    assert clale3.economic_synergy_multiplier(opportunities, projects) == expected


def test_economic_synergy_multiplier_requires_originating_projects():
    with pytest.raises(ValueError):
        clale3.economic_synergy_multiplier(1, 0)


def test_esm_derives_only_from_verified_completed_projects(tmp_path):
    con = db.connect(str(tmp_path / "esm.db"))
    for key in ("ORIGIN", "NEW-1", "UNRELATED"):
        _opportunity(con, key)
    for stage in clale3.ACTIVATION_STAGES:
        clale3.record_activation_stage(con, "ORIGIN", stage, "EV:ORIGIN", P)
        clale3.record_activation_stage(con, "NEW-1", stage, "EV:NEW-1", P, origin_project_key="ORIGIN")
        clale3.record_activation_stage(con, "UNRELATED", stage, "EV:UNRELATED", P)
    clale3.record_verified_result(con, "RESULT-1", "ACT:NEW-1:VERIFIED", 100, "EV:NEW-1", P)
    clale3.record_verified_result(con, "RESULT-2", "ACT:UNRELATED:VERIFIED", 100, "EV:UNRELATED", P)
    assert clale3.economic_synergy_multiplier_for(con, ["ORIGIN"]) == 1
    with pytest.raises(ValueError, match="originating"):
        clale3.economic_synergy_multiplier_for(con, [])


def test_vai_only_counts_contiguous_verified_stages():
    assert clale3.activation_index([]) == 0
    assert clale3.activation_index(["CONTACT", "MEETING"]) == pytest.approx(200 / 7)
    with pytest.raises(ValueError, match="contiguous"):
        clale3.activation_index(["MEETING"])


def test_activation_requires_evidence_and_progression(tmp_path):
    con = db.connect(str(tmp_path / "clale3.db"))
    _opportunity(con, "OP-1")
    with pytest.raises(ValueError, match="verified evidence"):
        clale3.record_activation_stage(con, "OP-1", "CONTACT", "EV:OP-1",
                                       {**P, "verification_status": "PREDICTED"})
    with pytest.raises(ValueError, match="prior verified stages"):
        clale3.record_activation_stage(con, "OP-1", "OFFER", "EV:OP-1", P)

    for stage in clale3.ACTIVATION_STAGES:
        clale3.record_activation_stage(con, "OP-1", stage, "EV:OP-1", P)
    assert clale3.activation_index_for(con, "OP-1") == 100


def test_eac_requires_verified_result_human_approval_and_caps_allocations(tmp_path):
    con = db.connect(str(tmp_path / "credits.db"))
    _opportunity(con, "OP-1")
    for stage in clale3.ACTIVATION_STAGES:
        clale3.record_activation_stage(con, "OP-1", stage, "EV:OP-1", P)
    activation_key = "ACT:OP-1:VERIFIED"
    with pytest.raises(ValueError, match="verified evidence"):
        clale3.record_verified_result(con, "RESULT-1", activation_key, 100, "EV:OP-1",
                                      {**P, "verification_status": "PREDICTED"})
    clale3.record_verified_result(con, "RESULT-1", activation_key, 100, "EV:OP-1", P)

    clale3.award_credit(con, "RESULT-1", "ENTITY-A", 6000, 0.6, "reviewer", "approval-1", P)
    clale3.award_credit(con, "RESULT-1", "ENTITY-B", 4000, 0.4, "reviewer", "approval-2", P)
    assert tuple(con.execute(
        "SELECT SUM(amount), SUM(contribution_share) FROM economic_credits").fetchone()) == (10000, 1)

    with pytest.raises(sqlite3.IntegrityError, match="credits"):
        clale3.award_credit(con, "RESULT-1", "ENTITY-C", 1, 0.1, "reviewer", "approval-3", P)
    with pytest.raises(sqlite3.IntegrityError, match="credits"):
        clale3.award_credit(con, "RESULT-1", "ENTITY-A", 1, 0.1, "reviewer", "approval-4", P)


def test_rise_evaluates_verified_outcomes_without_auto_updating_model(tmp_path):
    con = db.connect(str(tmp_path / "rise.db"))
    _prediction(con, "DP-1", 0.8)
    _prediction(con, "DP-2", 0.2)
    clale3.record_prediction_outcome(con, "DP-1", True, "EV:DP-1", P)
    clale3.record_prediction_outcome(con, "DP-2", False, "EV:DP-2", P)
    feedback_provenance = {**P, "verification_status": "INFERRED"}

    result = clale3.evaluate_rise(con, 1, feedback_provenance)

    assert result["outcome_count"] == 2
    assert result["brier_score"] == pytest.approx(0.04)
    assert result["threshold_accuracy"] == 1
    assert result["model_update_applied"] is False
    persisted = db.current(con, "feedback_iterations")[0]
    assert json.loads(persisted["summary"]) == result
    assert con.execute("SELECT COUNT(*) FROM model_versions").fetchone()[0] == 0
    clale3.evaluate_rise(con, 1, feedback_provenance)
    assert len(db.history(con, "feedback_iterations", "RISE:1")) == 1


def test_model_update_requires_explicit_approval(tmp_path):
    con = db.connect(str(tmp_path / "model.db"))
    with pytest.raises(ValueError, match="verified approval"):
        clale3.record_approved_model_version(con, "fdi", {"weight": 0.5}, "reviewer", "approval",
                                             {**P, "verification_status": "INFERRED"})
    clale3.record_approved_model_version(con, "fdi", {"weight": 0.5}, "reviewer", "approval", P)
    version = db.current(con, "model_versions")[0]
    assert json.loads(version["params"])["approved_by"] == "reviewer"


def test_dashboard_snapshot_exposes_lifecycle_metrics(tmp_path):
    con = db.connect(str(tmp_path / "dashboard.db"))
    _prediction(con, "DP-1", 0.8)
    clale3.record_prediction_outcome(con, "DP-1", True, "EV:DP-1", P)

    dashboard = clale3.dashboard_snapshot(con)

    assert dashboard["counts"]["predictions"] == 1
    assert dashboard["counts"]["outcomes"] == 1
    assert dashboard["counts"]["verified_activations"] == 0
    assert dashboard["economic_credits_total"] == 0
    assert dashboard["latest_rise"] is None
