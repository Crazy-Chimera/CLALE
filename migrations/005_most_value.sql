-- CLALE MOST VALUE 2.0: evidence, attribution, EAC, ERC, K_AB, and Phi history.

CREATE TABLE economic_value_origins (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    outcome_id UUID NOT NULL,
    opportunity_id UUID,
    origin_type TEXT NOT NULL CHECK (origin_type IN ('DISCOVERY','COUNTERFACTUAL','REALIZATION','VERIFICATION')),
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE counterfactual_models (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    outcome_id UUID NOT NULL,
    assumptions JSONB NOT NULL,
    realized_value NUMERIC(18,6) NOT NULL CHECK (realized_value >= 0),
    counterfactual_value NUMERIC(18,6) NOT NULL CHECK (counterfactual_value >= 0),
    incremental_cost NUMERIC(18,6) NOT NULL CHECK (incremental_cost >= 0),
    friction_cost NUMERIC(18,6) NOT NULL DEFAULT 0 CHECK (friction_cost >= 0),
    discount_rate NUMERIC(8,7) NOT NULL DEFAULT 0 CHECK (discount_rate >= 0),
    currency CHAR(3) NOT NULL CHECK (char_length(currency) = 3),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    approved_by TEXT NOT NULL CHECK (has_value(approved_by)),
    approval_reference TEXT NOT NULL CHECK (has_value(approval_reference)),
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE contribution_evidence (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    contribution_id UUID NOT NULL,
    evidence_level TEXT NOT NULL CHECK (evidence_level IN ('E0','E1','E2','E3','E4')),
    evidence_strength NUMERIC(5,4) NOT NULL CHECK (evidence_strength >= 0 AND evidence_strength <= 1),
    source_reliability NUMERIC(5,4) NOT NULL CHECK (source_reliability >= 0 AND source_reliability <= 1),
    temporal_validity NUMERIC(5,4) NOT NULL CHECK (temporal_validity >= 0 AND temporal_validity <= 1),
    evidence_reference TEXT NOT NULL CHECK (has_value(evidence_reference)),
    verified_at TIMESTAMPTZ,
    UNIQUE(contribution_id)
);

CREATE TABLE contribution_attributions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    outcome_id UUID NOT NULL,
    participant_entity_id UUID NOT NULL,
    contribution_type TEXT NOT NULL CHECK (has_value(contribution_type)),
    contribution_score NUMERIC(8,7) NOT NULL CHECK (contribution_score >= 0),
    share NUMERIC(8,7) NOT NULL CHECK (share >= 0 AND share <= 1),
    attributed_value NUMERIC(18,6) NOT NULL CHECK (attributed_value >= 0),
    distribution_ratio NUMERIC(8,7) NOT NULL DEFAULT 0 CHECK (distribution_ratio >= 0 AND distribution_ratio <= 1),
    distributable_value NUMERIC(18,6) NOT NULL CHECK (distributable_value >= 0),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    approved_by TEXT NOT NULL CHECK (has_value(approved_by)),
    approval_reference TEXT NOT NULL CHECK (has_value(approval_reference)),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(outcome_id, participant_entity_id)
);

CREATE TABLE most_value_approvals (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    outcome_id UUID NOT NULL,
    gate_status TEXT NOT NULL CHECK (gate_status IN ('PASS','CONDITIONAL_PASS','BLOCKED')),
    legal_admissible BOOLEAN NOT NULL,
    duplicate_risk NUMERIC(5,4) NOT NULL CHECK (duplicate_risk >= 0 AND duplicate_risk <= 1),
    evidence_conflict BOOLEAN NOT NULL,
    consent_complete BOOLEAN NOT NULL,
    data_authorized BOOLEAN NOT NULL,
    conflict_of_interest_clear BOOLEAN NOT NULL,
    approved_by TEXT,
    approval_reference TEXT,
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    assessed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE duplicate_checks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    outcome_id UUID NOT NULL,
    duplicate_risk NUMERIC(5,4) NOT NULL CHECK (duplicate_risk >= 0 AND duplicate_risk <= 1),
    dci_score NUMERIC(5,4) GENERATED ALWAYS AS (1 - duplicate_risk) STORED,
    duplicate_keys TEXT[] NOT NULL DEFAULT '{}',
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    checked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE erc_relationships (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_entity_id UUID NOT NULL,
    target_entity_id UUID NOT NULL,
    outcome_id UUID NOT NULL,
    relationship_type TEXT NOT NULL CHECK (has_value(relationship_type)),
    verified_at TIMESTAMPTZ NOT NULL,
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    UNIQUE(source_entity_id, target_entity_id, outcome_id)
);

CREATE TABLE relationship_quality_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_entity_id UUID NOT NULL,
    target_entity_id UUID NOT NULL,
    duration NUMERIC(18,6) NOT NULL CHECK (duration >= 0),
    frequency NUMERIC(18,6) NOT NULL CHECK (frequency >= 0),
    reliability NUMERIC(5,4) NOT NULL CHECK (reliability >= 0 AND reliability <= 1),
    continuity NUMERIC(5,4) NOT NULL CHECK (continuity >= 0 AND continuity <= 1),
    added_value NUMERIC(18,6) NOT NULL CHECK (added_value >= 0),
    kab_score NUMERIC(5,4) NOT NULL CHECK (kab_score >= 0 AND kab_score <= 100),
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE network_value_snapshots (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    structure_id UUID NOT NULL,
    verified_eac NUMERIC(18,6) NOT NULL CHECK (verified_eac >= 0),
    verified_erc NUMERIC(18,6) NOT NULL CHECK (verified_erc >= 0),
    average_kab NUMERIC(5,4) NOT NULL CHECK (average_kab >= 0 AND average_kab <= 100),
    node_count INTEGER NOT NULL CHECK (node_count >= 0),
    diversity NUMERIC(5,4) NOT NULL CHECK (diversity >= 0 AND diversity <= 1),
    resilience NUMERIC(5,4) NOT NULL CHECK (resilience >= 0 AND resilience <= 1),
    phi_value NUMERIC(18,6) NOT NULL CHECK (phi_value >= 0),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE latent_value_assessments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    region TEXT,
    sector TEXT,
    latent_demand NUMERIC(5,4) NOT NULL CHECK (latent_demand >= 0 AND latent_demand <= 1),
    latent_supply NUMERIC(5,4) NOT NULL CHECK (latent_supply >= 0 AND latent_supply <= 1),
    latent_connection NUMERIC(5,4) NOT NULL CHECK (latent_connection >= 0 AND latent_connection <= 1),
    latent_value NUMERIC(5,4) NOT NULL CHECK (latent_value >= 0 AND latent_value <= 1),
    lvi_score NUMERIC(5,4) NOT NULL CHECK (lvi_score >= 0 AND lvi_score <= 100),
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    assessed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
