import uuid

import pytest

from clale_core import enap


def _insert_structure_and_evidence(pg_db):
    ds = uuid.uuid5(uuid.NAMESPACE_URL, "ds:enap")
    pg_db.execute(
        "INSERT INTO data_sources (id, source_name, source_type, base_url) "
        "VALUES (%s,'ENAP test','TEST','synthetic://enap') ON CONFLICT DO NOTHING",
        (ds,),
    )
    sr = uuid.uuid5(uuid.NAMESPACE_URL, "sr:enap")
    pg_db.execute(
        "INSERT INTO source_records (id, source_id, external_id, record_type, raw_data, content_hash) "
        "VALUES (%s,%s,'test','test','{}','" + "0" * 64 + "') ON CONFLICT DO NOTHING",
        (sr, ds),
    )
    entity = uuid.uuid5(uuid.NAMESPACE_URL, "entity:enap")
    pg_db.execute(
        "INSERT INTO entities (id, legal_name, country_code, entity_type, entity_status) "
        "VALUES (%s,'SYNTHETIC ENAP','CZ','S','ACTIVE') ON CONFLICT DO NOTHING",
        (entity,),
    )
    evidence = uuid.uuid5(uuid.NAMESPACE_URL, "evidence:enap")
    pg_db.execute(
        "INSERT INTO evidence_records "
        "(id, entity_id, source_record_id, evidence_type, claim, verification_status) "
        "VALUES (%s,%s,%s,'test','verified test evidence','VERIFIED') ON CONFLICT DO NOTHING",
        (evidence, entity, sr),
    )
    structure = uuid.uuid5(uuid.NAMESPACE_URL, "structure:enap")
    pg_db.execute(
        "INSERT INTO economic_structures "
        "(id, structure_type, variant, structure_name, formation_status, legal_status, "
        "hard_constraints_pass, in_pareto, has_predicted, estimated_network_value, stability_score, "
        "nfs_band, synthetic, input_sha256, model_version) "
        "VALUES (%s,'ENN','A','ENAP test','PROPOSED','PASS',TRUE,FALSE,FALSE,"
        "100,80,'STABLE',TRUE,'" + "a" * 64 + "','aenf-1.3.0') ON CONFLICT DO NOTHING",
        (structure,),
    )
    return str(structure), [str(evidence)]


def test_enap_state_guard_and_external_action(pg_db):
    structure, evidence = _insert_structure_and_evidence(pg_db)
    protocol = enap.create_protocol(pg_db, structure, evidence)
    enap.record_event(pg_db, protocol, "CONTACT_APPROVED", "PREPARE_CONTACT", evidence,
                      approved_by="reviewer", approval_reference="approval-1")

    enap.record_event(pg_db, protocol, "INTEREST_VERIFIED", "RECORD_INTEREST", evidence)
    enap.record_event(pg_db, protocol, "OFFER_APPROVED", "PREPARE_OFFER", evidence,
                      approved_by="reviewer", approval_reference="approval-2")
    enap.record_event(pg_db, protocol, "CONTRACT_APPROVED", "PREPARE_CONTRACT", evidence,
                      approved_by="reviewer", approval_reference="approval-3")
    enap.record_event(pg_db, protocol, "REALIZED", "RECORD_REALIZATION", evidence)

    with pytest.raises(ValueError, match="human approval"):
        enap.record_event(pg_db, protocol, "VERIFIED", "VERIFY_RESULT", evidence)

    enap.record_event(pg_db, protocol, "VERIFIED", "VERIFY_RESULT", evidence,
                      approved_by="reviewer", approval_reference="approval-4")
    out = enap.record_outcome(pg_db, protocol, "energy_savings", 100, 20, 10, 5,
                              "EUR", evidence, "reviewer", "outcome-1")
    assert out["economic_additional_value"] == 65


def test_eav_and_credit_safety(pg_db):
    assert enap.economic_additional_value(100, 20, 10, 5) == 65
    with pytest.raises(ValueError):
        enap.economic_additional_value(-1, 20, 10)

    structure, evidence = _insert_structure_and_evidence(pg_db)
    protocol = enap.create_protocol(pg_db, structure, evidence)
    for stage, event, approval in (
        ("CONTACT_APPROVED", "PREPARE_CONTACT", "a"),
        ("INTEREST_VERIFIED", "RECORD_INTEREST", None),
        ("OFFER_APPROVED", "PREPARE_OFFER", "b"),
        ("CONTRACT_APPROVED", "PREPARE_CONTRACT", "c"),
        ("REALIZED", "RECORD_REALIZATION", None),
        ("VERIFIED", "VERIFY_RESULT", "d"),
    ):
        enap.record_event(
            pg_db, protocol, stage, event, evidence,
            approved_by="reviewer" if approval else None,
            approval_reference=f"approval-{approval}" if approval else None,
        )
    enap.record_outcome(pg_db, protocol, "energy_savings", 100, 20, 10, 5,
                        "EUR", evidence, "reviewer", "outcome-1")
    outcome = pg_db.execute(
        "SELECT id FROM activation_outcomes WHERE protocol_id = %s",
        (protocol,),
    ).fetchone()["id"]
    participant = uuid.uuid5(uuid.NAMESPACE_URL, "participant:enap")
    contribution_record_id = uuid.uuid5(uuid.NAMESPACE_URL, "contribution-row:enap")
    pg_db.execute(
        "INSERT INTO activation_contributions "
        "(id, outcome_id, participant_entity_id, contribution_id, contribution_type, "
        "measured_contribution, evidence_reference, verification_status) "
        "VALUES (%s,%s,%s,%s,'coordination',10,'verified evidence','VERIFIED')",
        (contribution_record_id, outcome, participant,
         uuid.uuid5(uuid.NAMESPACE_URL, "contribution-id:enap")),
    )
    enap.award_eac_v(pg_db, protocol,
                     str(contribution_record_id),
                     str(participant), 100, 0.6, "reviewer", "credit-1", evidence)
