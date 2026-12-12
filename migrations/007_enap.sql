-- T-001 v6 / M4: RHE 1.4 ENAP (týmová verze; nahrazuje modul clale_core/enap.py z 004_activation_protocol, jehož tabulky zůstávají beze změny) (Economic Network Activation Protocol), offline.
-- 9 tabulek z oddílu VIII + tření (ETF) + historie. Doplněno o měnu, jednotky, platnost, verzi metodiky
-- a neměnnou historii. Nic se tu neodesílá: stav CONTACTED jde zapsat jen s odkazem na odeslání člověkem.
--
-- Invarianty:
--   16 případ se nedostane do ACTIVE bez AAG = PASS a bez souhlasu všech nezbytných účastníků;
--      nepovolený přechod stavu databáze odmítne
--   17 EAC vznikne jen z ověřeného výsledku (VERIFIED) a konkrétního příspěvku; kontakt, predikce ani NFP ne
--   18 součet EAC k jednomu výsledku nepřekročí jeho EAV a stejný příspěvek nezíská dva kredity téhož typu
--   19 EAC-P se nikdy neexportuje jako ověřená hodnota (pohled eac_report)

-- --- číselníky a pomocné funkce ---------------------------------------------------------------------------
CREATE TABLE enap_statuses (
    status TEXT PRIMARY KEY,
    ordinal INT NOT NULL,
    special BOOLEAN NOT NULL
);
INSERT INTO enap_statuses VALUES
    ('DISCOVERED', 1, FALSE), ('VALIDATING', 2, FALSE), ('QUALIFIED', 3, FALSE), ('MATCHING', 4, FALSE),
    ('CONTACT_PENDING', 5, FALSE), ('CONTACTED', 6, FALSE), ('INTERESTED', 7, FALSE),
    ('PARTICIPATION_CONFIRMED', 8, FALSE), ('STRUCTURED', 9, FALSE), ('DUE_DILIGENCE', 10, FALSE),
    ('FINANCING_PREPARATION', 11, FALSE), ('CONTRACT_PENDING', 12, FALSE), ('APPROVED', 13, FALSE),
    ('ACTIVE', 14, FALSE), ('VERIFYING', 15, FALSE), ('SETTLED', 16, FALSE), ('CLOSED', 17, FALSE),
    ('REJECTED', 101, TRUE), ('WITHDRAWN', 102, TRUE), ('SUSPENDED', 103, TRUE), ('EXPIRED', 104, TRUE),
    ('DISPUTED', 105, TRUE);

-- povolené přechody: hlavní řada krok za krokem + zvláštní stavy
CREATE TABLE enap_transitions (
    from_status TEXT NOT NULL REFERENCES enap_statuses(status),
    to_status TEXT NOT NULL REFERENCES enap_statuses(status),
    PRIMARY KEY (from_status, to_status)
);
INSERT INTO enap_transitions
    SELECT a.status, b.status FROM enap_statuses a JOIN enap_statuses b ON b.ordinal = a.ordinal + 1
    WHERE NOT a.special AND NOT b.special;
INSERT INTO enap_transitions VALUES ('VALIDATING', 'DISCOVERED');        -- nedostatek důkazů: zpět
-- před realizací lze případ zamítnout, stáhnout, pozastavit nebo nechat vypršet
INSERT INTO enap_transitions
    SELECT s.status, x.to_status FROM enap_statuses s
    CROSS JOIN (VALUES ('REJECTED'), ('WITHDRAWN'), ('SUSPENDED'), ('EXPIRED')) AS x(to_status)
    WHERE NOT s.special AND s.ordinal <= 13;
INSERT INTO enap_transitions VALUES
    ('ACTIVE', 'SUSPENDED'), ('ACTIVE', 'DISPUTED'), ('VERIFYING', 'DISPUTED'), ('SETTLED', 'DISPUTED'),
    ('DISPUTED', 'VERIFYING'), ('DISPUTED', 'CLOSED'),
    ('REJECTED', 'CLOSED'), ('WITHDRAWN', 'CLOSED'), ('EXPIRED', 'CLOSED');
-- SUSPENDED → zpět jen do stavu, ze kterého byl případ pozastaven (kontroluje trigger), nebo uzavřít
INSERT INTO enap_transitions
    SELECT 'SUSPENDED', status FROM enap_statuses WHERE NOT special AND ordinal <= 14;
INSERT INTO enap_transitions VALUES ('SUSPENDED', 'WITHDRAWN'), ('SUSPENDED', 'EXPIRED');
CREATE TRIGGER enap_statuses_no_change BEFORE INSERT OR UPDATE OR DELETE ON enap_statuses
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER enap_statuses_no_truncate BEFORE TRUNCATE ON enap_statuses
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
CREATE TRIGGER enap_transitions_no_change BEFORE INSERT OR UPDATE OR DELETE ON enap_transitions
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER enap_transitions_no_truncate BEFORE TRUNCATE ON enap_transitions
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

CREATE FUNCTION is_currency(c TEXT) RETURNS BOOLEAN LANGUAGE sql IMMUTABLE AS
$$ SELECT c ~ '^[A-Z]{3}$' $$;
-- odkaz na důkaz: jen povolený formát <druh>:<identifikátor> (pozitivní seznam, ne hledání zakázaných textů)
CREATE FUNCTION is_evidence_ref(r TEXT) RETURNS BOOLEAN LANGUAGE sql IMMUTABLE AS
$$ SELECT r ~ '^(doc|contract|meter|invoice|audit|registry|synthetic):[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$' $$;
CREATE FUNCTION actor_now() RETURNS TEXT LANGUAGE plpgsql STABLE AS $$
DECLARE a TEXT := current_setting('clale.actor', true);
BEGIN
    IF NOT has_value(a) THEN
        RAISE EXCEPTION 'audit: set clale.actor (who makes the change) first';
    END IF;
    RETURN a;
END $$;

-- --- zámky proti souběhu: zápis do společného řádku (READ COMMITTED počká a pak vidí potvrzená data,
-- REPEATABLE READ a SERIALIZABLE druhou transakci odmítnou). FOR UPDATE samo v REPEATABLE READ nestačí. ---
CREATE TABLE enap_guard (
    guard_kind TEXT NOT NULL CHECK (guard_kind IN ('case', 'outcome')),
    guard_id UUID NOT NULL,
    touched BIGINT NOT NULL DEFAULT 1,
    PRIMARY KEY (guard_kind, guard_id)
);
CREATE FUNCTION touch_enap_guard(kind TEXT, gid UUID) RETURNS VOID LANGUAGE sql VOLATILE AS $$
    INSERT INTO enap_guard (guard_kind, guard_id) VALUES (kind, gid)
    ON CONFLICT (guard_kind, guard_id) DO UPDATE SET touched = enap_guard.touched + 1
$$;
-- tabulky, do kterých smí zapisovat jen trigger (historie, zámky)
CREATE FUNCTION only_from_trigger() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF pg_trigger_depth() < 2 THEN
        RAISE EXCEPTION '%: maintained by triggers only', TG_TABLE_NAME;
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER enap_guard_only_trigger BEFORE INSERT OR UPDATE OR DELETE ON enap_guard
    FOR EACH ROW EXECUTE FUNCTION only_from_trigger();
CREATE TRIGGER enap_guard_no_truncate BEFORE TRUNCATE ON enap_guard
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

-- --- 1 activation_cases -------------------------------------------------------------------------------------
CREATE TABLE activation_cases (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    opportunity_id UUID NOT NULL,
    structure_id UUID REFERENCES economic_structures(id),
    network_id UUID REFERENCES economic_networks(id),
    case_name TEXT NOT NULL CHECK (has_value(case_name)),
    status TEXT NOT NULL DEFAULT 'DISCOVERED' REFERENCES enap_statuses(status),
    validation_score NUMERIC CHECK (in_unit(validation_score)),               -- OVI 0–100
    expected_value NUMERIC CHECK (finite_num(expected_value)),
    currency TEXT NOT NULL DEFAULT 'EUR' CHECK (is_currency(currency)),
    methodology_version TEXT NOT NULL CHECK (has_value(methodology_version)),
    valid_until TIMESTAMPTZ,
    synthetic BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE activation_case_history (
    id BIGSERIAL PRIMARY KEY,
    activation_case_id UUID NOT NULL REFERENCES activation_cases(id),
    from_status TEXT,
    to_status TEXT NOT NULL,
    validation_score NUMERIC,
    actor TEXT NOT NULL CHECK (has_value(actor)),
    reason TEXT,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TRIGGER activation_case_history_no_update BEFORE UPDATE OR DELETE ON activation_case_history
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER activation_case_history_only_trigger BEFORE INSERT ON activation_case_history
    FOR EACH ROW EXECUTE FUNCTION only_from_trigger();               -- historii nejde padělat ručním INSERT
CREATE TRIGGER activation_case_history_no_truncate BEFORE TRUNCATE ON activation_case_history
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

-- --- 2 enap_participants ------------------------------------------------------------------------------
CREATE TABLE enap_participants (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    activation_case_id UUID NOT NULL REFERENCES activation_cases(id),
    entity_id UUID NOT NULL,
    external_ref TEXT NOT NULL CHECK (has_value(external_ref)),
    economic_role TEXT NOT NULL CHECK (has_value(economic_role)),
    essential BOOLEAN NOT NULL,
    engagement_status TEXT NOT NULL DEFAULT 'NOT_CONTACTED' CHECK (engagement_status IN
        ('NOT_CONTACTED', 'DRAFT_PREPARED', 'CONTACTED', 'INTERESTED', 'NOT_INTERESTED', 'NO_RESPONSE')),
    consent_status TEXT NOT NULL DEFAULT 'NONE' CHECK (consent_status IN ('NONE', 'GRANTED', 'REFUSED', 'WITHDRAWN')),
    consent_reference TEXT CHECK (consent_reference IS NULL OR is_evidence_ref(consent_reference)),
    participation_status TEXT NOT NULL DEFAULT 'CANDIDATE' CHECK (participation_status IN
        ('CANDIDATE', 'CONFIRMED', 'DECLINED', 'LEFT')),
    UNIQUE (activation_case_id, entity_id),
    UNIQUE (activation_case_id, id),
    -- souhlas je doložený: GRANTED jen s odkazem na důkaz
    CHECK (consent_status <> 'GRANTED' OR consent_reference IS NOT NULL)
);
CREATE TABLE enap_participant_history (
    id BIGSERIAL PRIMARY KEY,
    participant_id UUID NOT NULL REFERENCES enap_participants(id),
    engagement_status TEXT NOT NULL,
    consent_status TEXT NOT NULL,
    consent_reference TEXT,
    participation_status TEXT NOT NULL,
    actor TEXT NOT NULL CHECK (has_value(actor)),
    changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TRIGGER enap_participant_history_no_update BEFORE UPDATE OR DELETE ON enap_participant_history
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER enap_participant_history_only_trigger BEFORE INSERT ON enap_participant_history
    FOR EACH ROW EXECUTE FUNCTION only_from_trigger();
CREATE TRIGGER enap_participant_history_no_truncate BEFORE TRUNCATE ON enap_participant_history
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

-- --- 3 engagement_events (EAE): koncept, ruční odeslání člověkem, odpověď -------------------------------------
CREATE TABLE engagement_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    activation_case_id UUID NOT NULL,
    participant_id UUID NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('DRAFT_PREPARED', 'SENT_BY_HUMAN', 'RESPONSE_RECORDED')),
    event_timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    draft JSONB,
    sent_by TEXT,
    communication_reference TEXT CHECK (communication_reference IS NULL OR is_evidence_ref(communication_reference)),
    response_status TEXT CHECK (response_status IN ('INTERESTED', 'NOT_INTERESTED', 'NO_RESPONSE')),
    FOREIGN KEY (activation_case_id, participant_id) REFERENCES enap_participants(activation_case_id, id),
    CHECK (event_type <> 'DRAFT_PREPARED' OR (draft IS NOT NULL AND sent_by IS NULL AND communication_reference IS NULL)),
    -- odeslání zapisuje jen člověk, který zprávu skutečně odeslal, s odkazem na odeslanou zprávu
    CHECK (event_type <> 'SENT_BY_HUMAN' OR (has_value(sent_by) AND communication_reference IS NOT NULL)),
    CHECK (event_type <> 'RESPONSE_RECORDED' OR (response_status IS NOT NULL AND communication_reference IS NOT NULL))
);
CREATE TRIGGER engagement_events_no_update BEFORE UPDATE OR DELETE ON engagement_events
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER engagement_events_no_truncate BEFORE TRUNCATE ON engagement_events
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

-- koncept zprávy musí obsahovat všech 7 náležitostí komunikace z RHE 1.4, fáze 3
CREATE FUNCTION check_engagement_draft() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.event_type = 'DRAFT_PREPARED' AND NOT (NEW.draft ?& ARRAY['prepared_by', 'why_contacted', 'data_used',
            'verified', 'assumptions', 'expected_cooperation', 'how_to_respond']) THEN
        RAISE EXCEPTION 'engagement: draft is missing required communication elements';
    END IF;
    IF NEW.event_type = 'SENT_BY_HUMAN' AND NOT EXISTS (SELECT 1 FROM engagement_events e
            WHERE e.participant_id = NEW.participant_id AND e.event_type = 'DRAFT_PREPARED') THEN
        RAISE EXCEPTION 'engagement: nothing can be sent before a draft exists';
    END IF;
    IF NEW.event_type = 'RESPONSE_RECORDED' AND NOT EXISTS (SELECT 1 FROM engagement_events e
            WHERE e.participant_id = NEW.participant_id AND e.event_type = 'SENT_BY_HUMAN') THEN
        RAISE EXCEPTION 'engagement: a response needs a message sent by a human to that participant';
    END IF;
    IF NEW.event_type = 'SENT_BY_HUMAN' THEN
        -- odeslání zapisuje ten, kdo je přihlášený jako autor změny (clale.actor), nikdy kód CLALE
        IF NEW.sent_by IS DISTINCT FROM actor_now() OR actor_now() ~* '(clale|enap|automat|bot|system)' THEN
            RAISE EXCEPTION 'engagement: SENT_BY_HUMAN must be recorded by the human who sent it (sent_by = actor)';
        END IF;
        -- smyšlený odkaz synthetic:… jen u syntetického případu
        IF NEW.communication_reference LIKE 'synthetic:%' AND NOT EXISTS (SELECT 1 FROM activation_cases
                WHERE id = NEW.activation_case_id AND synthetic) THEN
            RAISE EXCEPTION 'engagement: a synthetic reference is allowed only in a synthetic case';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER engagement_events_draft BEFORE INSERT ON engagement_events
    FOR EACH ROW EXECUTE FUNCTION check_engagement_draft();

-- --- 4 enap_approvals (AAG a další schválení) ---------------------------------------------------------
CREATE TABLE enap_approvals (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    activation_case_id UUID NOT NULL REFERENCES activation_cases(id),
    approval_type TEXT NOT NULL CHECK (approval_type IN ('AAG', 'PARTICIPANT', 'FINANCING', 'LEGAL', 'VERIFICATION')),
    approver_entity_id UUID,
    status TEXT NOT NULL CHECK (status IN ('PASS', 'CONDITIONAL_PASS', 'BLOCKED', 'APPROVED', 'REFUSED')),
    checks JSONB,
    unmet_conditions TEXT[] NOT NULL DEFAULT '{}',
    evidence_reference TEXT CHECK (evidence_reference IS NULL OR is_evidence_ref(evidence_reference)),
    methodology_version TEXT NOT NULL CHECK (has_value(methodology_version)),
    approved_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    seq BIGSERIAL NOT NULL UNIQUE,
    -- AAG: PASS / CONDITIONAL_PASS / BLOCKED se všemi 9 kontrolami; podmíněné schválení jmenuje nesplněné podmínky
    CHECK (approval_type <> 'AAG' OR (status IN ('PASS', 'CONDITIONAL_PASS', 'BLOCKED') AND checks ?& ARRAY[
        'regulatory', 'participants_verified', 'consents', 'contract_ready', 'financing_ready',
        'technical_feasibility', 'most_equilibrium', 'evidence', 'execution_risk'])),
    CHECK (status NOT IN ('CONDITIONAL_PASS', 'BLOCKED') OR cardinality(unmet_conditions) > 0),
    CHECK (status <> 'PASS' OR cardinality(unmet_conditions) = 0)
);
-- AAG: stav i seznam nesplněných podmínek musí odpovídat hodnotám 9 kontrol (stejně jako enap.aag v Pythonu)
CREATE FUNCTION check_aag() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE unmet TEXT[]; expect TEXT;
BEGIN
    IF NEW.approval_type <> 'AAG' THEN
        RETURN NEW;
    END IF;
    SELECT COALESCE(array_agg(k ORDER BY o), '{}') INTO unmet FROM unnest(ARRAY['regulatory',
        'participants_verified', 'consents', 'contract_ready', 'financing_ready', 'technical_feasibility',
        'most_equilibrium', 'evidence', 'execution_risk']) WITH ORDINALITY AS t(k, o)
        WHERE jsonb_typeof(NEW.checks -> k) IS DISTINCT FROM 'boolean' OR NOT (NEW.checks ->> k)::boolean;
    IF unmet && ARRAY['regulatory', 'participants_verified', 'consents', 'contract_ready', 'most_equilibrium'] THEN
        expect := 'BLOCKED';
    ELSIF cardinality(unmet) > 0 THEN
        expect := 'CONDITIONAL_PASS';
    ELSE
        expect := 'PASS';
    END IF;
    IF NEW.status <> expect OR NOT (NEW.unmet_conditions @> unmet AND unmet @> NEW.unmet_conditions) THEN
        RAISE EXCEPTION 'AAG: status % / unmet % do not match the checks (expected % / %)',
            NEW.status, NEW.unmet_conditions, expect, unmet;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER enap_approvals_aag BEFORE INSERT ON enap_approvals
    FOR EACH ROW EXECUTE FUNCTION check_aag();
CREATE TRIGGER enap_approvals_no_update BEFORE UPDATE OR DELETE ON enap_approvals
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER enap_approvals_no_truncate BEFORE TRUNCATE ON enap_approvals
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

-- --- 5 contractual_records (CGP): jen evidence dokumentů, podpis zajišťují oprávněné osoby ---------------------
CREATE TABLE contractual_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    activation_case_id UUID NOT NULL REFERENCES activation_cases(id),
    contract_type TEXT NOT NULL CHECK (contract_type IN ('NDA', 'COOPERATION', 'FRAMEWORK', 'SUPPLY', 'SERVICES',
        'COORDINATION', 'FINANCING', 'VERIFICATION', 'INTERMEDIARY_FEE', 'COST_SHARING')),
    parties TEXT[] NOT NULL CHECK (cardinality(parties) >= 2),
    subject TEXT NOT NULL CHECK (has_value(subject)),
    document_reference TEXT NOT NULL CHECK (is_evidence_ref(document_reference)),
    contract_status TEXT NOT NULL CHECK (contract_status IN ('DRAFT', 'UNDER_REVIEW', 'SIGNED', 'TERMINATED')),
    signed_by TEXT,
    jurisdiction TEXT NOT NULL CHECK (has_value(jurisdiction)),
    effective_date DATE,
    expiry_date DATE,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (contract_status <> 'SIGNED' OR (has_value(signed_by) AND effective_date IS NOT NULL)),
    CHECK (expiry_date IS NULL OR effective_date IS NULL OR expiry_date >= effective_date)
);
CREATE TRIGGER contractual_records_no_update BEFORE UPDATE OR DELETE ON contractual_records
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER contractual_records_no_truncate BEFORE TRUNCATE ON contractual_records
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

-- --- ETF: tření, které brání realizaci ---------------------------------------------------------------------
CREATE TABLE activation_frictions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    friction_code TEXT NOT NULL UNIQUE CHECK (friction_code ~ '^FRICTION-[0-9]{4}-[0-9A-F]{8}$'),   -- FRICTION_ID
    activation_case_id UUID NOT NULL REFERENCES activation_cases(id),
    friction_type TEXT NOT NULL CHECK (friction_type IN ('CERTIFICATION', 'CAPACITY', 'PAYMENT_TERMS',
        'WORKING_CAPITAL', 'INSURANCE', 'MISSING_INTEGRATOR', 'COORDINATION_COST', 'TRUST', 'REGULATORY')),
    friction_cost NUMERIC NOT NULL CHECK (finite_nonneg(friction_cost)),
    removal_cost NUMERIC CHECK (finite_nonneg(removal_cost)),
    currency TEXT NOT NULL DEFAULT 'EUR' CHECK (is_currency(currency)),
    status TEXT NOT NULL CHECK (status IN ('IDENTIFIED', 'REMOVED', 'ACCEPTED')),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TRIGGER activation_frictions_no_update BEFORE UPDATE OR DELETE ON activation_frictions
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER activation_frictions_no_truncate BEFORE TRUNCATE ON activation_frictions
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

-- --- 6 economic_outcomes (EVV) ------------------------------------------------------------------------------
CREATE TABLE economic_outcomes (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),                            -- ECONOMIC_OUTCOME_ID
    activation_case_id UUID NOT NULL REFERENCES activation_cases(id),
    outcome_type TEXT NOT NULL CHECK (has_value(outcome_type)),
    realized_value NUMERIC NOT NULL CHECK (finite_num(realized_value)),
    counterfactual_value NUMERIC NOT NULL CHECK (finite_num(counterfactual_value)),
    incremental_cost NUMERIC NOT NULL CHECK (finite_nonneg(incremental_cost)),
    activation_cost NUMERIC NOT NULL DEFAULT 0 CHECK (finite_nonneg(activation_cost)),
    friction_cost NUMERIC NOT NULL DEFAULT 0 CHECK (finite_nonneg(friction_cost)),
    -- EAV = V_realized − V_counterfactual − C_incremental; EAV_activation = V_realized − C_activation − C_friction − V_cf
    eav NUMERIC GENERATED ALWAYS AS (realized_value - counterfactual_value - incremental_cost) STORED,
    eav_activation NUMERIC GENERATED ALWAYS AS
        (realized_value - activation_cost - friction_cost - counterfactual_value) STORED,
    currency TEXT NOT NULL DEFAULT 'EUR' CHECK (is_currency(currency)),
    unit TEXT NOT NULL CHECK (has_value(unit)),
    valuation_method TEXT NOT NULL CHECK (has_value(valuation_method)),
    methodology_version TEXT NOT NULL CHECK (has_value(methodology_version)),
    verification_status TEXT NOT NULL CHECK (verification_status IN ('PREDICTED', 'MEASURED', 'VERIFIED', 'REJECTED')),
    verified_by TEXT,
    verification_reference TEXT CHECK (verification_reference IS NULL OR is_evidence_ref(verification_reference)),
    verified_at TIMESTAMPTZ,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (activation_case_id, id),
    CHECK (verification_status <> 'VERIFIED' OR
           (has_value(verified_by) AND verification_reference IS NOT NULL AND verified_at IS NOT NULL))
);
CREATE UNIQUE INDEX economic_outcomes_one_verified ON economic_outcomes
    (activation_case_id, regexp_replace(lower(outcome_type), '[^[:alnum:]]', '', 'g'))
    WHERE verification_status = 'VERIFIED';  -- typ se porovnává bez velikosti písmen, mezer a interpunkce                    -- stejný výsledek nejde ověřit dvakrát
CREATE TRIGGER economic_outcomes_no_update BEFORE UPDATE OR DELETE ON economic_outcomes
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER economic_outcomes_no_truncate BEFORE TRUNCATE ON economic_outcomes
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

-- výsledek vzniká jen u případu, který se realizoval
CREATE FUNCTION check_outcome_case() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM activation_cases c WHERE c.id = NEW.activation_case_id
                   AND c.status IN ('ACTIVE', 'VERIFYING', 'DISPUTED')) THEN
        RAISE EXCEPTION 'outcome: case is not ACTIVE, VERIFYING or DISPUTED';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER economic_outcomes_case BEFORE INSERT ON economic_outcomes
    FOR EACH ROW EXECUTE FUNCTION check_outcome_case();

-- --- 7 outcome_contributions (CVS, DCI): příspěvek k ověřenému výsledku -------------------------------------
-- RHE 1.4 contribution_records; tabulka contribution_records z RHE 1.3 zůstává pro analytické příspěvky
-- ke struktuře (Shapley/marginální, vždy PREDICTED). Kredit se váže jen na tuto tabulku (cizí klíč).
CREATE TABLE outcome_contributions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),                            -- CONTRIBUTION_ID
    activation_case_id UUID NOT NULL,
    economic_outcome_id UUID NOT NULL,
    participant_id UUID NOT NULL,
    contribution_type TEXT NOT NULL CHECK (contribution_type IN ('ORIGINATION', 'SUPPLY', 'TECHNOLOGY',
        'INTEGRATION', 'FINANCING', 'VERIFICATION', 'COORDINATION')),
    marginal_contribution NUMERIC NOT NULL CHECK (finite_num(marginal_contribution)),   -- MC_i
    evidenced_impact NUMERIC NOT NULL CHECK (finite_nonneg(evidenced_impact)),           -- EV_i
    responsibility_risk NUMERIC NOT NULL CHECK (in_unit(responsibility_risk)),           -- R_i 0–100
    evidence_quality NUMERIC NOT NULL CHECK (in_unit(evidence_quality)),                 -- E_i 0–100
    measured_contribution NUMERIC NOT NULL CHECK (finite_nonneg(measured_contribution)), -- CV_i v měně výsledku
    evidence_reference TEXT NOT NULL CHECK (is_evidence_ref(evidence_reference)),
    verification_status TEXT NOT NULL CHECK (verification_status IN ('UNVERIFIED', 'VERIFIED', 'REJECTED')),
    methodology_version TEXT NOT NULL CHECK (has_value(methodology_version)),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (activation_case_id, economic_outcome_id) REFERENCES economic_outcomes(activation_case_id, id),
    FOREIGN KEY (activation_case_id, participant_id) REFERENCES enap_participants(activation_case_id, id),
    UNIQUE (economic_outcome_id, participant_id, contribution_type)            -- DCI: žádné dvojí započtení
);
CREATE TRIGGER outcome_contributions_no_update BEFORE UPDATE OR DELETE ON outcome_contributions
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER outcome_contributions_no_truncate BEFORE TRUNCATE ON outcome_contributions
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

-- DCI: součet příspěvků k výsledku nepřekročí jeho EAV (kladné); zámek řádku výsledku serializuje souběh
CREATE FUNCTION check_contribution_total() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE cap NUMERIC; used NUMERIC;
BEGIN
    PERFORM touch_enap_guard('outcome', NEW.economic_outcome_id);
    SELECT GREATEST(eav, 0) INTO cap FROM economic_outcomes WHERE id = NEW.economic_outcome_id;
    SELECT COALESCE(sum(measured_contribution), 0) INTO used FROM outcome_contributions
        WHERE economic_outcome_id = NEW.economic_outcome_id;
    IF used + NEW.measured_contribution > cap THEN
        RAISE EXCEPTION 'DCI: contributions % exceed EAV % of the outcome', used + NEW.measured_contribution, cap;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER outcome_contributions_total BEFORE INSERT ON outcome_contributions
    FOR EACH ROW EXECUTE FUNCTION check_contribution_total();

-- --- 8 enap_credits (EAC-P / EAC-V / EAC-S) ---------------------------------------------------
CREATE TABLE enap_credits (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    contribution_id UUID NOT NULL REFERENCES outcome_contributions(id),
    credit_type TEXT NOT NULL CHECK (credit_type IN ('EAC-P', 'EAC-V', 'EAC-S')),
    credit_amount NUMERIC NOT NULL CHECK (finite_nonneg(credit_amount)),
    credit_status TEXT NOT NULL CHECK (credit_status IN ('PROVISIONAL', 'VERIFIED', 'SETTLED')),
    methodology_version TEXT NOT NULL CHECK (has_value(methodology_version)),
    issued_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (contribution_id, credit_type),                                    -- inv. 18: jeden kredit daného typu
    CHECK ((credit_type, credit_status) IN (('EAC-P', 'PROVISIONAL'), ('EAC-V', 'VERIFIED'), ('EAC-S', 'SETTLED')))
);
CREATE TRIGGER enap_credits_no_update BEFORE UPDATE OR DELETE ON enap_credits
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER enap_credits_no_truncate BEFORE TRUNCATE ON enap_credits
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

-- --- 9 settlement_records: jen stav vypořádání, žádná částka ani převod -------------------------------------
CREATE TABLE settlement_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    credit_id UUID NOT NULL REFERENCES enap_credits(id),
    settlement_type TEXT NOT NULL CHECK (settlement_type IN ('INTERNAL_RECORD', 'CONTRACTUAL')),
    settlement_reference TEXT NOT NULL CHECK (is_evidence_ref(settlement_reference)),
    settlement_status TEXT NOT NULL CHECK (settlement_status IN ('PENDING', 'COMPLETED', 'FAILED')),
    settled_at TIMESTAMPTZ,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CHECK (settlement_status <> 'COMPLETED' OR settled_at IS NOT NULL)
);
CREATE TRIGGER settlement_records_no_update BEFORE UPDATE OR DELETE ON settlement_records
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER settlement_records_no_truncate BEFORE TRUNCATE ON settlement_records
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
CREATE FUNCTION check_settlement_credit() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM enap_credits WHERE id = NEW.credit_id AND credit_type = 'EAC-V') THEN
        RAISE EXCEPTION 'settlement: only an EAC-V credit can be settled';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER settlement_records_credit BEFORE INSERT ON settlement_records
    FOR EACH ROW EXECUTE FUNCTION check_settlement_credit();

-- inv. 17 a 18: kredit jen z ověřeného výsledku a ověřeného příspěvku, P → V → S, součet ≤ EAV výsledku
CREATE FUNCTION check_credit() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE o RECORD; c RECORD; used NUMERIC;
BEGIN
    SELECT * INTO c FROM outcome_contributions WHERE id = NEW.contribution_id;
    PERFORM touch_enap_guard('outcome', c.economic_outcome_id);                       -- serializuje souběh
    SELECT * INTO o FROM economic_outcomes WHERE id = c.economic_outcome_id;
    IF o.verification_status <> 'VERIFIED' THEN
        RAISE EXCEPTION 'EAC: outcome is not VERIFIED';
    END IF;
    IF c.verification_status <> 'VERIFIED' THEN
        RAISE EXCEPTION 'EAC: contribution is not VERIFIED';
    END IF;
    IF NEW.credit_amount > c.measured_contribution THEN
        RAISE EXCEPTION 'EAC: credit % exceeds the measured contribution %', NEW.credit_amount, c.measured_contribution;
    END IF;
    IF NEW.credit_type = 'EAC-V' AND NOT EXISTS (SELECT 1 FROM enap_credits
            WHERE contribution_id = NEW.contribution_id AND credit_type = 'EAC-P' AND credit_amount = NEW.credit_amount) THEN
        RAISE EXCEPTION 'EAC: EAC-V needs an EAC-P with the same amount';
    END IF;
    -- rozhoduje poslední schválení VERIFICATION (pozdější REFUSED ověření ruší)
    IF NEW.credit_type = 'EAC-V' AND (SELECT a.status FROM enap_approvals a
            WHERE a.activation_case_id = o.activation_case_id AND a.approval_type = 'VERIFICATION'
            ORDER BY a.approved_at DESC, a.seq DESC LIMIT 1) IS DISTINCT FROM 'APPROVED' THEN
        RAISE EXCEPTION 'EAC: EAC-V needs an approved verification of the case (latest VERIFICATION)';
    END IF;
    -- kredit jen účastníkovi s potvrzenou účastí
    IF NOT EXISTS (SELECT 1 FROM enap_participants p WHERE p.id = c.participant_id
            AND p.participation_status = 'CONFIRMED') THEN
        RAISE EXCEPTION 'EAC: participant has no confirmed participation';
    END IF;
    -- rozhoduje poslední záznam o vypořádání EAC-V (pozdější FAILED dřívější COMPLETED ruší)
    IF NEW.credit_type = 'EAC-S' AND (SELECT s.settlement_status FROM enap_credits v
            JOIN settlement_records s ON s.credit_id = v.id
            WHERE v.contribution_id = NEW.contribution_id AND v.credit_type = 'EAC-V'
              AND v.credit_amount = NEW.credit_amount
            ORDER BY s.recorded_at DESC, s.id DESC LIMIT 1) IS DISTINCT FROM 'COMPLETED' THEN
        RAISE EXCEPTION 'EAC: EAC-S needs a completed settlement of the EAC-V credit';
    END IF;
    SELECT COALESCE(sum(k.credit_amount), 0) INTO used FROM enap_credits k
        JOIN outcome_contributions x ON x.id = k.contribution_id
        WHERE x.economic_outcome_id = c.economic_outcome_id AND k.credit_type = NEW.credit_type;
    IF used + NEW.credit_amount > GREATEST(o.eav, 0) THEN
        RAISE EXCEPTION 'DCI: % credits % exceed EAV %', NEW.credit_type, used + NEW.credit_amount, o.eav;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER enap_credits_check BEFORE INSERT ON enap_credits
    FOR EACH ROW EXECUTE FUNCTION check_credit();

-- inv. 19: jediný exportní pohled; EAC-P nikdy nenese ověřenou hodnotu
CREATE VIEW eac_report AS
SELECT k.id, k.contribution_id, x.economic_outcome_id, x.activation_case_id, k.credit_type, k.credit_status,
       CASE WHEN k.credit_type = 'EAC-P' THEN NULL ELSE k.credit_amount END AS verified_amount,
       CASE WHEN k.credit_type = 'EAC-P' THEN k.credit_amount END AS provisional_amount,
       CASE WHEN k.credit_type = 'EAC-P' THEN 'PROVISIONAL – NOT A VERIFIED ECONOMIC VALUE'
            ELSE k.credit_status END AS label,
       o.currency, k.methodology_version, k.issued_at
FROM enap_credits k
JOIN outcome_contributions x ON x.id = k.contribution_id
JOIN economic_outcomes o ON o.id = x.economic_outcome_id;

-- --- stavový automat ----------------------------------------------------------------------------------------
CREATE FUNCTION check_case_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status <> 'DISCOVERED' THEN
        RAISE EXCEPTION 'ENAP: a case starts as DISCOVERED';
    END IF;
    NEW.created_at := NOW();
    NEW.updated_at := NOW();
    RETURN NEW;
END $$;
CREATE TRIGGER activation_cases_insert BEFORE INSERT ON activation_cases
    FOR EACH ROW EXECUTE FUNCTION check_case_insert();

CREATE FUNCTION check_case_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE prev TEXT; aag TEXT;
BEGIN
    IF (NEW.id, NEW.opportunity_id, NEW.structure_id, NEW.network_id, NEW.case_name, NEW.expected_value,
        NEW.currency, NEW.methodology_version, NEW.valid_until, NEW.synthetic, NEW.created_at)
       IS DISTINCT FROM
       (OLD.id, OLD.opportunity_id, OLD.structure_id, OLD.network_id, OLD.case_name, OLD.expected_value,
        OLD.currency, OLD.methodology_version, OLD.valid_until, OLD.synthetic, OLD.created_at) THEN
        RAISE EXCEPTION 'ENAP: only status and validation score of a case can change';
    END IF;
    IF NEW.validation_score IS DISTINCT FROM OLD.validation_score AND OLD.status NOT IN ('DISCOVERED', 'VALIDATING') THEN
        RAISE EXCEPTION 'ENAP: validation score can change only while validating';
    END IF;
    PERFORM actor_now();
    PERFORM touch_enap_guard('case', NEW.id);
    NEW.updated_at := NOW();
    IF NEW.status = OLD.status THEN
        RETURN NEW;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM enap_transitions WHERE from_status = OLD.status AND to_status = NEW.status) THEN
        RAISE EXCEPTION 'ENAP: transition % -> % is not allowed', OLD.status, NEW.status;
    END IF;
    IF OLD.status = 'SUSPENDED' AND NEW.status NOT IN ('WITHDRAWN', 'EXPIRED') THEN
        SELECT from_status INTO prev FROM activation_case_history WHERE activation_case_id = NEW.id
            AND to_status = 'SUSPENDED' ORDER BY id DESC LIMIT 1;
        IF prev IS DISTINCT FROM NEW.status THEN
            RAISE EXCEPTION 'ENAP: a suspended case returns only to %', prev;
        END IF;
    END IF;
    -- vstupní podmínky jednotlivých stavů
    IF NEW.status = 'QUALIFIED' AND COALESCE(NEW.validation_score, -1) < 60 THEN
        RAISE EXCEPTION 'ENAP: QUALIFIED needs OVI >= 60';
    END IF;
    IF NEW.status = 'CONTACTED' AND NOT EXISTS (SELECT 1 FROM engagement_events
            WHERE activation_case_id = NEW.id AND event_type = 'SENT_BY_HUMAN') THEN
        RAISE EXCEPTION 'ENAP: CONTACTED needs a message sent by a human';
    END IF;
    IF NEW.status = 'INTERESTED' AND NOT EXISTS (SELECT 1 FROM engagement_events
            WHERE activation_case_id = NEW.id AND event_type = 'RESPONSE_RECORDED' AND response_status = 'INTERESTED') THEN
        RAISE EXCEPTION 'ENAP: INTERESTED needs a recorded interested response';
    END IF;
    IF NEW.status = 'PARTICIPATION_CONFIRMED' AND NOT EXISTS (SELECT 1 FROM enap_participants
            WHERE activation_case_id = NEW.id AND participation_status = 'CONFIRMED') THEN
        RAISE EXCEPTION 'ENAP: PARTICIPATION_CONFIRMED needs a confirmed participant';
    END IF;
    IF NEW.status = 'APPROVED' AND NOT EXISTS (SELECT 1 FROM contractual_records
            WHERE activation_case_id = NEW.id AND contract_status = 'SIGNED') THEN
        RAISE EXCEPTION 'ENAP: APPROVED needs a signed contract';
    END IF;
    IF NEW.status = 'ACTIVE' THEN
        -- inv. 16: poslední AAG = PASS a souhlas všech nezbytných účastníků (zámek řádků proti souběhu)
        SELECT status INTO aag FROM enap_approvals WHERE activation_case_id = NEW.id AND approval_type = 'AAG'
            ORDER BY approved_at DESC, seq DESC LIMIT 1;
        IF aag IS DISTINCT FROM 'PASS' THEN
            RAISE EXCEPTION 'ENAP: ACTIVE needs AAG = PASS (latest AAG is %)', COALESCE(aag, 'missing');
        END IF;
        IF NOT EXISTS (SELECT 1 FROM enap_participants WHERE activation_case_id = NEW.id AND essential) THEN
            RAISE EXCEPTION 'ENAP: ACTIVE needs at least one essential participant';
        END IF;
        IF EXISTS (SELECT 1 FROM enap_participants WHERE activation_case_id = NEW.id AND essential
                   AND (consent_status <> 'GRANTED' OR participation_status <> 'CONFIRMED')) THEN
            RAISE EXCEPTION 'ENAP: ACTIVE needs consent and confirmed participation of all essential participants';
        END IF;
    END IF;
    IF NEW.status = 'SETTLED' AND NOT EXISTS (SELECT 1 FROM economic_outcomes
            WHERE activation_case_id = NEW.id AND verification_status = 'VERIFIED') THEN
        RAISE EXCEPTION 'ENAP: SETTLED needs a VERIFIED outcome';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER activation_cases_update BEFORE UPDATE ON activation_cases
    FOR EACH ROW EXECUTE FUNCTION check_case_update();
CREATE TRIGGER activation_cases_no_delete BEFORE DELETE ON activation_cases
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER activation_cases_no_truncate BEFORE TRUNCATE ON activation_cases
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

CREATE FUNCTION log_case() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO activation_case_history (activation_case_id, from_status, to_status, validation_score, actor, reason)
        VALUES (NEW.id, NULL, NEW.status, NEW.validation_score, actor_now(), current_setting('clale.reason', true));
    ELSIF NEW.status IS DISTINCT FROM OLD.status OR NEW.validation_score IS DISTINCT FROM OLD.validation_score THEN
        INSERT INTO activation_case_history (activation_case_id, from_status, to_status, validation_score, actor, reason)
        VALUES (NEW.id, OLD.status, NEW.status, NEW.validation_score, actor_now(), current_setting('clale.reason', true));
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER activation_cases_log AFTER INSERT OR UPDATE ON activation_cases
    FOR EACH ROW EXECUTE FUNCTION log_case();

-- účastník: mění se jen stavy; každá změna jde do historie; souhlas GRANTED jen s odkazem; zámek případu
CREATE FUNCTION check_participant_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.id, NEW.activation_case_id, NEW.entity_id, NEW.external_ref, NEW.economic_role, NEW.essential)
       IS DISTINCT FROM (OLD.id, OLD.activation_case_id, OLD.entity_id, OLD.external_ref, OLD.economic_role,
                         OLD.essential) THEN
        RAISE EXCEPTION 'participant: only engagement, consent and participation status can change';
    END IF;
    PERFORM touch_enap_guard('case', NEW.activation_case_id);
    PERFORM actor_now();
    RETURN NEW;
END $$;
CREATE TRIGGER enap_participants_update BEFORE UPDATE ON enap_participants
    FOR EACH ROW EXECUTE FUNCTION check_participant_update();
CREATE FUNCTION check_participant_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    PERFORM touch_enap_guard('case', NEW.activation_case_id);
    -- účastník přibývá jen před realizací (ne v ACTIVE a později, ani ve zvláštních stavech)
    IF NOT EXISTS (SELECT 1 FROM activation_cases c JOIN enap_statuses s ON s.status = c.status
                   WHERE c.id = NEW.activation_case_id AND NOT s.special AND s.ordinal <= 13) THEN
        RAISE EXCEPTION 'participant: can be added only before the case is ACTIVE';
    END IF;
    PERFORM actor_now();
    RETURN NEW;
END $$;
CREATE TRIGGER enap_participants_insert BEFORE INSERT ON enap_participants
    FOR EACH ROW EXECUTE FUNCTION check_participant_insert();
CREATE TRIGGER enap_participants_no_delete BEFORE DELETE ON enap_participants
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER enap_participants_no_truncate BEFORE TRUNCATE ON enap_participants
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
CREATE FUNCTION log_participant() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO enap_participant_history (participant_id, engagement_status, consent_status, consent_reference,
        participation_status, actor)
    VALUES (NEW.id, NEW.engagement_status, NEW.consent_status, NEW.consent_reference, NEW.participation_status,
            actor_now());
    RETURN NULL;
END $$;
CREATE TRIGGER enap_participants_log AFTER INSERT OR UPDATE ON enap_participants
    FOR EACH ROW EXECUTE FUNCTION log_participant();

-- AAG zapsané souběžně s přechodem do ACTIVE: zámek případu serializuje
CREATE FUNCTION lock_case_for_approval() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    PERFORM touch_enap_guard('case', NEW.activation_case_id);
    RETURN NEW;
END $$;
CREATE TRIGGER enap_approvals_lock BEFORE INSERT ON enap_approvals
    FOR EACH ROW EXECUTE FUNCTION lock_case_for_approval();

-- --- Kontrolor v6, kolo 2 ------------------------------------------------------------------------------------
-- Pořadí a časy auditních záznamů určuje databáze, nikdy klient (seq a čas nejde zadat ručně).
CREATE FUNCTION server_order_approval() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    NEW.seq := nextval(pg_get_serial_sequence('enap_approvals', 'seq'));
    NEW.approved_at := clock_timestamp();
    RETURN NEW;
END $$;
CREATE TRIGGER enap_approvals_server_order BEFORE INSERT ON enap_approvals
    FOR EACH ROW EXECUTE FUNCTION server_order_approval();
CREATE FUNCTION server_time_engagement() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    NEW.event_timestamp := clock_timestamp();
    RETURN NEW;
END $$;
CREATE TRIGGER engagement_events_server_time BEFORE INSERT ON engagement_events
    FOR EACH ROW EXECUTE FUNCTION server_time_engagement();
CREATE FUNCTION server_time_outcome() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    NEW.recorded_at := clock_timestamp();
    IF NEW.verification_status = 'VERIFIED' THEN
        NEW.verified_at := clock_timestamp();
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER economic_outcomes_server_time BEFORE INSERT ON economic_outcomes
    FOR EACH ROW EXECUTE FUNCTION server_time_outcome();

-- Smyšlený odkaz synthetic:… znamená, že se reálně nic nestalo: je dovolený jen u syntetického případu,
-- a to ve všech odkazech (souhlas, komunikace, schválení, smlouva, ověření, příspěvek, vypořádání).
CREATE FUNCTION synthetic_ref_ok(case_id UUID, ref TEXT) RETURNS BOOLEAN LANGUAGE sql STABLE AS
$$ SELECT ref IS NULL OR ref NOT ILIKE '%synthetic:%'
       OR EXISTS (SELECT 1 FROM activation_cases WHERE id = case_id AND synthetic) $$;
CREATE FUNCTION check_synthetic_refs() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE j JSONB := to_jsonb(NEW); col TEXT;
BEGIN
    FOREACH col IN ARRAY TG_ARGV LOOP
        IF NOT synthetic_ref_ok((j ->> 'activation_case_id')::uuid, j ->> col) THEN
            RAISE EXCEPTION '%.%: a synthetic reference is allowed only in a synthetic case', TG_TABLE_NAME, col;
        END IF;
    END LOOP;
    RETURN NEW;
END $$;
CREATE TRIGGER enap_participants_synthetic_ref BEFORE INSERT OR UPDATE ON enap_participants
    FOR EACH ROW EXECUTE FUNCTION check_synthetic_refs('consent_reference');
CREATE TRIGGER engagement_events_synthetic_ref BEFORE INSERT ON engagement_events
    FOR EACH ROW EXECUTE FUNCTION check_synthetic_refs('communication_reference');
CREATE TRIGGER enap_approvals_synthetic_ref BEFORE INSERT ON enap_approvals
    FOR EACH ROW EXECUTE FUNCTION check_synthetic_refs('evidence_reference');
CREATE TRIGGER contractual_records_synthetic_ref BEFORE INSERT OR UPDATE ON contractual_records
    FOR EACH ROW EXECUTE FUNCTION check_synthetic_refs('document_reference', 'signed_by');
CREATE TRIGGER economic_outcomes_synthetic_ref BEFORE INSERT ON economic_outcomes
    FOR EACH ROW EXECUTE FUNCTION check_synthetic_refs('verification_reference', 'verified_by');
CREATE TRIGGER outcome_contributions_synthetic_ref BEFORE INSERT ON outcome_contributions
    FOR EACH ROW EXECUTE FUNCTION check_synthetic_refs('evidence_reference');
CREATE FUNCTION check_settlement_synthetic_ref() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NOT synthetic_ref_ok((SELECT c.activation_case_id FROM enap_credits k
            JOIN outcome_contributions c ON c.id = k.contribution_id WHERE k.id = NEW.credit_id),
            NEW.settlement_reference) THEN
        RAISE EXCEPTION 'settlement_records.settlement_reference: a synthetic reference is allowed only in a synthetic case';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER settlement_records_synthetic_ref BEFORE INSERT OR UPDATE ON settlement_records
    FOR EACH ROW EXECUTE FUNCTION check_settlement_synthetic_ref();

-- --- Kontrolor v6, kolo 3 a revize PR 7 -----------------------------------------------------------------------
-- Pořadí schválení se bere podle času serveru (approved_at), ne podle sekvence, kterou jde posunout přes setval.
-- Všechny ostatní auditní časy nastavuje server.
CREATE FUNCTION server_time() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE col TEXT;
BEGIN
    FOREACH col IN ARRAY TG_ARGV LOOP
        NEW := jsonb_populate_record(NEW, jsonb_build_object(col, clock_timestamp()));
    END LOOP;
    RETURN NEW;
END $$;
CREATE TRIGGER enap_credits_server_time BEFORE INSERT ON enap_credits
    FOR EACH ROW EXECUTE FUNCTION server_time('issued_at');
CREATE TRIGGER outcome_contributions_server_time BEFORE INSERT ON outcome_contributions
    FOR EACH ROW EXECUTE FUNCTION server_time('recorded_at');
CREATE TRIGGER contractual_records_server_time BEFORE INSERT ON contractual_records
    FOR EACH ROW EXECUTE FUNCTION server_time('recorded_at');
CREATE TRIGGER activation_frictions_server_time BEFORE INSERT ON activation_frictions
    FOR EACH ROW EXECUTE FUNCTION server_time('recorded_at');
CREATE FUNCTION server_time_settlement() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    NEW.recorded_at := clock_timestamp();
    IF NEW.settlement_status = 'COMPLETED' THEN
        NEW.settled_at := clock_timestamp();
    ELSE
        NEW.settled_at := NULL;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER settlement_records_server_time BEFORE INSERT ON settlement_records
    FOR EACH ROW EXECUTE FUNCTION server_time_settlement();

-- Každý auditně významný zápis musí mít aktéra (clale.actor).
CREATE FUNCTION require_actor() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    PERFORM actor_now();
    RETURN NEW;
END $$;
CREATE TRIGGER enap_approvals_actor BEFORE INSERT ON enap_approvals
    FOR EACH ROW EXECUTE FUNCTION require_actor();
CREATE TRIGGER economic_outcomes_actor BEFORE INSERT ON economic_outcomes
    FOR EACH ROW EXECUTE FUNCTION require_actor();
CREATE TRIGGER outcome_contributions_actor BEFORE INSERT ON outcome_contributions
    FOR EACH ROW EXECUTE FUNCTION require_actor();
CREATE TRIGGER enap_credits_actor BEFORE INSERT ON enap_credits
    FOR EACH ROW EXECUTE FUNCTION require_actor();
CREATE TRIGGER settlement_records_actor BEFORE INSERT ON settlement_records
    FOR EACH ROW EXECUTE FUNCTION require_actor();
CREATE TRIGGER contractual_records_actor BEFORE INSERT ON contractual_records
    FOR EACH ROW EXECUTE FUNCTION require_actor();
CREATE TRIGGER engagement_events_actor BEFORE INSERT ON engagement_events
    FOR EACH ROW EXECUTE FUNCTION require_actor();
CREATE TRIGGER activation_frictions_actor BEFORE INSERT ON activation_frictions
    FOR EACH ROW EXECUTE FUNCTION require_actor();
