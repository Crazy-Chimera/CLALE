-- CLALE RHE 1.3 AENF (T-001 v5): 7 tabulek z oddílu XII, doplněných o provenienci, platnost a neměnnou historii.
-- Všechny tabulky jdou jen zapisovat (UPDATE, DELETE a TRUNCATE odmítnuty): změna = nový záznam.
--
-- Odchylky od oddílu XII (kvůli invariantům 12–15 zadání v5):
--   * economic_structures: variant (A–E), legal_status, hard_constraints_pass, in_pareto, has_predicted,
--     omega a složky, nfs_band, input_sha256, synthetic; výčty structure_type a formation_status.
--   * structure_candidates/participation_profiles: external_ref, essential; entity_id je deterministické UUID
--     účastníka (v pilotu nejde o subjekty z tabulky entities, proto bez cizího klíče).
--   * formation_opportunities = ECONOMIC_GAP_OBJECT: source_refs, valid_until, certainty.
--   * network_formation_permits: jen evidence mandátu. Nemá žádný sloupec s hodnotou, výhradnost je
--     vždy NON_EXCLUSIVE a odměna vzniká jen samostatnou smlouvou (invariant 14).
--   * contribution_records: value_category (5 kategorií), method, double_count_key; ERC/odměna/kredit jen
--     z ověřeného záznamu (invariant 14) a každý příspěvek jednou (invariant 13).
--   * nově structure_relationships (navržené vztahy) – kontrola právní přípustnosti v DB.

CREATE TABLE economic_structures (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    structure_type TEXT NOT NULL CHECK (structure_type IN
        ('SCN', 'MPN', 'REN', 'TEN', 'FCN', 'CEN', 'ENN', 'SSN', 'INN', 'RAN')),
    variant TEXT NOT NULL CHECK (variant IN ('A', 'B', 'C', 'D', 'E')),
    structure_name TEXT NOT NULL CHECK (has_value(structure_name)),
    region TEXT,
    sector TEXT,
    formation_status TEXT NOT NULL CHECK (formation_status IN ('SCENARIO', 'PROPOSED', 'READY', 'REJECTED')),
    legal_status TEXT NOT NULL CHECK (legal_status IN ('PASS', 'FAIL')),
    hard_constraints_pass BOOLEAN NOT NULL,
    in_pareto BOOLEAN NOT NULL,
    has_predicted BOOLEAN NOT NULL,
    estimated_network_value NUMERIC CHECK (finite_num(estimated_network_value)),   -- Ω(S)
    stability_score NUMERIC CHECK (in_unit(stability_score)),                       -- NFS
    nfs_band TEXT CHECK (nfs_band IN ('HIGH_READINESS', 'STABLE', 'CONDITIONAL', 'IMBALANCED', 'CRITICAL')),
    synthetic BOOLEAN NOT NULL,
    input_sha256 TEXT NOT NULL CHECK (input_sha256 ~ '^[0-9a-f]{64}$'),
    model_version TEXT NOT NULL CHECK (has_value(model_version)),
    created_at TIMESTAMP DEFAULT NOW(),
    -- invariant 12: Legal ≠ PASS nikdy v Pareto množině (ani nesplněná tvrdá omezení)
    CHECK (NOT in_pareto OR (legal_status = 'PASS' AND hard_constraints_pass)),
    -- Pareto jen z navržených struktur bez predikovaných účastníků (invariant 15)
    CHECK (NOT in_pareto OR (NOT has_predicted AND formation_status IN ('PROPOSED', 'READY'))),
    -- Economic Equilibrium: navržená struktura musí vytvářet kladnou hodnotu
    CHECK (formation_status NOT IN ('PROPOSED', 'READY') OR COALESCE(estimated_network_value > 0, FALSE)),
    -- regulatorní brána: Legal = FAIL ⇒ REJECTED bez ohledu na NFS
    CHECK (legal_status = 'PASS' OR formation_status = 'REJECTED'),
    -- invariant 15: predikovaný účastník nebo potřeba ⇒ jen scénář, nikdy READY
    CHECK (NOT has_predicted OR formation_status IN ('SCENARIO', 'REJECTED')),
    CHECK (formation_status <> 'READY' OR (hard_constraints_pass AND COALESCE(stability_score >= 75, FALSE))),
    CHECK (nfs_band IS NULL OR stability_score IS NOT NULL)
);

CREATE TABLE structure_candidates (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    structure_id UUID NOT NULL REFERENCES economic_structures(id),
    entity_id UUID NOT NULL,
    external_ref TEXT NOT NULL CHECK (has_value(external_ref)),
    proposed_role TEXT NOT NULL CHECK (has_value(proposed_role)),
    -- CLALE nikoho neoslovuje: z modelu vzniká jen CANDIDATE, ostatní stavy přijdou až z RHE 1.4
    participation_status TEXT NOT NULL CHECK (participation_status IN ('CANDIDATE')),
    evidence_status TEXT NOT NULL CHECK (evidence_status IN
        ('VERIFIED', 'PARTIALLY_VERIFIED', 'PREDICTED', 'UNVERIFIED', 'REJECTED')),
    confidence NUMERIC CHECK (in_unit(confidence)),
    UNIQUE (structure_id, entity_id)
);

CREATE TABLE structure_relationships (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    structure_id UUID NOT NULL REFERENCES economic_structures(id),
    source_entity UUID NOT NULL,
    target_entity UUID NOT NULL,
    relationship_type TEXT NOT NULL CHECK (has_value(relationship_type)),
    legal_status TEXT NOT NULL CHECK (legal_status IN ('ALLOWED', 'FORBIDDEN', 'UNKNOWN')),
    valid_from TIMESTAMPTZ NOT NULL,
    valid_to TIMESTAMPTZ,
    CHECK (valid_to IS NULL OR valid_to >= valid_from),
    FOREIGN KEY (structure_id, source_entity) REFERENCES structure_candidates(structure_id, entity_id),
    FOREIGN KEY (structure_id, target_entity) REFERENCES structure_candidates(structure_id, entity_id)
);

CREATE TABLE formation_opportunities (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    structure_id UUID REFERENCES economic_structures(id),
    opportunity_type TEXT NOT NULL CHECK (opportunity_type IN ('DEMAND_WITHOUT_SUPPLY', 'SUPPLY_WITHOUT_DEMAND',
        'UNUSED_CAPACITY', 'MISSING_ROLE', 'MISSING_FINANCE', 'MISSING_VERIFICATION')),
    description TEXT NOT NULL CHECK (has_value(description)),
    expected_value NUMERIC CHECK (finite_num(expected_value)),
    confidence NUMERIC CHECK (in_unit(confidence)),
    status TEXT NOT NULL CHECK (status IN ('DETECTED', 'PREDICTED')),
    source_refs TEXT[] NOT NULL CHECK (cardinality(source_refs) > 0 AND array_position(source_refs, NULL) IS NULL),
    valid_until TIMESTAMPTZ NOT NULL
);

CREATE TABLE participation_profiles (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    structure_id UUID NOT NULL REFERENCES economic_structures(id),
    entity_id UUID NOT NULL,
    contribution_type TEXT NOT NULL CHECK (has_value(contribution_type)),
    expected_benefit NUMERIC NOT NULL CHECK (finite_num(expected_benefit)),
    expected_cost NUMERIC NOT NULL CHECK (finite_nonneg(expected_cost)),
    participation_score NUMERIC NOT NULL CHECK (in_unit(participation_score)),
    essential BOOLEAN NOT NULL,
    evidence_status TEXT NOT NULL CHECK (evidence_status IN
        ('VERIFIED', 'PARTIALLY_VERIFIED', 'PREDICTED', 'UNVERIFIED', 'REJECTED')),
    UNIQUE (structure_id, entity_id),
    FOREIGN KEY (structure_id, entity_id) REFERENCES structure_candidates(structure_id, entity_id)
);

CREATE TABLE network_formation_permits (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    structure_id UUID NOT NULL REFERENCES economic_structures(id),
    permit_code TEXT NOT NULL UNIQUE CHECK (permit_code ~ '^NFP-[0-9]{4}-[0-9A-F]{8}-[A-D]$'),
    permit_type TEXT NOT NULL CHECK (permit_type IN ('NFP-A', 'NFP-B', 'NFP-C', 'NFP-D')),
    mandate_holder UUID,
    mandate_scope TEXT NOT NULL CHECK (has_value(mandate_scope)),
    -- invariant 14: mandát nikdy nezakládá výhradnost, nárok ani hodnotu
    exclusivity_status TEXT NOT NULL CHECK (exclusivity_status = 'NON_EXCLUSIVE'),
    contractual_status TEXT NOT NULL CHECK (contractual_status = 'SEPARATE_CONTRACT_REQUIRED'),
    valid_until TIMESTAMP NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('RECORDED', 'EXPIRED', 'WITHDRAWN'))
);

CREATE TABLE contribution_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    structure_id UUID NOT NULL REFERENCES economic_structures(id),
    entity_id UUID NOT NULL,
    contribution_type TEXT NOT NULL CHECK (has_value(contribution_type)),
    contribution_value NUMERIC NOT NULL CHECK (finite_num(contribution_value)),
    value_category TEXT NOT NULL CHECK (value_category IN ('ECONOMIC_VALUE', 'CONTRIBUTION_VALUE', 'NETWORK_VALUE',
        'CONTRACTUAL_REWARD', 'MOST_CREDIT')),
    method TEXT NOT NULL CHECK (method IN ('DIRECT', 'COUNTERFACTUAL', 'MARGINAL', 'SHAPLEY')),
    -- klíč dvojího započtení nese kategorii a metodu: '<struktura>|<účastník>|<kategorie>|<metoda>'.
    -- Metody jsou alternativní odhady téže hodnoty; součty se dělají vždy jen v rámci jedné metody.
    double_count_key TEXT NOT NULL CHECK (has_value(double_count_key)
        AND double_count_key LIKE '%|' || value_category || '|' || method),
    evidence_reference TEXT NOT NULL CHECK (has_value(evidence_reference)),
    verification_status TEXT NOT NULL CHECK (verification_status IN
        ('VERIFIED', 'PARTIALLY_VERIFIED', 'PREDICTED', 'UNVERIFIED', 'REJECTED')),
    verified_at TIMESTAMP,
    CHECK ((verification_status = 'VERIFIED') = (verified_at IS NOT NULL)),
    -- invariant 14: odměna a kredit v T-001 vůbec nevznikají. Vzniknou až v RHE 1.4 z ověřeného výsledku
    -- (samostatná tabulka s vazbou na ověření), nikdy z modelu ani z NFP.
    CHECK (value_category NOT IN ('CONTRACTUAL_REWARD', 'MOST_CREDIT')),
    -- důkazem nikdy není záznam NFP (ani jeho kód kdekoli v textu; ID záznamu hlídá trigger)
    CHECK (evidence_reference !~* 'nfp'),
    -- invariant 13: stejný subjekt má v jedné struktuře, kategorii a metodě jen jeden příspěvek
    UNIQUE (structure_id, entity_id, value_category, method),
    UNIQUE (structure_id, value_category, method, double_count_key),
    -- příspěvek jen od účastníka struktury
    FOREIGN KEY (structure_id, entity_id) REFERENCES structure_candidates(structure_id, entity_id)
);

CREATE TABLE structure_scenarios (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    structure_id UUID NOT NULL REFERENCES economic_structures(id),
    scenario_name TEXT NOT NULL CHECK (has_value(scenario_name)),
    assumptions JSONB NOT NULL,
    expected_outcomes JSONB NOT NULL,
    risk_score NUMERIC CHECK (in_unit(risk_score)),
    model_version TEXT NOT NULL CHECK (has_value(model_version))
);

-- Invariant 15 i v podřízených tabulkách: predikovaný účastník jen ve struktuře označené has_predicted,
-- která je SCENARIO nebo REJECTED a není v Pareto.
CREATE FUNCTION check_ready_candidate() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.evidence_status = 'REJECTED' AND EXISTS (SELECT 1 FROM economic_structures s WHERE s.id = NEW.structure_id
            AND (s.in_pareto OR s.formation_status IN ('PROPOSED', 'READY'))) THEN
        RAISE EXCEPTION 'structure: participant with rejected evidence in a proposed structure';
    END IF;
    IF NEW.evidence_status = 'PREDICTED' AND NOT EXISTS (SELECT 1 FROM economic_structures s
            WHERE s.id = NEW.structure_id AND s.has_predicted AND NOT s.in_pareto
              AND s.formation_status IN ('SCENARIO', 'REJECTED')) THEN
        RAISE EXCEPTION 'structure: predicted participant only in SCENARIO structures';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER structure_candidates_predicted BEFORE INSERT ON structure_candidates
    FOR EACH ROW EXECUTE FUNCTION check_ready_candidate();
CREATE TRIGGER participation_profiles_predicted BEFORE INSERT ON participation_profiles
    FOR EACH ROW EXECUTE FUNCTION check_ready_candidate();

-- Invariant 15 pro potřeby: predikovaná mezera jen bez struktury nebo u scénáře.
CREATE FUNCTION check_predicted_gap() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status = 'PREDICTED' AND NEW.structure_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM economic_structures s
            WHERE s.id = NEW.structure_id AND s.has_predicted AND NOT s.in_pareto
              AND s.formation_status IN ('SCENARIO', 'REJECTED')) THEN
        RAISE EXCEPTION 'structure: predicted need only in SCENARIO structures';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER formation_opportunities_predicted BEFORE INSERT ON formation_opportunities
    FOR EACH ROW EXECUTE FUNCTION check_predicted_gap();

-- porovnání odkazů bez ohledu na velikost písmen a oddělovače (pomlčky, mezery, tečky...)
CREATE FUNCTION alnum(x TEXT) RETURNS TEXT LANGUAGE sql IMMUTABLE AS $$
    SELECT regexp_replace(lower(x), '[^0-9a-z]', '', 'g')
$$;

-- Invariant 14, souběh: každé vložení NFP i příspěvku nejdřív zapíše do jednoho společného řádku zámku.
-- Druhá souběžná transakce v READ COMMITTED počká na potvrzení první a další dotaz už vidí její data;
-- REPEATABLE READ a SERIALIZABLE druhou transakci odmítnou (could not serialize). Teprve potom kontrola odkazu.
CREATE TABLE nfp_reference_guard (
    guard_key TEXT PRIMARY KEY CHECK (guard_key = 'nfp'),
    touched BIGINT NOT NULL DEFAULT 1
);
INSERT INTO nfp_reference_guard (guard_key) VALUES ('nfp');   -- řádek existuje od začátku (ochranný trigger až níže)
CREATE FUNCTION touch_nfp_guard() RETURNS VOID LANGUAGE sql VOLATILE AS $$
    INSERT INTO nfp_reference_guard (guard_key) VALUES ('nfp')
    ON CONFLICT (guard_key) DO UPDATE SET touched = nfp_reference_guard.touched + 1
$$;
CREATE FUNCTION nfp_guard_only_from_trigger() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF pg_trigger_depth() < 2 THEN
        RAISE EXCEPTION 'nfp_reference_guard is maintained by triggers only';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER nfp_reference_guard_guard BEFORE INSERT OR UPDATE OR DELETE ON nfp_reference_guard
    FOR EACH ROW EXECUTE FUNCTION nfp_guard_only_from_trigger();
CREATE TRIGGER nfp_reference_guard_no_truncate BEFORE TRUNCATE ON nfp_reference_guard
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

-- Invariant 14: kredit, odměna ani žádný příspěvek se neodvozuje od záznamu NFP (ID ani kód v odkazu).
CREATE FUNCTION check_contribution_not_from_permit() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    PERFORM touch_nfp_guard();
    IF EXISTS (SELECT 1 FROM network_formation_permits n
               WHERE position(alnum(n.id::text) IN alnum(NEW.evidence_reference)) > 0
                  OR position(alnum(n.permit_code) IN alnum(NEW.evidence_reference)) > 0
                  OR position(alnum(split_part(n.permit_code, '-', 3)) IN alnum(NEW.evidence_reference)) > 0) THEN
        RAISE EXCEPTION 'contribution: evidence must not be a network formation permit';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER contribution_records_not_from_permit BEFORE INSERT ON contribution_records
    FOR EACH ROW EXECUTE FUNCTION check_contribution_not_from_permit();

-- i obráceně: NFP nejde založit, když už nějaký příspěvek odkazuje na jeho ID, kód nebo jeho jednoznačnou část
CREATE FUNCTION check_permit_not_referenced() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE tag TEXT := lower(split_part(NEW.permit_code, '-', 3));
BEGIN
    PERFORM touch_nfp_guard();
    IF EXISTS (SELECT 1 FROM contribution_records c
               WHERE position(alnum(NEW.id::text) IN alnum(c.evidence_reference)) > 0
                  OR position(alnum(tag) IN alnum(c.evidence_reference)) > 0) THEN
        RAISE EXCEPTION 'permit: a contribution already references this permit';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER network_formation_permits_not_referenced BEFORE INSERT ON network_formation_permits
    FOR EACH ROW EXECUTE FUNCTION check_permit_not_referenced();

-- Legal: struktura PROPOSED/READY nesmí obsahovat zakázaný vztah; Pareto struktura taky ne.
CREATE FUNCTION check_structure_relationship() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.legal_status <> 'ALLOWED' AND EXISTS (SELECT 1 FROM economic_structures s WHERE s.id = NEW.structure_id
            AND (s.in_pareto OR s.formation_status IN ('PROPOSED', 'READY'))) THEN
        RAISE EXCEPTION 'structure: relationship that is not legally allowed in a proposed or Pareto structure';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER structure_relationships_legal BEFORE INSERT ON structure_relationships
    FOR EACH ROW EXECUTE FUNCTION check_structure_relationship();

-- EPE: nezbytný účastník PROPOSED/READY struktury musí mít přínos ≥ náklad.
CREATE FUNCTION check_essential_profile() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.essential AND NEW.expected_benefit < NEW.expected_cost AND EXISTS (SELECT 1 FROM economic_structures s
            WHERE s.id = NEW.structure_id AND s.formation_status IN ('PROPOSED', 'READY')) THEN
        RAISE EXCEPTION 'structure: essential participant with benefit below cost';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER participation_profiles_essential BEFORE INSERT ON participation_profiles
    FOR EACH ROW EXECUTE FUNCTION check_essential_profile();

-- neměnná historie
DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['economic_structures', 'structure_candidates', 'structure_relationships',
        'formation_opportunities', 'participation_profiles', 'network_formation_permits', 'contribution_records',
        'structure_scenarios'] LOOP
        EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION forbid_change()',
                       t || '_no_update', t);
        EXECUTE format('CREATE TRIGGER %I BEFORE TRUNCATE ON %I FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()',
                       t || '_no_truncate', t);
    END LOOP;
END $$;
