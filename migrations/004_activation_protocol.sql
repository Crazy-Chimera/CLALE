-- CLALE RHE 1.4: human-controlled activation protocol.
-- The protocol prepares outreach, offers, contracts and verification.
-- It never sends messages, submits contracts or executes financial actions.

CREATE TABLE activation_protocols (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    structure_id UUID NOT NULL REFERENCES economic_structures(id),
    stage TEXT NOT NULL CHECK (stage IN
        ('DISCOVERED','CONTACT_APPROVED','INTEREST_VERIFIED','OFFER_APPROVED',
         'CONTRACT_APPROVED','REALIZED','VERIFIED')),
    status TEXT NOT NULL CHECK (status IN ('PREPARING','APPROVED','BLOCKED','VERIFIED')),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    approved_by TEXT,
    approval_reference TEXT,
    evidence_ids UUID[] NOT NULL CHECK
        (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE activation_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    protocol_id UUID NOT NULL REFERENCES activation_protocols(id),
    stage TEXT NOT NULL CHECK (stage IN
        ('DISCOVERED','CONTACT_APPROVED','INTEREST_VERIFIED','OFFER_APPROVED',
         'CONTRACT_APPROVED','REALIZED','VERIFIED')),
    event_type TEXT NOT NULL CHECK (has_value(event_type)),
    participant_entity_id UUID,
    content_reference TEXT,
    evidence_ids UUID[] NOT NULL CHECK
        (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    approved_by TEXT,
    approval_reference TEXT,
    external_action_performed BOOLEAN NOT NULL DEFAULT FALSE,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (NOT external_action_performed)
);

CREATE TABLE activation_contract_references (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    protocol_id UUID NOT NULL REFERENCES activation_protocols(id),
    contract_reference TEXT NOT NULL CHECK (has_value(contract_reference)),
    party_entity_ids UUID[] NOT NULL CHECK
        (cardinality(party_entity_ids) > 0 AND array_position(party_entity_ids, NULL) IS NULL),
    approved_by TEXT NOT NULL CHECK (has_value(approved_by)),
    approval_reference TEXT NOT NULL CHECK (has_value(approval_reference)),
    evidence_ids UUID[] NOT NULL CHECK
        (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE activation_verifications (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    protocol_id UUID NOT NULL REFERENCES activation_protocols(id),
    verified_value NUMERIC(18,6) NOT NULL CHECK (verified_value >= 0),
    currency CHAR(3) NOT NULL CHECK (char_length(currency) = 3),
    verification_status TEXT NOT NULL CHECK (verification_status = 'VERIFIED'),
    verified_by TEXT NOT NULL CHECK (has_value(verified_by)),
    approval_reference TEXT NOT NULL CHECK (has_value(approval_reference)),
    evidence_ids UUID[] NOT NULL CHECK
        (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    verified_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE activation_credit_awards (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    protocol_id UUID NOT NULL REFERENCES activation_protocols(id),
    verification_id UUID NOT NULL REFERENCES activation_verifications(id),
    contributor_entity_id UUID NOT NULL,
    amount NUMERIC(18,6) NOT NULL CHECK (amount > 0),
    contribution_share NUMERIC(8,7) NOT NULL CHECK (contribution_share > 0 AND contribution_share <= 1),
    approved_by TEXT NOT NULL CHECK (has_value(approved_by)),
    approval_reference TEXT NOT NULL CHECK (has_value(approval_reference)),
    evidence_ids UUID[] NOT NULL CHECK
        (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(protocol_id, contributor_entity_id)
);

CREATE TABLE activation_participants (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    protocol_id UUID NOT NULL REFERENCES activation_protocols(id),
    entity_id UUID NOT NULL,
    economic_role TEXT NOT NULL CHECK (has_value(economic_role)),
    engagement_status TEXT NOT NULL CHECK (engagement_status IN
        ('NOT_CONTACTED','CONTACT_PENDING','CONTACTED','INTERESTED','PARTICIPATION_CONFIRMED')),
    consent_status TEXT NOT NULL CHECK (consent_status IN ('UNKNOWN','CONSENTED','DECLINED','WITHDRAWN')),
    participation_status TEXT NOT NULL CHECK (participation_status IN ('CANDIDATE','MATCHED','PARTICIPATING')),
    UNIQUE(protocol_id, entity_id)
);

CREATE TABLE activation_approvals (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    protocol_id UUID NOT NULL REFERENCES activation_protocols(id),
    approval_type TEXT NOT NULL CHECK (has_value(approval_type)),
    approver_entity_id UUID NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING','APPROVED','REJECTED')),
    evidence_reference TEXT NOT NULL CHECK (has_value(evidence_reference)),
    approved_at TIMESTAMPTZ
);

CREATE TABLE activation_contractual_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    protocol_id UUID NOT NULL REFERENCES activation_protocols(id),
    contract_type TEXT NOT NULL CHECK (has_value(contract_type)),
    document_reference TEXT NOT NULL CHECK (has_value(document_reference)),
    contract_status TEXT NOT NULL CHECK (contract_status IN ('DRAFT','PENDING','APPROVED','EXECUTED','TERMINATED')),
    effective_date DATE,
    expiry_date DATE,
    evidence_ids UUID[] NOT NULL CHECK
        (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    CHECK (expiry_date IS NULL OR effective_date IS NULL OR expiry_date >= effective_date)
);

CREATE TABLE activation_outcomes (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    protocol_id UUID NOT NULL REFERENCES activation_protocols(id),
    economic_outcome_id UUID UNIQUE,
    outcome_type TEXT NOT NULL CHECK (has_value(outcome_type)),
    realized_value NUMERIC(18,6) NOT NULL CHECK (realized_value >= 0),
    counterfactual_value NUMERIC(18,6) NOT NULL CHECK (counterfactual_value >= 0),
    incremental_cost NUMERIC(18,6) NOT NULL CHECK (incremental_cost >= 0),
    friction_cost NUMERIC(18,6) NOT NULL DEFAULT 0 CHECK (friction_cost >= 0),
    currency CHAR(3) NOT NULL CHECK (char_length(currency) = 3),
    verification_status TEXT NOT NULL CHECK (verification_status IN ('PENDING','VERIFIED','REJECTED')),
    evidence_ids UUID[] NOT NULL CHECK
        (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    verified_at TIMESTAMPTZ
);

CREATE TABLE activation_contributions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    outcome_id UUID NOT NULL REFERENCES activation_outcomes(id),
    participant_entity_id UUID NOT NULL,
    contribution_id UUID UNIQUE,
    contribution_type TEXT NOT NULL CHECK (has_value(contribution_type)),
    measured_contribution NUMERIC(18,6) NOT NULL CHECK (measured_contribution >= 0),
    evidence_reference TEXT NOT NULL CHECK (has_value(evidence_reference)),
    verification_status TEXT NOT NULL CHECK (verification_status IN ('PENDING','VERIFIED','REJECTED')),
    UNIQUE(outcome_id, participant_entity_id)
);

CREATE TABLE economic_activation_credits (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    contribution_id UUID NOT NULL REFERENCES activation_contributions(id),
    credit_type TEXT NOT NULL CHECK (credit_type IN ('EAC-P','EAC-V','EAC-S')),
    credit_amount NUMERIC(18,6) NOT NULL CHECK (credit_amount >= 0),
    credit_status TEXT NOT NULL CHECK (credit_status IN ('PROVISIONAL','VERIFIED','SETTLED','REVOKED')),
    contribution_share NUMERIC(8,7) NOT NULL CHECK (contribution_share > 0 AND contribution_share <= 1),
    approved_by TEXT NOT NULL CHECK (has_value(approved_by)),
    approval_reference TEXT NOT NULL CHECK (has_value(approval_reference)),
    evidence_ids UUID[] NOT NULL CHECK
        (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    methodology_version TEXT NOT NULL CHECK (has_value(methodology_version)),
    issued_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE activation_settlements (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    credit_id UUID NOT NULL REFERENCES economic_activation_credits(id),
    settlement_type TEXT NOT NULL CHECK (has_value(settlement_type)),
    settlement_reference TEXT NOT NULL CHECK (has_value(settlement_reference)),
    settlement_status TEXT NOT NULL CHECK (settlement_status IN ('PENDING','SETTLED','DISPUTED','VOID')),
    settled_at TIMESTAMPTZ
);

CREATE TABLE activation_friction_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    protocol_id UUID NOT NULL REFERENCES activation_protocols(id),
    friction_id TEXT NOT NULL CHECK (has_value(friction_id)),
    friction_type TEXT NOT NULL CHECK (has_value(friction_type)),
    friction_cost NUMERIC(18,6) NOT NULL CHECK (friction_cost >= 0),
    status TEXT NOT NULL CHECK (status IN ('IDENTIFIED','MITIGATION_PLANNED','RESOLVED','ACCEPTED')),
    evidence_ids UUID[] NOT NULL CHECK
        (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    UNIQUE(protocol_id, friction_id)
);

CREATE FUNCTION activation_protocol_stage_order(t TEXT) RETURNS INTEGER LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE t
        WHEN 'DISCOVERED' THEN 1
        WHEN 'CONTACT_APPROVED' THEN 2
        WHEN 'INTEREST_VERIFIED' THEN 3
        WHEN 'OFFER_APPROVED' THEN 4
        WHEN 'CONTRACT_APPROVED' THEN 5
        WHEN 'REALIZED' THEN 6
        WHEN 'VERIFIED' THEN 7
    END
$$;

CREATE FUNCTION check_activation_event() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE s TEXT;
BEGIN
    IF NEW.external_action_performed THEN
        RAISE EXCEPTION 'activation: external actions are not executed by RHE 1.4';
    END IF;
    SELECT stage INTO s FROM activation_protocols WHERE id = NEW.protocol_id;
    IF s IS NULL OR activation_protocol_stage_order(NEW.stage) <> activation_protocol_stage_order(s) + 1 THEN
        RAISE EXCEPTION 'activation: stages must advance in protocol order';
    END IF;
    IF NEW.stage IN ('CONTACT_APPROVED','OFFER_APPROVED','CONTRACT_APPROVED','VERIFIED')
       AND (NOT has_value(NEW.approved_by) OR NOT has_value(NEW.approval_reference)) THEN
        RAISE EXCEPTION 'activation: human approval is required';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER activation_event_order BEFORE INSERT ON activation_events
    FOR EACH ROW EXECUTE FUNCTION check_activation_event();

CREATE FUNCTION advance_activation_protocol() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    UPDATE activation_protocols
    SET stage = NEW.stage,
        status = CASE WHEN NEW.stage = 'VERIFIED' THEN 'VERIFIED' ELSE 'APPROVED' END,
        updated_at = NOW()
    WHERE id = NEW.protocol_id;
    RETURN NEW;
END $$;
CREATE TRIGGER activation_event_advance AFTER INSERT ON activation_events
    FOR EACH ROW EXECUTE FUNCTION advance_activation_protocol();

CREATE FUNCTION check_activation_outcome() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE s TEXT;
BEGIN
    SELECT stage INTO s FROM activation_protocols WHERE id = NEW.protocol_id;
    IF s IS NULL OR s <> 'VERIFIED' THEN
        RAISE EXCEPTION 'outcome: verified result requires protocol stage VERIFIED';
    END IF;
    IF NEW.verification_status = 'VERIFIED' AND NEW.verified_at IS NULL THEN
        RAISE EXCEPTION 'outcome: verified outcome requires verified_at';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER activation_outcome_verification BEFORE INSERT ON activation_outcomes
    FOR EACH ROW EXECUTE FUNCTION check_activation_outcome();

CREATE FUNCTION check_activation_credit() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE outcome_status TEXT;
DECLARE target_outcome_id UUID;
BEGIN
    SELECT o.verification_status, o.id INTO outcome_status, target_outcome_id
    FROM activation_contributions c JOIN activation_outcomes o ON o.id = c.outcome_id
    WHERE c.id = NEW.contribution_id;
    IF outcome_status IS DISTINCT FROM 'VERIFIED' THEN
        RAISE EXCEPTION 'credit: EAC requires a verified economic outcome';
    END IF;
    IF NEW.credit_type <> 'EAC-V' OR NEW.credit_status <> 'VERIFIED' THEN
        RAISE EXCEPTION 'credit: RHE 1.4 issues only verified EAC-V credits';
    END IF;
    IF (SELECT COALESCE(sum(c.contribution_share), 0)
        FROM economic_activation_credits c
        JOIN activation_contributions ac ON ac.id = c.contribution_id
        WHERE ac.outcome_id = target_outcome_id) + NEW.contribution_share > 1 THEN
        RAISE EXCEPTION 'credit: contribution shares exceed 100 percent';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER activation_credit_verification BEFORE INSERT ON economic_activation_credits
    FOR EACH ROW EXECUTE FUNCTION check_activation_credit();
