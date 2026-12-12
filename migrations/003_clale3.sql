-- CLALE 3.0 lifecycle, geographic potential, synergy, verification, credits, and RISE history.
-- Predictions remain separate from verified facts; model feedback never edits parameters in place.

ALTER TABLE entities ADD COLUMN legal_form TEXT;
ALTER TABLE model_versions ADD COLUMN approved_by TEXT;
ALTER TABLE model_versions ADD COLUMN approval_reference TEXT;
ALTER TABLE model_versions ADD COLUMN approved_at TIMESTAMPTZ;
ALTER TABLE model_versions ADD CONSTRAINT model_versions_approval_check
    CHECK (NOT approved OR
        (has_value(approved_by) AND has_value(approval_reference) AND approved_at IS NOT NULL));

CREATE TABLE geographic_potential_assessments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_id UUID NOT NULL REFERENCES entities(id),
    gpi_score NUMERIC(5,2) NOT NULL CHECK (in_unit(gpi_score)),
    factor_scores JSONB NOT NULL CHECK (jsonb_typeof(factor_scores) = 'object'),
    source_record_ids UUID[] NOT NULL CHECK
        (cardinality(source_record_ids) > 0 AND array_position(source_record_ids, NULL) IS NULL),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    assessed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE economic_synergy_assessments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    network_id UUID NOT NULL REFERENCES synergy_networks(id),
    verified_new_opportunity_ids UUID[] NOT NULL CHECK
        (cardinality(verified_new_opportunity_ids) > 0
         AND array_position(verified_new_opportunity_ids, NULL) IS NULL),
    originating_project_ids UUID[] NOT NULL CHECK
        (cardinality(originating_project_ids) > 0 AND array_position(originating_project_ids, NULL) IS NULL),
    esm_score NUMERIC(18,6) GENERATED ALWAYS AS
        (cardinality(verified_new_opportunity_ids)::NUMERIC / cardinality(originating_project_ids)) STORED,
    source_record_ids UUID[] NOT NULL CHECK
        (cardinality(source_record_ids) > 0 AND array_position(source_record_ids, NULL) IS NULL),
    assessed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE opportunity_equilibrium_assessments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    opportunity_id UUID NOT NULL REFERENCES opportunities(id),
    legal_admissible BOOLEAN NOT NULL,
    economic_score NUMERIC(5,2) NOT NULL CHECK (in_unit(economic_score)),
    financial_score NUMERIC(5,2) NOT NULL CHECK (in_unit(financial_score)),
    operational_score NUMERIC(5,2) NOT NULL CHECK (in_unit(operational_score)),
    information_score NUMERIC(5,2) NOT NULL CHECK (in_unit(information_score)),
    network_resilience_score NUMERIC(5,2) NOT NULL CHECK (in_unit(network_resilience_score)),
    participant_motivation_score NUMERIC(5,2) NOT NULL CHECK (in_unit(participant_motivation_score)),
    equilibrium_status TEXT NOT NULL CHECK (equilibrium_status IN ('PASS', 'REVIEW', 'BLOCKED')),
    evidence_ids UUID[] NOT NULL CHECK
        (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    assessed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (legal_admissible OR equilibrium_status = 'BLOCKED')
);

CREATE FUNCTION check_clale3_geographic_evidence() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT count(DISTINCT s.id) FROM source_records s
        WHERE s.id = ANY(NEW.source_record_ids)) <> cardinality(NEW.source_record_ids) THEN
        RAISE EXCEPTION 'evidence: GPI references missing source records';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER geographic_potential_source_records BEFORE INSERT ON geographic_potential_assessments
    FOR EACH ROW EXECUTE FUNCTION check_clale3_geographic_evidence();

CREATE FUNCTION check_clale3_equilibrium_evidence() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE owner_id UUID;
BEGIN
    SELECT primary_entity_id INTO owner_id FROM opportunities WHERE id = NEW.opportunity_id;
    IF owner_id IS NULL OR
       (SELECT count(DISTINCT e.id) FROM evidence_records e
        WHERE e.id = ANY(NEW.evidence_ids) AND e.entity_id = owner_id)
        <> cardinality(NEW.evidence_ids) THEN
        RAISE EXCEPTION 'evidence: equilibrium assessment references missing or unrelated evidence';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER opportunity_equilibrium_evidence BEFORE INSERT ON opportunity_equilibrium_assessments
    FOR EACH ROW EXECUTE FUNCTION check_clale3_equilibrium_evidence();

CREATE TABLE economic_activations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    opportunity_id UUID NOT NULL REFERENCES opportunities(id),
    originating_project_id UUID REFERENCES opportunities(id),
    stage TEXT NOT NULL CHECK (stage IN ('CONTACT', 'MEETING', 'OFFER', 'ORDER', 'CONTRACT', 'REALIZED', 'VERIFIED')),
    verification_status TEXT NOT NULL CHECK (verification_status IN
        ('VERIFIED', 'PARTIALLY_VERIFIED', 'PREDICTED', 'UNVERIFIED', 'REJECTED')),
    evidence_ids UUID[] NOT NULL CHECK
        (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (originating_project_id IS NULL OR originating_project_id <> opportunity_id)
);

CREATE FUNCTION check_clale3_activation() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE owner_id UUID; stage_order TEXT[] := ARRAY['CONTACT', 'MEETING', 'OFFER', 'ORDER', 'CONTRACT',
                                                    'REALIZED', 'VERIFIED']; stage_index INTEGER;
BEGIN
    SELECT primary_entity_id INTO owner_id FROM opportunities WHERE id = NEW.opportunity_id FOR UPDATE;
    IF owner_id IS NULL THEN
        RAISE EXCEPTION 'activation: opportunity does not exist';
    END IF;
    IF NEW.originating_project_id IS NOT NULL AND
       NOT EXISTS (SELECT 1 FROM opportunities WHERE id = NEW.originating_project_id) THEN
        RAISE EXCEPTION 'activation: originating project does not exist';
    END IF;
    IF (SELECT count(DISTINCT e.id) FROM evidence_records e
        WHERE e.id = ANY(NEW.evidence_ids) AND e.entity_id = owner_id)
        <> cardinality(NEW.evidence_ids) THEN
        RAISE EXCEPTION 'evidence: activation references missing or unrelated evidence';
    END IF;
    IF NEW.verification_status = 'VERIFIED' THEN
        IF (SELECT count(DISTINCT e.id) FROM evidence_records e
            WHERE e.id = ANY(NEW.evidence_ids) AND e.entity_id = owner_id
              AND e.verification_status = 'VERIFIED') <> cardinality(NEW.evidence_ids) THEN
            RAISE EXCEPTION 'evidence: verified activation requires verified evidence';
        END IF;
        stage_index := array_position(stage_order, NEW.stage);
        IF stage_index > 1 AND
           (SELECT count(DISTINCT a.stage) FROM economic_activations a
            WHERE a.opportunity_id = NEW.opportunity_id
              AND a.stage = ANY(stage_order[1:stage_index - 1])
              AND a.verification_status = 'VERIFIED') <> stage_index - 1 THEN
            RAISE EXCEPTION 'activation: verified stages must be contiguous';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER economic_activations_evidence BEFORE INSERT ON economic_activations
    FOR EACH ROW EXECUTE FUNCTION check_clale3_activation();

CREATE VIEW opportunity_activation_index AS
SELECT o.id AS opportunity_id,
       COALESCE(count(DISTINCT a.stage) FILTER (WHERE a.verification_status = 'VERIFIED'), 0)
         * 100.0 / 7 AS vai_score
FROM opportunities o
LEFT JOIN economic_activations a ON a.opportunity_id = o.id
GROUP BY o.id;

CREATE TABLE economic_results (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    activation_id UUID NOT NULL REFERENCES economic_activations(id),
    verified_value NUMERIC(18,2) NOT NULL CHECK (verified_value > 0),
    currency CHAR(3) NOT NULL,
    evidence_ids UUID[] NOT NULL CHECK
        (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    verification_status TEXT NOT NULL DEFAULT 'VERIFIED' CHECK (verification_status = 'VERIFIED'),
    verified_by TEXT NOT NULL CHECK (has_value(verified_by)),
    verified_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE FUNCTION check_clale3_economic_result() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE owner_id UUID;
BEGIN
    SELECT o.primary_entity_id INTO owner_id
    FROM economic_activations a JOIN opportunities o ON o.id = a.opportunity_id
    WHERE a.id = NEW.activation_id AND a.stage = 'VERIFIED' AND a.verification_status = 'VERIFIED'
    FOR SHARE OF a, o;
    IF owner_id IS NULL THEN
        RAISE EXCEPTION 'activation: economic result requires verified activation';
    END IF;
    IF (SELECT count(DISTINCT e.id) FROM evidence_records e
        WHERE e.id = ANY(NEW.evidence_ids) AND e.entity_id = owner_id
          AND e.verification_status = 'VERIFIED') <> cardinality(NEW.evidence_ids) THEN
        RAISE EXCEPTION 'evidence: economic result requires verified evidence of the opportunity entity';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER economic_results_verified_activation BEFORE INSERT ON economic_results
    FOR EACH ROW EXECUTE FUNCTION check_clale3_economic_result();

CREATE FUNCTION check_clale3_synergy_assessment() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT count(DISTINCT s.id) FROM source_records s
        WHERE s.id = ANY(NEW.source_record_ids)) <> cardinality(NEW.source_record_ids) THEN
        RAISE EXCEPTION 'evidence: ESM references missing source records';
    END IF;
    IF (SELECT count(DISTINCT o.id) FROM opportunities o
        WHERE o.id = ANY(NEW.originating_project_ids)) <> cardinality(NEW.originating_project_ids) THEN
        RAISE EXCEPTION 'synergy: originating projects must exist and be unique';
    END IF;
    IF (SELECT count(DISTINCT o.id) FROM opportunities o
        JOIN economic_activations a ON a.opportunity_id = o.id
        JOIN economic_results r ON r.activation_id = a.id AND r.verification_status = 'VERIFIED'
        WHERE o.id = ANY(NEW.verified_new_opportunity_ids)
          AND a.stage = 'VERIFIED' AND a.verification_status = 'VERIFIED'
          AND a.originating_project_id = ANY(NEW.originating_project_ids))
        <> cardinality(NEW.verified_new_opportunity_ids) THEN
        RAISE EXCEPTION 'synergy: new opportunities require verified activation and value';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER economic_synergy_assessments_verified BEFORE INSERT ON economic_synergy_assessments
    FOR EACH ROW EXECUTE FUNCTION check_clale3_synergy_assessment();

CREATE TABLE economic_credits (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    result_id UUID NOT NULL REFERENCES economic_results(id),
    contributor_entity_id UUID NOT NULL REFERENCES entities(id),
    amount NUMERIC(18,6) NOT NULL CHECK (amount > 0),
    contribution_share NUMERIC(8,7) NOT NULL CHECK (contribution_share > 0 AND contribution_share <= 1),
    approved_by TEXT NOT NULL CHECK (has_value(approved_by)),
    approval_reference TEXT NOT NULL CHECK (has_value(approval_reference)),
    evidence_ids UUID[] NOT NULL CHECK
        (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    verification_status TEXT NOT NULL DEFAULT 'VERIFIED' CHECK (verification_status = 'VERIFIED'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (result_id, contributor_entity_id)
);

CREATE FUNCTION check_clale3_credit() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE owner_id UUID;
BEGIN
    PERFORM 1 FROM economic_results r
    JOIN economic_activations a ON a.id = r.activation_id
    WHERE r.id = NEW.result_id AND r.verification_status = 'VERIFIED'
      AND a.stage = 'VERIFIED' AND a.verification_status = 'VERIFIED'
    FOR UPDATE OF r;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'credits: requires a verified economic result and activation';
    END IF;
    SELECT o.primary_entity_id INTO owner_id
    FROM economic_results r JOIN economic_activations a ON a.id = r.activation_id
    JOIN opportunities o ON o.id = a.opportunity_id WHERE r.id = NEW.result_id;
    IF (SELECT count(DISTINCT e.id) FROM evidence_records e
        WHERE e.id = ANY(NEW.evidence_ids)
          AND e.entity_id IN (NEW.contributor_entity_id, owner_id)
          AND e.verification_status = 'VERIFIED') <> cardinality(NEW.evidence_ids) THEN
        RAISE EXCEPTION 'evidence: credit requires verified evidence of contributor or opportunity';
    END IF;
    IF (SELECT COALESCE(sum(c.contribution_share), 0) FROM economic_credits c
        WHERE c.result_id = NEW.result_id) + NEW.contribution_share > 1 THEN
        RAISE EXCEPTION 'credits: contributor allocations exceed verified contribution shares';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER economic_credits_verified_result BEFORE INSERT ON economic_credits
    FOR EACH ROW EXECUTE FUNCTION check_clale3_credit();

CREATE TABLE prediction_outcomes (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    prediction_id UUID NOT NULL REFERENCES demand_predictions(id),
    actualized BOOLEAN NOT NULL,
    evidence_ids UUID[] NOT NULL CHECK
        (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    verification_status TEXT NOT NULL DEFAULT 'VERIFIED' CHECK (verification_status = 'VERIFIED'),
    verified_by TEXT NOT NULL CHECK (has_value(verified_by)),
    verified_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE FUNCTION check_clale3_prediction_outcome() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE owner_id UUID;
BEGIN
    SELECT entity_id INTO owner_id FROM demand_predictions WHERE id = NEW.prediction_id;
    IF owner_id IS NULL OR
       (SELECT count(DISTINCT e.id) FROM evidence_records e
        WHERE e.id = ANY(NEW.evidence_ids) AND e.entity_id = owner_id
          AND e.verification_status = 'VERIFIED') <> cardinality(NEW.evidence_ids) THEN
        RAISE EXCEPTION 'evidence: prediction outcome requires verified evidence of the predicted entity';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER prediction_outcomes_verified_evidence BEFORE INSERT ON prediction_outcomes
    FOR EACH ROW EXECUTE FUNCTION check_clale3_prediction_outcome();

CREATE TABLE feedback_iterations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    iteration INTEGER NOT NULL CHECK (iteration > 0),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    input_prediction_ids UUID[] NOT NULL CHECK
        (cardinality(input_prediction_ids) > 0 AND array_position(input_prediction_ids, NULL) IS NULL),
    outcome_count INTEGER NOT NULL CHECK (outcome_count > 0 AND outcome_count = cardinality(input_prediction_ids)),
    metrics JSONB NOT NULL CHECK
        (jsonb_typeof(metrics) = 'object' AND COALESCE(metrics->>'model_update_applied', '') = 'false'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE FUNCTION check_clale3_feedback_inputs() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT count(DISTINCT p.id) FROM demand_predictions p
        WHERE p.id = ANY(NEW.input_prediction_ids)
          AND EXISTS (SELECT 1 FROM prediction_outcomes o
                      WHERE o.prediction_id = p.id AND o.verification_status = 'VERIFIED'))
        <> cardinality(NEW.input_prediction_ids) THEN
        RAISE EXCEPTION 'feedback: every prediction needs a verified outcome';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER feedback_iterations_verified_inputs BEFORE INSERT ON feedback_iterations
    FOR EACH ROW EXECUTE FUNCTION check_clale3_feedback_inputs();

CREATE OR REPLACE FUNCTION forbid_clale3_change() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'history: % is append-only (% refused)', TG_TABLE_NAME, TG_OP;
END $$;

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'geographic_potential_assessments', 'economic_synergy_assessments',
        'opportunity_equilibrium_assessments', 'economic_activations', 'economic_results',
        'economic_credits', 'prediction_outcomes', 'feedback_iterations'
    ] LOOP
        EXECUTE format('CREATE TRIGGER %I_no_update BEFORE UPDATE OR DELETE ON %I '
                       'FOR EACH ROW EXECUTE FUNCTION forbid_clale3_change()', t, t);
        EXECUTE format('CREATE TRIGGER %I_no_truncate BEFORE TRUNCATE ON %I '
                       'FOR EACH STATEMENT EXECUTE FUNCTION forbid_clale3_change()', t, t);
    END LOOP;
END $$;

CREATE TRIGGER model_versions_no_update BEFORE UPDATE OR DELETE ON model_versions
    FOR EACH ROW EXECUTE FUNCTION forbid_clale3_change();
CREATE TRIGGER model_versions_no_truncate BEFORE TRUNCATE ON model_versions
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_clale3_change();
