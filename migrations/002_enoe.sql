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
--   * network_capacity_usage: čerpání kapacity vedené triggery (souběžné transakce nepřekročí kapacitu).
--   * čísla musí být konečná (NaN a Infinity databáze odmítne), economic_networks.included_demand.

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
-- CHECK proti NULL v evidence_ids (oprava N2) se stejným názvem, jaký má čerstvá DB z 001
DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['entity_regulatory_exposure', 'supplier_offers'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = t || '_evidence_ids_check') THEN
            EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I CHECK (array_position(evidence_ids, NULL) IS NULL)',
                           t, t || '_evidence_ids_check');
        END IF;
    END LOOP;
END $$;

-- Starší verze 001 (a1314ad) neměly ochranu důkazů a identity předpisů ani CHECK proti NULL ve všech
-- polích evidence_ids. Doplní se jen to, co chybí, takže čerstvá DB zůstane beze změny.
CREATE OR REPLACE TRIGGER evidence_records_no_update BEFORE UPDATE OR DELETE ON evidence_records
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE OR REPLACE TRIGGER evidence_records_no_truncate BEFORE TRUNCATE ON evidence_records
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
CREATE OR REPLACE FUNCTION forbid_identity_change() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'history: % identity columns are immutable', TG_TABLE_NAME;
END $$;
CREATE OR REPLACE TRIGGER regulations_identity BEFORE UPDATE OF legal_reference ON regulations
    FOR EACH ROW WHEN (OLD.legal_reference IS DISTINCT FROM NEW.legal_reference)
    EXECUTE FUNCTION forbid_identity_change();
CREATE OR REPLACE TRIGGER regulatory_rules_identity BEFORE UPDATE OF regulation_id ON regulatory_rules
    FOR EACH ROW WHEN (OLD.regulation_id IS DISTINCT FROM NEW.regulation_id)
    EXECUTE FUNCTION forbid_identity_change();
DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['demand_predictions', 'entity_relationships'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_constraint c JOIN pg_class r ON r.oid = c.conrelid
                       WHERE r.relname = t AND c.contype = 'c'
                         AND pg_get_constraintdef(c.oid) LIKE '%array_position(evidence_ids, NULL%') THEN
            EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I CHECK (array_position(evidence_ids, NULL) IS NULL)',
                           t, t || '_evidence_nulls_check');
        END IF;
    END LOOP;
END $$;
-- a1314ad měla u AP ≤ EOS toleranci +0,01; invariant 7 platí přesně
DO $$
DECLARE c TEXT;
BEGIN
    SELECT conname INTO c FROM pg_constraint WHERE conrelid = 'opportunities'::regclass AND contype = 'c'
        AND pg_get_constraintdef(oid) LIKE '%activation_priority <= (opportunity_priority_score + %';
    IF c IS NOT NULL THEN
        EXECUTE format('ALTER TABLE opportunities DROP CONSTRAINT %I', c);
        ALTER TABLE opportunities ADD CONSTRAINT opportunities_check
            CHECK (activation_priority <= opportunity_priority_score);
    END IF;
END $$;

-- B. ENOE ------------------------------------------------------------------------------------------------
-- konečné nezáporné číslo: NaN i Infinity jsou v PostgreSQL větší než každé číslo, takže `x >= 0` je nepozná
CREATE FUNCTION finite_nonneg(x NUMERIC) RETURNS BOOLEAN LANGUAGE sql IMMUTABLE AS
$$ SELECT x IS NULL OR (x >= 0 AND x < 'Infinity'::numeric) $$;
CREATE FUNCTION finite_num(x NUMERIC) RETURNS BOOLEAN LANGUAGE sql IMMUTABLE AS
$$ SELECT x IS NULL OR (x > '-Infinity'::numeric AND x < 'Infinity'::numeric) $$;
CREATE TABLE economic_networks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    network_name TEXT NOT NULL CHECK (has_value(network_name)),
    region TEXT,
    sector TEXT,
    status TEXT NOT NULL CHECK (status IN ('PROPOSED', 'PROPOSED_UNVERIFIED', 'BLOCK', 'INFEASIBLE')),
    label TEXT NOT NULL CHECK (label IN ('CONFIRMED_DEMAND', 'SCENARIO')),
    total_demand NUMERIC NOT NULL CHECK (finite_nonneg(total_demand)),
    estimated_value NUMERIC CHECK (finite_num(estimated_value)),  -- NNV (nediskontovaná hodnota sítě)
    phi_value NUMERIC CHECK (finite_num(phi_value)),              -- Φ(G)
    equilibrium_score NUMERIC CHECK (in_unit(equilibrium_score)),  -- SEI
    ee_score NUMERIC CHECK (in_unit(ee_score)),
    re_score NUMERIC CHECK (in_unit(re_score)),
    fe_score NUMERIC CHECK (in_unit(fe_score)),
    oe_score NUMERIC CHECK (in_unit(oe_score)),
    ie_score NUMERIC CHECK (in_unit(ie_score)),
    -- RE_min = 60 podle zadání; přísnější hodnota je dovolená, mírnější ne
    re_min NUMERIC NOT NULL DEFAULT 60 CHECK (re_min >= 60 AND re_min <= 100),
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
    CHECK (status <> 'PROPOSED' OR COALESCE(oe_score = 100, FALSE)),
    -- scénář (predikovaná nebo scénářová poptávka) nikdy není PROPOSED
    CHECK (label = 'CONFIRMED_DEMAND' OR status <> 'PROPOSED'),
    -- složení poptávky v omezení A (odliší běh s predikovanou nebo scénářovou poptávkou)
    included_demand TEXT[] NOT NULL CHECK (cardinality(included_demand) > 0
        AND array_position(included_demand, NULL) IS NULL
        AND included_demand <@ ARRAY['CONFIRMED', 'SCENARIO', 'PREDICTED']),
    CHECK ((label = 'CONFIRMED_DEMAND') = (included_demand = ARRAY['CONFIRMED']))
);

-- vyhodnocení sítě (stav, RE, RE_min, label) se po zápisu nemění; nové vyhodnocení = nová síť
CREATE TRIGGER economic_networks_no_update BEFORE UPDATE OR DELETE ON economic_networks
    FOR EACH ROW EXECUTE FUNCTION forbid_change();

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
    -- jeden subjekt = jeden uzel v síti (zákaz L_ij nejde obejít druhým uzlem téhož subjektu)
    UNIQUE (network_id, entity_id),
    CHECK (node_type = ANY(roles))
);

CREATE TRIGGER network_nodes_no_update BEFORE UPDATE OR DELETE ON network_nodes
    FOR EACH ROW EXECUTE FUNCTION forbid_change();

CREATE TABLE network_edges (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    network_id UUID NOT NULL REFERENCES economic_networks(id),
    source_node UUID NOT NULL,
    target_node UUID NOT NULL,
    relationship_type TEXT NOT NULL CHECK (relationship_type IN ('DEMANDS', 'SUPPLIES', 'CAN_SUBSTITUTE',
        'COOPERATES_WITH', 'LOCATED_IN', 'EXPOSED_TO', 'FINANCES', 'PARTICIPATES_IN', 'SHARES_CAPACITY',
        'CREATES_SYNERGY')),
    estimated_value NUMERIC CHECK (finite_num(estimated_value)),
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
    demand_quantity NUMERIC NOT NULL CHECK (finite_nonneg(demand_quantity)),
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
    capacity NUMERIC NOT NULL CHECK (finite_nonneg(capacity)),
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
    allocated_quantity NUMERIC NOT NULL CHECK (allocated_quantity > 0 AND finite_nonneg(allocated_quantity)),
    estimated_cost NUMERIC NOT NULL CHECK (finite_nonneg(estimated_cost)),
    risk_score NUMERIC NOT NULL CHECK (in_unit(risk_score)),
    FOREIGN KEY (network_id, buyer_id) REFERENCES network_nodes(network_id, id),
    FOREIGN KEY (network_id, supplier_id) REFERENCES network_nodes(network_id, id)
);

-- Invariant 10: dodávka jen přes ALLOWED vztah bez FORBIDDEN hrany a nikdy nad kapacitu C_jkt.
-- Odložený trigger kontroluje stav na konci transakce, takže pořadí vkládání nehraje roli.
-- Souběh zákazu a alokace: obě strany nejdřív zapíšou do řádku páru (UPDATE téhož řádku). READ COMMITTED
-- pak počká a další dotaz už vidí potvrzená data druhé transakce; REPEATABLE READ a SERIALIZABLE druhou
-- transakci odmítnou (could not serialize). Teprve potom se kontroluje hrana.
CREATE TABLE network_pair_guard (
    network_id UUID NOT NULL REFERENCES economic_networks(id),
    node_lo UUID NOT NULL,
    node_hi UUID NOT NULL,
    touched BIGINT NOT NULL DEFAULT 1,
    PRIMARY KEY (network_id, node_lo, node_hi)
);
CREATE FUNCTION touch_pair_guard(net UUID, a UUID, b UUID) RETURNS VOID LANGUAGE sql VOLATILE AS $$
    INSERT INTO network_pair_guard (network_id, node_lo, node_hi) VALUES (net, LEAST(a, b), GREATEST(a, b))
    ON CONFLICT (network_id, node_lo, node_hi) DO UPDATE SET touched = network_pair_guard.touched + 1
$$;

CREATE FUNCTION allocation_edge_ok(net UUID, sup UUID, buy UUID) RETURNS BOOLEAN LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM network_edges e WHERE e.network_id = net
                   AND e.source_node = sup AND e.target_node = buy
                   AND e.relationship_type = 'SUPPLIES' AND e.legal_status = 'ALLOWED'
                   AND e.evidence_status <> 'REJECTED' AND (e.valid_to IS NULL OR e.valid_to > NOW()))
       AND NOT EXISTS (SELECT 1 FROM network_edges e WHERE e.network_id = net
                  AND ((e.source_node = sup AND e.target_node = buy) OR (e.source_node = buy AND e.target_node = sup))
                  AND e.legal_status = 'FORBIDDEN')
$$;

CREATE FUNCTION check_allocation() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE cap NUMERIC; used NUMERIC;
BEGIN
    IF NOT allocation_edge_ok(NEW.network_id, NEW.supplier_id, NEW.buyer_id) THEN
        RAISE EXCEPTION 'allocation: supplier % -> buyer % has no legally allowed SUPPLIES edge',
            NEW.supplier_id, NEW.buyer_id;
    END IF;
    SELECT c.capacity INTO cap FROM network_capacities c WHERE c.network_id = NEW.network_id
        AND c.supplier_id = NEW.supplier_id AND c.product_category = NEW.product_category
        AND c.time_period = NEW.time_period AND c.capacity_class <> 'NONE';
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

-- Souběh: součet přes SELECT nic nezamyká, dvě transakce by kapacitu překročily. Proto se čerpání vede
-- v řádku network_capacity_usage; UPDATE téhož řádku souběžné transakce serializuje (READ COMMITTED čeká
-- a čte novou hodnotu, REPEATABLE READ/SERIALIZABLE druhou transakci odmítne) a CHECK hlídá used ≤ capacity.
CREATE TABLE network_capacity_usage (
    capacity_id UUID PRIMARY KEY REFERENCES network_capacities(id),
    capacity NUMERIC NOT NULL CHECK (finite_nonneg(capacity)),
    used NUMERIC NOT NULL DEFAULT 0 CHECK (finite_nonneg(used)),
    CHECK (used <= capacity)
);
-- čerpání mění jen triggery (hloubka > 1), ne přímý zápis
CREATE FUNCTION usage_only_from_trigger() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF pg_trigger_depth() < 2 THEN
        RAISE EXCEPTION 'network_capacity_usage is maintained by triggers only';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER network_capacity_usage_guard BEFORE INSERT OR UPDATE OR DELETE ON network_capacity_usage
    FOR EACH ROW EXECUTE FUNCTION usage_only_from_trigger();
CREATE TRIGGER network_capacity_usage_no_truncate BEFORE TRUNCATE ON network_capacity_usage
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
CREATE FUNCTION pair_guard_only_from_trigger() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF pg_trigger_depth() < 2 THEN
        RAISE EXCEPTION 'network_pair_guard is maintained by triggers only';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER network_pair_guard_guard BEFORE INSERT OR UPDATE OR DELETE ON network_pair_guard
    FOR EACH ROW EXECUTE FUNCTION pair_guard_only_from_trigger();

CREATE FUNCTION capacity_usage_init() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO network_capacity_usage (capacity_id, capacity) VALUES (NEW.id, NEW.capacity);
    RETURN NULL;
END $$;
CREATE TRIGGER network_capacities_usage AFTER INSERT ON network_capacities
    FOR EACH ROW EXECUTE FUNCTION capacity_usage_init();

CREATE FUNCTION capacity_usage_track() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE cid UUID;
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        UPDATE network_capacity_usage u SET used = u.used - OLD.allocated_quantity
            FROM network_capacities c WHERE c.id = u.capacity_id AND c.network_id = OLD.network_id
            AND c.supplier_id = OLD.supplier_id AND c.product_category = OLD.product_category
            AND c.time_period = OLD.time_period;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        IF (SELECT status FROM economic_networks WHERE id = NEW.network_id) = 'INFEASIBLE' THEN
            RAISE EXCEPTION 'allocation: network % is INFEASIBLE', NEW.network_id;
        END IF;
        PERFORM touch_pair_guard(NEW.network_id, NEW.supplier_id, NEW.buyer_id);
        IF NOT allocation_edge_ok(NEW.network_id, NEW.supplier_id, NEW.buyer_id) THEN
            RAISE EXCEPTION 'allocation: supplier % -> buyer % has no legally allowed SUPPLIES edge',
                NEW.supplier_id, NEW.buyer_id;
        END IF;
        SELECT c.id INTO cid FROM network_capacities c WHERE c.network_id = NEW.network_id
            AND c.supplier_id = NEW.supplier_id AND c.product_category = NEW.product_category
            AND c.time_period = NEW.time_period AND c.capacity_class <> 'NONE';
        IF cid IS NULL THEN
            RAISE EXCEPTION 'allocation: supplier % exceeds capacity (no usable capacity row)', NEW.supplier_id;
        END IF;
        UPDATE network_capacity_usage SET used = used + NEW.allocated_quantity WHERE capacity_id = cid;
    END IF;
    RETURN NULL;
EXCEPTION WHEN check_violation THEN
    RAISE EXCEPTION 'allocation: supplier exceeds capacity (%)', SQLERRM;
END $$;
CREATE TRIGGER network_allocations_usage AFTER INSERT OR UPDATE OR DELETE ON network_allocations
    FOR EACH ROW EXECUTE FUNCTION capacity_usage_track();

-- FORBIDDEN hranu nejde přidat k páru, který už má alokaci.
CREATE FUNCTION check_forbidden_edge() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.legal_status = 'FORBIDDEN' THEN
        PERFORM touch_pair_guard(NEW.network_id, NEW.source_node, NEW.target_node);
    END IF;
    IF NEW.legal_status = 'FORBIDDEN' AND EXISTS (SELECT 1 FROM network_allocations a
            WHERE a.network_id = NEW.network_id
              AND ((a.supplier_id = NEW.source_node AND a.buyer_id = NEW.target_node)
                OR (a.supplier_id = NEW.target_node AND a.buyer_id = NEW.source_node))) THEN
        RAISE EXCEPTION 'edge: FORBIDDEN edge for a pair with existing allocation';
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER network_edges_forbidden_now AFTER INSERT ON network_edges
    FOR EACH ROW EXECUTE FUNCTION check_forbidden_edge();
CREATE CONSTRAINT TRIGGER network_edges_forbidden AFTER INSERT ON network_edges
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_forbidden_edge();

CREATE TABLE network_scenarios (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    network_id UUID NOT NULL REFERENCES economic_networks(id),
    scenario_name TEXT NOT NULL CHECK (has_value(scenario_name)),
    scenario_probability NUMERIC CHECK (scenario_probability >= 0 AND scenario_probability <= 1),
    expected_value NUMERIC CHECK (finite_num(expected_value)),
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

-- TRUNCATE obchází řádkové triggery (audit, čerpání kapacity), proto je zakázaný u všech tabulek sítě
CREATE TRIGGER economic_networks_no_truncate BEFORE TRUNCATE ON economic_networks
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
CREATE TRIGGER network_nodes_no_truncate BEFORE TRUNCATE ON network_nodes
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
CREATE TRIGGER network_demands_no_truncate BEFORE TRUNCATE ON network_demands
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
CREATE TRIGGER network_allocations_no_truncate BEFORE TRUNCATE ON network_allocations
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
CREATE TRIGGER network_scenarios_no_truncate BEFORE TRUNCATE ON network_scenarios
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
CREATE TRIGGER network_pair_guard_no_truncate BEFORE TRUNCATE ON network_pair_guard
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
