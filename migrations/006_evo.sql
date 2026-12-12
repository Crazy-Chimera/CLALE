-- CLALE RHE 1.5 EVO: latent-value, capacity, complementarity, candidate networks,
-- activation predictions, priorities, decisions and RISE learning records.

CREATE TABLE latent_value_signals (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    region TEXT,
    sector TEXT,
    signal_type TEXT NOT NULL CHECK (has_value(signal_type)),
    signal_value NUMERIC(5,4) NOT NULL CHECK (signal_value >= 0 AND signal_value <= 1),
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    valid_until TIMESTAMPTZ,
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE latent_value_opportunities (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    opportunity_type TEXT NOT NULL CHECK (has_value(opportunity_type)),
    category TEXT NOT NULL CHECK (category IN
        ('LV-1','LV-2','LV-3','LV-4','LV-5','LV-6')),
    region TEXT,
    sector TEXT,
    lvi_score NUMERIC(5,2) NOT NULL CHECK (lvi_score >= 0 AND lvi_score <= 100),
    uncertainty NUMERIC(5,4) NOT NULL CHECK (uncertainty >= 0 AND uncertainty <= 1),
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE latent_demand_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_id UUID,
    demand_category TEXT NOT NULL CHECK (has_value(demand_category)),
    quantity NUMERIC(18,6) CHECK (quantity >= 0),
    horizon_months INTEGER CHECK (horizon_months >= 0),
    probability NUMERIC(5,4) NOT NULL CHECK (probability >= 0 AND probability <= 1),
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE supply_capacity_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    supplier_entity_id UUID NOT NULL,
    product_category TEXT NOT NULL CHECK (has_value(product_category)),
    total_usable NUMERIC(18,6) NOT NULL CHECK (total_usable >= 0),
    available_capacity NUMERIC(18,6) NOT NULL CHECK (available_capacity >= 0),
    uci_score NUMERIC(5,2) NOT NULL CHECK (uci_score >= 0 AND uci_score <= 100),
    capacity_class TEXT NOT NULL CHECK (capacity_class IN ('C0','C1','C2')),
    period_start TIMESTAMPTZ NOT NULL,
    period_end TIMESTAMPTZ,
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    CHECK (period_end IS NULL OR period_end >= period_start),
    CHECK (available_capacity <= total_usable),
    CHECK (capacity_class <> 'C2' OR cardinality(evidence_ids) > 0)
);

CREATE TABLE economic_complementarity (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_entity_id UUID NOT NULL,
    target_entity_id UUID NOT NULL,
    product_fit NUMERIC(5,4) NOT NULL CHECK (product_fit >= 0 AND product_fit <= 1),
    capacity_fit NUMERIC(5,4) NOT NULL CHECK (capacity_fit >= 0 AND capacity_fit <= 1),
    market_fit NUMERIC(5,4) NOT NULL CHECK (market_fit >= 0 AND market_fit <= 1),
    timing_fit NUMERIC(5,4) NOT NULL CHECK (timing_fit >= 0 AND timing_fit <= 1),
    eci_score NUMERIC(5,4) NOT NULL CHECK (eci_score >= 0 AND eci_score <= 1),
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(source_entity_id, target_entity_id)
);

CREATE TABLE network_candidates (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    opportunity_id UUID NOT NULL,
    network_variant TEXT NOT NULL CHECK (network_variant IN
        ('MINIMAL','ECONOMIC','STABLE','FAST','LOW_CAPITAL')),
    msi_score NUMERIC(5,2) NOT NULL CHECK (msi_score >= 0 AND msi_score <= 100),
    equilibrium_status TEXT NOT NULL CHECK (equilibrium_status IN ('PASS','REVIEW','BLOCKED')),
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (equilibrium_status <> 'BLOCKED')
);

CREATE TABLE network_composition (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    candidate_id UUID NOT NULL REFERENCES network_candidates(id),
    entity_id UUID NOT NULL,
    network_role TEXT NOT NULL CHECK (has_value(network_role)),
    evidence_status TEXT NOT NULL CHECK (evidence_status IN
        ('VERIFIED','PARTIALLY_VERIFIED','PREDICTED','UNVERIFIED','REJECTED')),
    confidence NUMERIC(5,4) CHECK (confidence >= 0 AND confidence <= 1),
    UNIQUE(candidate_id, entity_id)
);

CREATE TABLE network_scores (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    candidate_id UUID NOT NULL REFERENCES network_candidates(id),
    score_type TEXT NOT NULL CHECK (score_type IN ('ECONOMIC','STABILITY','ACTIVATION','CAPITAL','MSI')),
    score NUMERIC(5,2) NOT NULL CHECK (score >= 0 AND score <= 100),
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE activation_predictions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    opportunity_id UUID NOT NULL,
    eap_score NUMERIC(5,4) NOT NULL CHECK (eap_score >= 0 AND eap_score <= 1),
    regulatory_admissible BOOLEAN NOT NULL,
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (NOT regulatory_admissible OR eap_score >= 0)
);

CREATE TABLE opportunity_priorities (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    opportunity_id UUID NOT NULL,
    lvi_score NUMERIC(5,2) NOT NULL CHECK (lvi_score >= 0 AND lvi_score <= 100),
    eap_score NUMERIC(5,4) NOT NULL CHECK (eap_score >= 0 AND eap_score <= 1),
    opc_score NUMERIC(5,2) NOT NULL CHECK (opc_score >= 0 AND opc_score <= 100),
    most_score NUMERIC(5,2) NOT NULL CHECK (most_score >= 0 AND most_score <= 100),
    eop_score NUMERIC(18,6) NOT NULL CHECK (eop_score >= 0),
    portfolio_category TEXT NOT NULL CHECK (portfolio_category IN
        ('Immediate','Near Future','Strategic','Regulatory Driven','Latent Network','High Uncertainty')),
    regulatory_admissible BOOLEAN NOT NULL,
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (NOT regulatory_admissible OR eop_score >= 0)
);

CREATE TABLE economic_value_snapshots (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    opportunity_id UUID NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('LATENT','ACTIVATABLE','REALIZED')),
    eav_value NUMERIC(18,6),
    currency CHAR(3),
    verification_status TEXT NOT NULL CHECK (verification_status IN
        ('VERIFIED','PARTIALLY_VERIFIED','PREDICTED','UNVERIFIED','REJECTED')),
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE orchestration_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    opportunity_id UUID NOT NULL,
    event_type TEXT NOT NULL CHECK (has_value(event_type)),
    from_state TEXT,
    to_state TEXT,
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE orchestration_decisions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    opportunity_id UUID NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('DISCOVER','VALIDATE','ACTIVATE','DEFER','BLOCK')),
    reasons JSONB NOT NULL,
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    approved_by TEXT,
    approval_reference TEXT,
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE rise_learning_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    opportunity_id UUID NOT NULL,
    expected_result JSONB NOT NULL,
    realized_result JSONB NOT NULL,
    learning_status TEXT NOT NULL CHECK (learning_status IN ('PENDING','VERIFIED','REJECTED')),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
