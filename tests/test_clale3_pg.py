import json
from pathlib import Path

import psycopg
import pytest

from clale_core import ciod


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "SYNTHETIC"


def test_postgres_clale3_migration_and_verified_lifecycle(pg_db):
    ciod.run(pg_db, ciod.load_world(str(DATA)))
    opportunity = pg_db.execute("""
        SELECT o.id AS opportunity_id, o.primary_entity_id, e.id AS evidence_id
        FROM opportunities o
        JOIN evidence_records e ON e.entity_id = o.primary_entity_id
          AND e.verification_status = 'VERIFIED'
        LIMIT 1
    """).fetchone()
    assert opportunity

    origin_opportunity = pg_db.execute(
        "SELECT id FROM opportunities WHERE id <> %s LIMIT 1",
        (opportunity["opportunity_id"],)
    ).fetchone()
    assert origin_opportunity
    for stage in ("CONTACT", "MEETING", "OFFER", "ORDER", "CONTRACT", "REALIZED", "VERIFIED"):
        pg_db.execute("""INSERT INTO economic_activations
            (opportunity_id, originating_project_id, stage, verification_status, evidence_ids)
            VALUES (%s, %s, %s, 'VERIFIED', %s)""",
                      (opportunity["opportunity_id"], origin_opportunity["id"], stage,
                       [opportunity["evidence_id"]]))
    vai = pg_db.execute("SELECT vai_score FROM opportunity_activation_index WHERE opportunity_id = %s",
                        (opportunity["opportunity_id"],)).fetchone()["vai_score"]
    assert vai == 100

    activation = pg_db.execute("""SELECT id FROM economic_activations
        WHERE opportunity_id = %s AND stage = 'VERIFIED'""",
                               (opportunity["opportunity_id"],)).fetchone()["id"]
    result = pg_db.execute("""INSERT INTO economic_results
        (activation_id, verified_value, currency, evidence_ids, verified_by)
        VALUES (%s, 100000, 'EUR', %s, 'reviewer') RETURNING id""",
                           (activation, [opportunity["evidence_id"]])).fetchone()["id"]
    source_record_id = pg_db.execute(
        "SELECT source_record_id FROM evidence_records WHERE id = %s",
        (opportunity["evidence_id"],)
    ).fetchone()["source_record_id"]
    network_id = pg_db.execute(
        "INSERT INTO synergy_networks (network_name) VALUES ('CLALE 3 test') RETURNING id"
    ).fetchone()["id"]
    esm = pg_db.execute("""INSERT INTO economic_synergy_assessments
        (network_id, verified_new_opportunity_ids, originating_project_ids, source_record_ids)
        VALUES (%s, %s, %s, %s) RETURNING esm_score""",
                        (network_id, [opportunity["opportunity_id"]], [origin_opportunity["id"]],
                         [source_record_id])).fetchone()["esm_score"]
    assert esm == 1
    pg_db.execute("""INSERT INTO economic_credits
        (result_id, contributor_entity_id, amount, contribution_share, approved_by,
         approval_reference, evidence_ids)
        VALUES (%s, %s, 500, 0.6, 'reviewer', 'approval-1', %s)""",
                  (result, opportunity["primary_entity_id"], [opportunity["evidence_id"]]))

    other_entity = pg_db.execute("SELECT id FROM entities WHERE id <> %s LIMIT 1",
                                 (opportunity["primary_entity_id"],)).fetchone()["id"]
    with pytest.raises(psycopg.Error, match="credits"):
        pg_db.execute("""INSERT INTO economic_credits
            (result_id, contributor_entity_id, amount, contribution_share, approved_by,
             approval_reference, evidence_ids)
            VALUES (%s, %s, 500, 0.5, 'reviewer', 'approval-2', %s)""",
                      (result, other_entity, [opportunity["evidence_id"]]))
    pg_db.rollback()

    prediction = pg_db.execute("SELECT id FROM demand_predictions WHERE entity_id = %s LIMIT 1",
                               (opportunity["primary_entity_id"],)).fetchone()
    assert prediction
    pg_db.execute("""INSERT INTO prediction_outcomes
        (prediction_id, actualized, evidence_ids, verified_by)
        VALUES (%s, TRUE, %s, 'reviewer')""",
                  (prediction["id"], [opportunity["evidence_id"]]))
    pg_db.execute("""INSERT INTO feedback_iterations
        (iteration, model_version, input_prediction_ids, outcome_count, metrics)
        VALUES (1, 'rhe-1.1', %s, 1, %s)""",
                  ([prediction["id"]], json.dumps({"model_update_applied": False, "brier_score": 0.1})))
    with pytest.raises(psycopg.Error, match="append-only"):
        pg_db.execute("DELETE FROM feedback_iterations")
    pg_db.rollback()


def test_postgres_credit_requires_verified_activation(pg_db):
    with pytest.raises(psycopg.Error):
        pg_db.execute("""INSERT INTO economic_results
            (activation_id, verified_value, currency, evidence_ids, verified_by)
            VALUES (%s, 100, 'EUR', %s, 'reviewer')""",
                      ("00000000-0000-0000-0000-000000000001",
                       ["00000000-0000-0000-0000-000000000002"]))
    pg_db.rollback()
