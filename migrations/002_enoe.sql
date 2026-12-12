-- CLALE RHE 1.2 ENOE (T-001 v4): tabulky ekonomických sítí z oddílu 12.1, doplněné o provenienci a audit.
-- Část A opravuje D8: DB migrovaná starší verzí 001 si nechala starší triggery. CREATE OR REPLACE je srovná
-- s aktuální 001 (shoda důkazu působnosti přes UUID předpisu, důkazy vazby pro oba subjekty).
--
-- Odchylky od oddílu 12.1 (kvůli invariantům 10 a 11 a požadavku na provenienci a historii):
--   * network_nodes: external_ref (ID ve vstupu), roles TEXT[] místo role (subjekt má víc rolí, oddíl 2.1).
--   * network_edges: evidence_status, source, valid_from/valid_to; legal_status jen ALLOWED/FORBIDDEN/UNKNOWN;
--     hrany jdou jen přidávat (změna = nový řádek), FORBIDDEN hranu nejde přidat k páru s alokací.
--   * nová tabulka network_capacities (C_jkt, třída C0/C1/C2), jen přidávat.
--   * network_allocations: buyer_id/supplier_id ukazují na network_nodes, přidáno time_period; odložený trigger
--     odmítne alokaci bez ALLOWED hrany, s FORBIDDEN hranou nebo nad kapacitu (invariant 10).
--   * economic_networks: skóre MOST (EE, RE, FE, OE, IE), re_min, SEI, SDI, NNV, Φ, label, input_sha256,
--     model_version, synthetic; CHECK RE < RE_min ⇒ BLOCK (invariant 11), PROPOSED jen s OE = 100.
--   * network_scenarios.scenario_probability je pravděpodobnost 0–1.
--   * network_audit: každá změna všech tabulek sítě, jde jen zapisovat.

-- A. Oprava D8 -------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION check_confirmed_exposure() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE tag TEXT;
BEGIN
    IF NEW.regulatory_status = 'CONFIRMED' THEN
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
CREATE OR REPLACE TRIGGER exposure_confirmed_needs_scope BEFORE INSERT OR UPDATE ON entity_regulatory_exposure
    FOR EACH ROW EXECUTE FUNCTION check_confirmed_exposure();

CREATE OR REPLACE FUNCTION check_evidence_ids() RETURNS TRIGGER LANGUAGE plpgsql AS $$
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
CREATE OR REPLACE TRIGGER demand_predictions_evidence BEFORE INSERT OR UPDATE ON demand_predictions
    FOR EACH ROW EXECUTE FUNCTION check_evidence_ids();
CREATE OR REPLACE TRIGGER entity_relationships_evidence BEFORE INSERT OR UPDATE ON entity_relationships
    FOR EACH ROW EXECUTE FUNCTION check_evidence_ids();

-- B. ENOE ------------------------------------------------------------------------------------------------
CREATE TABLE economic_networks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    network_name TEXT NOT NULL CHECK (has_value(network_name)),
    region TEXT,
    sector TEXT,
    status TEXT NOT NULL CHECK (status IN ('PROPOSED', 'PROPOSED_UNVERIFIED', 'BLOCK', 'INFEASIBLE')),
    label TEXT NOT NULL CHECK (label IN ('CONFIRMED_DEMAND', 'SCENARIO')),
    total_demand NUMERIC NOT NULL CHECK (total_demand >= 0),
    estimated_value NUMERIC,                                       -- NNV (nediskontovaná hodnota sítě)
    phi_value NUMERIC,                                             -- Φ(G)
    equilibrium_score NUMERIC CHECK (in_unit(equilibrium_score)),  -- SEI
    ee_score NUMERIC CHECK (in_unit(ee_score)),
    re_score NUMERIC CHECK (in_unit(re_score)),
    fe_score NUMERIC CHECK (in_unit(fe_score)),
    oe_score NUMERIC CHECK (in_unit(oe_score)),
    ie_score NUMERIC CHECK (in_unit(ie_score)),
    re_min NUMERIC NOT NULL DEFAULT 60 CHECK (re_min > 0 AND re_min <= 100),
    sdi NUMERIC CHECK (in_unit(sdi)),
    synthetic BOOLEAN NOT NULL,
    input_sha256 TEXT NOT NULL CHECK (input_sha256 ~ '^[0-9a-f]{64}$'),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    created_at TIMESTAMP DEFAULT NOW(),
    -- RE chybí jen u neřešitelné sítě (žádné aktivní vztahy)
    CHECK ((status = 'INFEASIBLE') = (re_score IS NULL)),
    -- invariant 11: RE < RE_min ⇒ BLOCK bez ohledu na NNV
    CHECK (re_score IS NULL OR re_score >= re_min OR status = 'BLOCK'),
    -- nepotvrzená kapacita se nesmí vydávat za potvrzenou realizovatelnost
    CHECK (status <> 'PROPOSED' OR oe_score = 100),
    -- scénář (predikovaná nebo scénářová poptávka) nikdy není PROPOSED
    CHECK (label = 'CONFIRMED_DEMAND' OR status <> 'PROPOSED')
);

CREATE TABLE network_nodes (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    network_id UUID NOT NULL REFERENCES economic_networks(id),
    entity_id UUID REFERENCES entities(id),
    external_ref TEXT NOT NULL CHECK (has_value(external_ref)),
    node_type TEXT NOT NULL CHECK (node_type IN ('B', 'S', 'T', 'G', 'R', 'F', 'P', 'I')),
    roles TEXT[] NOT NULL CHECK (cardinality(roles) > 0 AND array_position(roles, NULL) IS NULL
        AND roles <@ ARRAY['B', 'S', 'T', 'G', 'R', 'F', 'P', 'I']),
    evidence_status TEXT NOT NULL CHECK (evidence_status IN
        ('VERIFIED', 'PARTIALLY_VERIFIED', 'PREDICTED', 'UNVERIFIED', 'REJECTED')),
    UNIQUE (network_id, external_ref),
    UNIQUE (network_id, id),
    CHECK (node_type = ANY(roles))
);

CREATE TABLE network_edges (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    network_id UUID NOT NULL REFERENCES economic_networks(id),
    source_node UUID NOT NULL,
    target_node UUID NOT NULL,
    relationship_type TEXT NOT NULL CHECK (relationship_type IN ('DEMANDS', 'SUPPLIES', 'CAN_SUBSTITUTE',
        'COOPERATES_WITH', 'LOCATED_IN', 'EXPOSED_TO', 'FINANCES', 'PARTICIPATES_IN', 'SHARES_CAPACITY',
        'CREATES_SYNERGY')),
    estimated_value NUMERIC,
    confidence_score NUMERIC NOT NULL CHECK (in_unit(confidence_score)),
    legal_status TEXT NOT NULL CHECK (legal_status IN ('ALLOWED', 'FORBIDDEN', 'UNKNOWN')),
    evidence_status TEXT NOT NULL CHECK (evidence_status IN
        ('VERIFIED', 'PARTIALLY_VERIFIED', 'PREDICTED', 'UNVERIFIED', 'REJECTED')),
    source TEXT NOT NULL CHECK (has_value(source)),
    valid_from TIMESTAMPTZ NOT NULL,
    valid_to TIMESTAMPTZ,
    CHECK (valid_to IS NULL OR valid_to >= valid_from),
    -- oba uzly patří téže síti
    FOREIGN KEY (network_id, source_node) REFERENCES network_nodes(network_id, id),
    FOREIGN KEY (network_id, target_node) REFERENCES network_nodes(network_id, id)
);
CREATE TRIGGER network_edges_no_update BEFORE UPDATE OR DELETE ON network_edges
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER network_edges_no_truncate BEFORE TRUNCATE ON network_edges
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

CREATE TABLE network_demands (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    network_id UUID NOT NULL REFERENCES economic_networks(id),
    buyer_id UUID NOT NULL,
    technology_category TEXT NOT NULL CHECK (has_value(technology_category)),
    demand_quantity NUMERIC NOT NULL CHECK (demand_quantity >= 0),
    demand_status TEXT NOT NULL CHECK (demand_status IN ('CONFIRMED', 'SCENARIO', 'PREDICTED')),
    time_period TEXT NOT NULL CHECK (has_value(time_period)),
    FOREIGN KEY (network_id, buyer_id) REFERENCES network_nodes(network_id, id)
);

CREATE TABLE network_capacities (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    network_id UUID NOT NULL REFERENCES economic_networks(id),
    supplier_id UUID NOT NULL,
    product_category TEXT NOT NULL CHECK (has_value(product_category)),
    time_period TEXT NOT NULL CHECK (has_value(time_period)),
    capacity NUMERIC NOT NULL CHECK (capacity >= 0),
    capacity_class TEXT NOT NULL CHECK (capacity_class IN ('NONE', 'C0', 'C1', 'C2')),
    confirmed_by_supplier BOOLEAN NOT NULL DEFAULT FALSE,
    CHECK (capacity_class <> 'C2' OR confirmed_by_supplier),
    UNIQUE (network_id, supplier_id, product_category, time_period),
    FOREIGN KEY (network_id, supplier_id) REFERENCES network_nodes(network_id, id)
);
CREATE TRIGGER network_capacities_no_update BEFORE UPDATE OR DELETE ON network_capacities
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER network_capacities_no_truncate BEFORE TRUNCATE ON network_capacities
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

CREATE TABLE network_allocations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    network_id UUID NOT NULL REFERENCES economic_networks(id),
    buyer_id UUID NOT NULL,
    supplier_id UUID NOT NULL,
    product_category TEXT NOT NULL CHECK (has_value(product_category)),
    time_period TEXT NOT NULL CHECK (has_value(time_period)),
    allocated_quantity NUMERIC NOT NULL CHECK (allocated_quantity > 0),
    estimated_cost NUMERIC NOT NULL CHECK (estimated_cost >= 0),
    risk_score NUMERIC NOT NULL CHECK (in_unit(risk_score)),
    FOREIGN KEY (network_id, buyer_id) REFERENCES network_nodes(network_id, id),
    FOREIGN KEY (network_id, supplier_id) REFERENCES network_nodes(network_id, id)
);

-- Invariant 10: dodávka jen přes ALLOWED vztah bez FORBIDDEN hrany a nikdy nad kapacitu C_jkt.
-- Odložený trigger kontroluje stav na konci transakce, takže pořadí vkládání nehraje roli.
CREATE FUNCTION check_allocation() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE cap NUMERIC; used NUMERIC;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM network_edges e WHERE e.network_id = NEW.network_id
                   AND e.source_node = NEW.supplier_id AND e.target_node = NEW.buyer_id
                   AND e.relationship_type = 'SUPPLIES' AND e.legal_status = 'ALLOWED')
       OR EXISTS (SELECT 1 FROM network_edges e WHERE e.network_id = NEW.network_id
                  AND ((e.source_node = NEW.supplier_id AND e.target_node = NEW.buyer_id)
                    OR (e.source_node = NEW.buyer_id AND e.target_node = NEW.supplier_id))
                  AND e.legal_status = 'FORBIDDEN') THEN
        RAISE EXCEPTION 'allocation: supplier % -> buyer % has no legally allowed SUPPLIES edge',
            NEW.supplier_id, NEW.buyer_id;
    END IF;
    SELECT c.capacity INTO cap FROM network_capacities c WHERE c.network_id = NEW.network_id
        AND c.supplier_id = NEW.supplier_id AND c.product_category = NEW.product_category
        AND c.time_period = NEW.time_period;
    SELECT COALESCE(sum(a.allocated_quantity), 0) INTO used FROM network_allocations a
        WHERE a.network_id = NEW.network_id AND a.supplier_id = NEW.supplier_id
          AND a.product_category = NEW.product_category AND a.time_period = NEW.time_period;
    IF cap IS NULL OR used > cap THEN
        RAISE EXCEPTION 'allocation: supplier % exceeds capacity % (allocated %)', NEW.supplier_id, cap, used;
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER network_allocations_check AFTER INSERT OR UPDATE ON network_allocations
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_allocation();

-- FORBIDDEN hranu nejde přidat k páru, který už má alokaci.
CREATE FUNCTION check_forbidden_edge() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.legal_status = 'FORBIDDEN' AND EXISTS (SELECT 1 FROM network_allocations a
            WHERE a.network_id = NEW.network_id
              AND ((a.supplier_id = NEW.source_node AND a.buyer_id = NEW.target_node)
                OR (a.supplier_id = NEW.target_node AND a.buyer_id = NEW.source_node))) THEN
        RAISE EXCEPTION 'edge: FORBIDDEN edge for a pair with existing allocation';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER network_edges_forbidden AFTER INSERT ON network_edges
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_forbidden_edge();

CREATE TABLE network_scenarios (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    network_id UUID NOT NULL REFERENCES economic_networks(id),
    scenario_name TEXT NOT NULL CHECK (has_value(scenario_name)),
    scenario_probability NUMERIC CHECK (scenario_probability >= 0 AND scenario_probability <= 1),
    expected_value NUMERIC,
    resilience_score NUMERIC CHECK (in_unit(resilience_score)),
    model_version TEXT NOT NULL CHECK (has_value(model_version))
);

-- Historie změn: každá změna tabulek sítě se zapíše; audit jde jen zapisovat.
CREATE TABLE network_audit (
    id BIGSERIAL PRIMARY KEY,
    table_name TEXT NOT NULL,
    operation TEXT NOT NULL,
    row_id UUID,
    row_data JSONB NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE TRIGGER network_audit_no_update BEFORE UPDATE OR DELETE ON network_audit
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER network_audit_no_truncate BEFORE TRUNCATE ON network_audit
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

CREATE FUNCTION network_audit_row() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE r RECORD;
BEGIN
    IF TG_OP = 'DELETE' THEN r := OLD; ELSE r := NEW; END IF;
    INSERT INTO network_audit (table_name, operation, row_id, row_data)
        VALUES (TG_TABLE_NAME, TG_OP, r.id, to_jsonb(r));
    RETURN NULL;
END $$;
CREATE TRIGGER economic_networks_audit AFTER INSERT OR UPDATE OR DELETE ON economic_networks
    FOR EACH ROW EXECUTE FUNCTION network_audit_row();
CREATE TRIGGER network_nodes_audit AFTER INSERT OR UPDATE OR DELETE ON network_nodes
    FOR EACH ROW EXECUTE FUNCTION network_audit_row();
CREATE TRIGGER network_edges_audit AFTER INSERT ON network_edges
    FOR EACH ROW EXECUTE FUNCTION network_audit_row();
CREATE TRIGGER network_demands_audit AFTER INSERT OR UPDATE OR DELETE ON network_demands
    FOR EACH ROW EXECUTE FUNCTION network_audit_row();
CREATE TRIGGER network_capacities_audit AFTER INSERT ON network_capacities
    FOR EACH ROW EXECUTE FUNCTION network_audit_row();
CREATE TRIGGER network_allocations_audit AFTER INSERT OR UPDATE OR DELETE ON network_allocations
    FOR EACH ROW EXECUTE FUNCTION network_audit_row();
CREATE TRIGGER network_scenarios_audit AFTER INSERT OR UPDATE OR DELETE ON network_scenarios
    FOR EACH ROW EXECUTE FUNCTION network_audit_row();
