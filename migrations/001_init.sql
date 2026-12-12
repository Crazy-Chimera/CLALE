-- CLALE RHE 1.1, Etapa 1 (T-001 v3): schéma podle oddílů II–V specifikace RHE 1.1.
-- Odchylky od specifikace (všechny kvůli invariantům zadání nebo prostředí):
--   * PostGIS a pgvector v prostředí nejsou: entity_locations.coordinates je vynechán.
--   * přidané sloupce: demand_predictions.riec_status, supplier_capacity_assertions.capacity_class,
--     opportunities.eos / activation_priority / priority_band (oddíl IX).
--   * přidané CHECK a triggery hlídají invarianty 1–7 zadání v databázi, ne jen v pipeline. Kvůli nim jsou
--     navíc NOT NULL: source_records.source_id, evidence_records.source_record_id / evidence_type / claim /
--     verification_status, regulatory_rules.regulation_id, entity_regulatory_exposure.entity_id / rule_id /
--     regulatory_status, demand_predictions.entity_id / evidence_ids / model_version, supplier_offers a
--     supplier_capacity_assertions (dodavatel a produkt), opportunities (entita, EOS, OPC, stav),
--     entity_relationships (subjekty, typ, stav ověření, evidence_ids, valid_from).
--   * výčty hodnot: identifier_type (ico, vat, lei, eori, national), stavy RIEC, regulatorní stav,
--     relationship_type (11 typů vazeb z RHE 1.0), capacity_class, priority_band, equilibrium_status.
--   * evidence_records jde stejně jako source_records jen zapisovat (důkaz CONFIRMED nejde dodatečně změnit),
--     u regulations a regulatory_rules nejde změnit legal_reference a regulation_id.
-- Typy sloupců ze specifikace se nemění.
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- povinné textové pole: NOT NULL a aspoň jeden znak [0-9A-Za-z] (bílé znaky včetně Unicode nestačí)
CREATE FUNCTION has_value(t TEXT) RETURNS BOOLEAN LANGUAGE sql IMMUTABLE AS
$$ SELECT t IS NOT NULL AND t ~ '[0-9A-Za-z]' $$;
CREATE FUNCTION in_unit(x NUMERIC) RETURNS BOOLEAN LANGUAGE sql IMMUTABLE AS
$$ SELECT x IS NULL OR (x >= 0 AND x <= 100) $$;

CREATE TABLE data_sources (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_name TEXT NOT NULL CHECK (has_value(source_name)),
    source_type TEXT NOT NULL CHECK (has_value(source_type)),
    base_url TEXT,
    access_method TEXT,
    license_status TEXT,
    update_frequency TEXT,
    active BOOLEAN DEFAULT TRUE,
    last_successful_sync TIMESTAMPTZ,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE source_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id UUID NOT NULL REFERENCES data_sources(id),
    external_id TEXT CHECK (has_value(external_id)),
    record_type TEXT CHECK (has_value(record_type)),
    raw_data JSONB NOT NULL,
    content_hash TEXT NOT NULL CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    published_at TIMESTAMPTZ,
    retrieved_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    valid_from TIMESTAMPTZ,
    valid_to TIMESTAMPTZ,
    processing_status TEXT DEFAULT 'NEW',
    UNIQUE(source_id, external_id, content_hash)
);

-- Invariant 1: původní data nejde přepsat ani smazat.
CREATE FUNCTION forbid_change() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'history: % is append-only (% refused)', TG_TABLE_NAME, TG_OP;
END $$;
CREATE TRIGGER source_records_no_update BEFORE UPDATE OR DELETE ON source_records
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER source_records_no_truncate BEFORE TRUNCATE ON source_records
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

CREATE TABLE entities (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    legal_name TEXT NOT NULL CHECK (has_value(legal_name)),
    trading_name TEXT,
    country_code CHAR(2),
    entity_type TEXT,
    nace_code TEXT,
    website TEXT,
    entity_status TEXT DEFAULT 'ACTIVE',
    entity_potential_index NUMERIC(5,2) CHECK (in_unit(entity_potential_index)),
    entity_capability_index NUMERIC(5,2) CHECK (in_unit(entity_capability_index)),
    entity_demand_index NUMERIC(5,2) CHECK (in_unit(entity_demand_index)),
    data_availability_index NUMERIC(5,2) CHECK (in_unit(data_availability_index)),
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE entity_identifiers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_id UUID REFERENCES entities(id),
    identifier_type TEXT NOT NULL CHECK (identifier_type IN ('ico', 'vat', 'lei', 'eori', 'national')),
    identifier_value TEXT NOT NULL CHECK (has_value(identifier_value)),
    country_code CHAR(2),
    verification_status TEXT CHECK (verification_status IN
        ('VERIFIED', 'PARTIALLY_VERIFIED', 'PREDICTED', 'UNVERIFIED', 'REJECTED')),
    evidence_id UUID,
    UNIQUE(identifier_type, identifier_value)
);

CREATE TABLE entity_locations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_id UUID REFERENCES entities(id),
    location_name TEXT,
    address TEXT,
    country_code CHAR(2),
    postal_code TEXT,
    city TEXT,
    region TEXT,
    location_type TEXT,
    evidence_id UUID
);

CREATE TABLE evidence_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_id UUID REFERENCES entities(id),
    source_record_id UUID NOT NULL REFERENCES source_records(id),   -- invariant 6: důkaz vždy vede na zdroj
    evidence_type TEXT NOT NULL CHECK (has_value(evidence_type)),
    claim TEXT NOT NULL CHECK (has_value(claim)),
    evidence_strength NUMERIC(5,2) CHECK (in_unit(evidence_strength)),
    confidence NUMERIC(5,2) CHECK (in_unit(confidence)),
    valid_from TIMESTAMPTZ,
    valid_to TIMESTAMPTZ,
    verification_status TEXT NOT NULL CHECK (verification_status IN
        ('VERIFIED', 'PARTIALLY_VERIFIED', 'PREDICTED', 'UNVERIFIED', 'REJECTED')),
    created_at TIMESTAMPTZ DEFAULT NOW()
);
-- Invariant 3 a 6: důkaz, o který se opírá CONFIRMED nebo report, nejde dodatečně změnit ani smazat.
CREATE TRIGGER evidence_records_no_update BEFORE UPDATE OR DELETE ON evidence_records
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER evidence_records_no_truncate BEFORE TRUNCATE ON evidence_records
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

CREATE TABLE regulations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    legal_reference TEXT UNIQUE NOT NULL CHECK (has_value(legal_reference)),
    title TEXT,
    jurisdiction TEXT,
    legal_status TEXT,
    adopted_at DATE,
    effective_date DATE,
    application_date DATE,
    transposition_deadline DATE,
    legal_text_url TEXT,
    version_identifier TEXT,
    last_reviewed_at TIMESTAMPTZ
);

CREATE TABLE regulatory_rules (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    regulation_id UUID NOT NULL REFERENCES regulations(id),
    rule_name TEXT,
    affected_nace_codes TEXT[],
    affected_product_codes TEXT[],
    entity_size_conditions JSONB,
    activity_conditions JSONB,
    geographic_conditions JSONB,
    obligation_description TEXT,
    demand_categories TEXT[],
    legal_review_status TEXT
);

-- Identita předpisu a vazba pravidla na předpis se nemění (CONFIRMED expozice by jinak ukazovala na jiný předpis).
CREATE FUNCTION forbid_identity_change() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'history: % identity columns are immutable', TG_TABLE_NAME;
END $$;
CREATE TRIGGER regulations_identity BEFORE UPDATE OF legal_reference ON regulations
    FOR EACH ROW WHEN (OLD.legal_reference IS DISTINCT FROM NEW.legal_reference)
    EXECUTE FUNCTION forbid_identity_change();
CREATE TRIGGER regulatory_rules_identity BEFORE UPDATE OF regulation_id ON regulatory_rules
    FOR EACH ROW WHEN (OLD.regulation_id IS DISTINCT FROM NEW.regulation_id)
    EXECUTE FUNCTION forbid_identity_change();

CREATE TABLE entity_regulatory_exposure (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_id UUID NOT NULL REFERENCES entities(id),
    rule_id UUID NOT NULL REFERENCES regulatory_rules(id),
    regulatory_status TEXT NOT NULL CHECK (regulatory_status IN
        ('POSSIBLE', 'LIKELY', 'CONFIRMED', 'NOT_APPLICABLE', 'UNKNOWN')),
    regulatory_impact_score NUMERIC(5,2) CHECK (in_unit(regulatory_impact_score)),
    probability NUMERIC(5,2) CHECK (in_unit(probability)),
    confidence NUMERIC(5,2) CHECK (in_unit(confidence)),
    evidence_ids UUID[] CHECK (array_position(evidence_ids, NULL) IS NULL),
    human_review_required BOOLEAN DEFAULT TRUE,
    assessed_at TIMESTAMPTZ DEFAULT NOW()
);

-- Invariant 3: CONFIRMED jen s důkazem působnosti téhož předpisu pro tutéž firmu.
CREATE FUNCTION check_confirmed_exposure() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE tag TEXT;
BEGIN
    IF NEW.regulatory_status = 'CONFIRMED' THEN
        -- důkaz nese ID předpisu (UUID pevné délky), takže shoda nezávisí na textu odkazu na předpis
        SELECT 'regulation scope [' || rr.regulation_id::text || ']: ' INTO tag FROM regulatory_rules rr
            WHERE rr.id = NEW.rule_id;
        IF NOT EXISTS (SELECT 1 FROM evidence_records e
                       WHERE e.id = ANY(COALESCE(NEW.evidence_ids, '{}'))
                         AND e.entity_id = NEW.entity_id
                         AND e.evidence_type = 'regulation_scope'
                         AND e.verification_status = 'VERIFIED'
                         AND left(e.claim, length(tag)) = tag) THEN
            RAISE EXCEPTION 'evidence: CONFIRMED exposure without verified scope evidence of the same entity and regulation';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER exposure_confirmed_needs_scope BEFORE INSERT OR UPDATE ON entity_regulatory_exposure
    FOR EACH ROW EXECUTE FUNCTION check_confirmed_exposure();

CREATE TABLE demand_predictions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_id UUID NOT NULL REFERENCES entities(id),
    demand_category TEXT,
    predicted_need TEXT,
    prediction_horizon_months INTEGER CHECK (prediction_horizon_months >= 0),
    probability NUMERIC(5,2) CHECK (in_unit(probability)),
    estimated_value_min NUMERIC(18,2) CHECK (estimated_value_min >= 0),
    estimated_value_max NUMERIC(18,2) CHECK (estimated_value_max >= estimated_value_min),
    currency CHAR(3),
    confidence NUMERIC(5,2) CHECK (in_unit(confidence)),
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    prediction_date TIMESTAMPTZ DEFAULT NOW(),
    actual_outcome TEXT,
    -- invariant 3: predikce nikdy nemá stav VERIFIED (RIEC)
    riec_status TEXT NOT NULL DEFAULT 'PREDICTED' CHECK (riec_status IN ('PREDICTED', 'UNVERIFIED', 'REJECTED'))
);

-- Každý důkaz predikce musí existovat a patřit téže firmě; důkaz vazby jednomu z jejích dvou subjektů.
CREATE FUNCTION check_evidence_ids() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE ids UUID[]; owners UUID[];
BEGIN
    ids := NEW.evidence_ids;
    IF TG_TABLE_NAME = 'demand_predictions' THEN
        owners := ARRAY[NEW.entity_id];
    ELSE
        owners := ARRAY[NEW.source_entity_id, NEW.target_entity_id];
    END IF;
    IF (SELECT count(DISTINCT e.id) FROM evidence_records e WHERE e.id = ANY(ids) AND e.entity_id = ANY(owners))
        <> (SELECT count(DISTINCT x) FROM unnest(ids) x) THEN
        RAISE EXCEPTION 'evidence: % references missing evidence or evidence of another entity', TG_TABLE_NAME;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER demand_predictions_evidence BEFORE INSERT OR UPDATE ON demand_predictions
    FOR EACH ROW EXECUTE FUNCTION check_evidence_ids();

CREATE TABLE products (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    product_name TEXT NOT NULL CHECK (has_value(product_name)),
    product_category TEXT,
    description TEXT,
    technical_parameters JSONB,
    applicable_nace_codes TEXT[],
    applicable_regulations TEXT[],
    estimated_cost_min NUMERIC(18,2),
    estimated_cost_max NUMERIC(18,2),
    currency CHAR(3),
    verification_status TEXT CHECK (verification_status IN
        ('VERIFIED', 'PARTIALLY_VERIFIED', 'PREDICTED', 'UNVERIFIED', 'REJECTED'))
);

CREATE TABLE supplier_offers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    supplier_entity_id UUID NOT NULL REFERENCES entities(id),
    product_id UUID NOT NULL REFERENCES products(id),
    offer_description TEXT,
    geographic_coverage JSONB,
    certifications JSONB,
    public_references JSONB,
    capability_score NUMERIC(5,2) CHECK (in_unit(capability_score)),
    verification_status TEXT CHECK (verification_status IN
        ('VERIFIED', 'PARTIALLY_VERIFIED', 'PREDICTED', 'UNVERIFIED', 'REJECTED')),
    evidence_ids UUID[] CHECK (array_position(evidence_ids, NULL) IS NULL)
);

CREATE TABLE supplier_capacity_assertions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    supplier_entity_id UUID NOT NULL REFERENCES entities(id),
    product_id UUID NOT NULL REFERENCES products(id),
    available_capacity NUMERIC(18,2) CHECK (available_capacity >= 0),
    capacity_unit TEXT,
    capacity_period TEXT,
    confirmation_method TEXT,
    confirmed_by_supplier BOOLEAN NOT NULL DEFAULT FALSE,
    verified_at TIMESTAMPTZ,
    valid_until TIMESTAMPTZ,
    capacity_class TEXT NOT NULL CHECK (capacity_class IN ('NONE', 'C0', 'C1', 'C2')),
    -- invariant 5: kapacita bez potvrzení dodavatele nikdy není C2
    CHECK (capacity_class <> 'C2' OR confirmed_by_supplier)
);

CREATE TABLE opportunities (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title TEXT NOT NULL CHECK (has_value(title)),
    opportunity_type TEXT,
    primary_entity_id UUID NOT NULL REFERENCES entities(id),
    demand_prediction_id UUID REFERENCES demand_predictions(id),
    estimated_value_min NUMERIC(18,2),
    estimated_value_max NUMERIC(18,2),
    currency CHAR(3),
    opportunity_priority_score NUMERIC(5,2) NOT NULL CHECK (in_unit(opportunity_priority_score)),  -- EOS
    confidence NUMERIC(5,2) NOT NULL CHECK (in_unit(confidence)),                                -- OPC
    equilibrium_status TEXT NOT NULL CHECK (equilibrium_status IN ('PASS', 'PENDING', 'REVIEW', 'BLOCKED')),
    activation_status TEXT DEFAULT 'DISCOVERED',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    activation_priority NUMERIC(5,2) NOT NULL CHECK (in_unit(activation_priority)),
    priority_band TEXT NOT NULL CHECK (priority_band IN ('P1', 'P2', 'P3', 'P4', 'P5', 'BLOCKED')),
    -- invariant 7: AP ≤ EOS přesně (pipeline počítá AP ze zaokrouhleného EOS)
    CHECK (activation_priority <= opportunity_priority_score),
    -- invariant 4: BLOCKED příležitost nikdy v P1–P5 a naopak
    CHECK ((equilibrium_status = 'BLOCKED') = (priority_band = 'BLOCKED')),
    -- pásmo musí odpovídat AP (oddíl IX)
    CHECK (priority_band = 'BLOCKED' OR priority_band = CASE
        WHEN activation_priority >= 85 THEN 'P1' WHEN activation_priority >= 70 THEN 'P2'
        WHEN activation_priority >= 50 THEN 'P3' WHEN activation_priority >= 30 THEN 'P4' ELSE 'P5' END)
);

CREATE TABLE entity_relationships (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_entity_id UUID NOT NULL REFERENCES entities(id),
    target_entity_id UUID NOT NULL REFERENCES entities(id),
    relationship_type TEXT NOT NULL CHECK (relationship_type IN ('SUPPLIES_TO', 'BUYS_FROM', 'PRODUCES',
        'INTEGRATES', 'SERVICES', 'FINANCES', 'INSURES', 'CERTIFIES', 'LOCATED_NEAR', 'SHARES_CAPACITY_WITH',
        'REGULATORY_EXPOSURE_TO')),
    opportunity_id UUID REFERENCES opportunities(id),
    confidence NUMERIC(5,2) CHECK (in_unit(confidence)),
    verification_status TEXT NOT NULL CHECK (verification_status IN
        ('VERIFIED', 'PARTIALLY_VERIFIED', 'PREDICTED', 'UNVERIFIED', 'REJECTED')),
    evidence_ids UUID[] NOT NULL CHECK (cardinality(evidence_ids) > 0 AND array_position(evidence_ids, NULL) IS NULL),
    valid_from TIMESTAMPTZ NOT NULL,
    valid_to TIMESTAMPTZ,
    CHECK (valid_to IS NULL OR valid_to >= valid_from)
);
CREATE TRIGGER entity_relationships_evidence BEFORE INSERT OR UPDATE ON entity_relationships
    FOR EACH ROW EXECUTE FUNCTION check_evidence_ids();

CREATE TABLE synergy_networks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    network_name TEXT,
    primary_sector TEXT,
    geography TEXT,
    opportunity_count INTEGER,
    entity_count INTEGER,
    synergy_score NUMERIC(5,2) CHECK (in_unit(synergy_score)),
    network_status TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE model_versions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    model_name TEXT,
    version TEXT,
    model_parameters JSONB,
    training_period JSONB,
    validation_metrics JSONB,
    approved BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
