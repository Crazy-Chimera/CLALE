"""SQLite schéma RHE 1.0 (oddíl XV): 26 tabulek s historií a proveniencí.

Každá tabulka je verzovaná: řádek se nikdy nepřepisuje ani nemaže, změna = nový řádek se stejným
`key` a o jedna vyšší `version` a se skutečným časem zápisu. Triggery odmítnou UPDATE, DELETE a každý
INSERT, jehož verze není poslední + 1 nebo jehož id už existuje, takže historii nepřepíše ani
INSERT OR REPLACE (poučení z T-001 v1, Kontrolor kola 1 a 2). Každý řádek nese proveniencí z oddílu III; source_id, retrieved_at
a raw_record_hash jsou povinné, bez nich databáze záznam odmítne.
"""
from .labels import ALL as LABELS
from .rhe import RELATIONSHIP_TYPES
from .scoring import ALL_FEATURES, SUBFEATURES

FACT = "('CONFIRMED', 'VERIFIED')"
HORIZON_VALUES = ("0-6", "6-12", "12-24", "24-60", "BEYOND_60")
ACTIVATION_STAGES = ("CONTACT", "MEETING", "OFFER", "ORDER", "CONTRACT", "REALIZED", "VERIFIED")
# skóre na škále 0–100, které databáze hlídá (invariant 8)
SCORE_COLUMNS = {"entity_regulatory_exposure": ("ris",), "demand_predictions": ("fdi", "confidence_score"),
                 "suppliers": ("scs",), "opportunity_scores": ("value",),
                 "market_gaps": ("egi",), "opportunities": ("ops",), "entity_relationships": ("confidence",),
                 "synergy_networks": ("sns",)}
VERIFICATION_STATUSES = ("UNVERIFIED", "PARTIALLY_VERIFIED", "VERIFIED", "CONFIRMED", "PREDICTED", "REJECTED",
                         "SYNTHETIC")
# Povinné textové pole musí obsahovat aspoň jedno písmeno nebo číslici ASCII. Bílé znaky (i Unicode
# mezery, ZWSP, BOM) samy o sobě hodnotou nejsou; whitelist je bezpečnější než výčet bílých znaků.
def _has_value(col: str) -> str:
    return f"({col} IS NOT NULL AND {col} GLOB '*[0-9A-Za-z]*')"


DATE_GLOB = "[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]*"
SCOPE_CLAIM = "regulation scope:"  # důkaz působnosti předpisu má claim s touto předponou

PROVENANCE = ("source_id TEXT NOT NULL", "source_url TEXT", "retrieved_at TEXT NOT NULL", "published_at TEXT",
              "valid_from TEXT", "valid_to TEXT", "license_status TEXT", "data_quality REAL",
              "verification_status TEXT", "raw_record_hash TEXT NOT NULL")
PROVENANCE_FIELDS = tuple(c.split()[0] for c in PROVENANCE)

TABLES: dict[str, list[str]] = {
    "entities": ["name TEXT NOT NULL", "region TEXT", "nace TEXT", "role TEXT NOT NULL",
                 "legal_form TEXT", "synthetic INTEGER NOT NULL"],
    "entity_identifiers": ["entity_key TEXT NOT NULL", "id_type TEXT NOT NULL", "id_value TEXT NOT NULL"],
    "entity_locations": ["entity_key TEXT NOT NULL", "region TEXT", "address TEXT"],
    "entity_fundamentals": ["entity_key TEXT NOT NULL", "metric TEXT NOT NULL", "value REAL", "label TEXT NOT NULL",
                            "evidence_key TEXT"],
    "data_sources": ["name TEXT NOT NULL", "kind TEXT NOT NULL"],
    "evidence_records": ["entity_key TEXT", "claim TEXT NOT NULL"],
    "regulations": ["legal_reference TEXT NOT NULL", "title TEXT", "legal_status TEXT NOT NULL",
                    "application_date TEXT"],
    "regulatory_signals": ["regulation_key TEXT NOT NULL", "description TEXT", "label TEXT NOT NULL",
                           "evidence_key TEXT"],
    "legal_obligations": ["entity_key TEXT NOT NULL", "regulation_key TEXT NOT NULL", "label TEXT NOT NULL",
                          "evidence_key TEXT"],
    "entity_regulatory_exposure": ["entity_key TEXT NOT NULL", "regulation_key TEXT NOT NULL", "ris REAL NOT NULL",
                                   "rs_class TEXT NOT NULL", "scope_evidence_key TEXT", "label TEXT NOT NULL"],
    "demand_predictions": ["entity_key TEXT NOT NULL", "demand_category TEXT NOT NULL", "predicted_need TEXT",
                           "prediction_horizon TEXT NOT NULL", "fdi REAL NOT NULL", "probability REAL NOT NULL",
                           "purchase_probability REAL NOT NULL", "estimated_value_min REAL",
                           "estimated_value_max REAL", "confidence_score REAL", "model_version TEXT NOT NULL",
                           "label TEXT NOT NULL", "evidence_key TEXT NOT NULL"],
    "products": ["category_key TEXT NOT NULL", "name TEXT NOT NULL", "verification_status_product TEXT"],
    "product_categories": ["name TEXT NOT NULL"],
    "suppliers": ["entity_key TEXT NOT NULL", "scs REAL NOT NULL"],
    "supplier_capacities": ["supplier_key TEXT NOT NULL", "category_key TEXT NOT NULL", "capacity REAL NOT NULL",
                            "capacity_class TEXT NOT NULL", "confirmed_by_supplier INTEGER NOT NULL"],
    "market_gaps": ["category_key TEXT NOT NULL", "region TEXT NOT NULL", "horizon TEXT NOT NULL",
                    "demand REAL NOT NULL", "verified_supply REAL NOT NULL", "egi REAL NOT NULL",
                    "label TEXT NOT NULL"],
    "opportunities": ["entity_key TEXT NOT NULL", "ops REAL NOT NULL", "gate TEXT NOT NULL", "label TEXT NOT NULL"],
    "entity_relationships": ["source_key TEXT NOT NULL", "target_key TEXT NOT NULL", "relationship_type TEXT NOT NULL",
                             "confidence REAL NOT NULL", "label TEXT NOT NULL", "evidence_key TEXT"],
    "synergy_networks": ["name TEXT NOT NULL", "members TEXT NOT NULL", "sns REAL NOT NULL", "label TEXT NOT NULL"],
    "opportunity_scores": ["opportunity_key TEXT NOT NULL", "component TEXT NOT NULL", "value REAL"],
    "activations": ["opportunity_key TEXT NOT NULL", "stage TEXT NOT NULL", "origin_project_key TEXT",
                    "evidence_key TEXT NOT NULL"],
    "economic_results": ["activation_key TEXT NOT NULL", "value REAL", "evidence_key TEXT NOT NULL"],
    "economic_credits": ["result_key TEXT NOT NULL", "amount REAL NOT NULL",
                         "contributor_key TEXT NOT NULL DEFAULT ''",
                         "contribution_share REAL NOT NULL DEFAULT 0", "approved_by TEXT NOT NULL DEFAULT ''",
                         "approval_reference TEXT NOT NULL DEFAULT ''"],
    "prediction_outcomes": ["prediction_key TEXT NOT NULL", "outcome TEXT NOT NULL", "evidence_key TEXT NOT NULL"],
    "model_versions": ["name TEXT NOT NULL", "params TEXT NOT NULL"],
    "feedback_iterations": ["iteration INTEGER NOT NULL", "summary TEXT NOT NULL"],
}

# Tabulky, kde CONFIRMED/VERIFIED vyžaduje existující důkazní záznam.
EVIDENCE_GATED = ("entity_fundamentals", "regulatory_signals", "legal_obligations", "entity_relationships")
# Důkaz faktu musí patřit stejné firmě (regulatory_signals se netýká jedné firmy, stačí existující důkaz).
SAME_ENTITY = {
    "entity_fundamentals": "e.entity_key = NEW.entity_key",
    "legal_obligations": "e.entity_key = NEW.entity_key",
    "entity_relationships": "e.entity_key IN (NEW.source_key, NEW.target_key)",
}
# Predikční tabulky: nikdy štítek faktu.
PREDICTIVE = ("demand_predictions", "market_gaps", "opportunities", "synergy_networks")


def ddl() -> str:
    labels = ", ".join(f"'{x}'" for x in LABELS)
    out = []
    for name, cols in TABLES.items():
        col_sql = ",\n  ".join([*cols, *PROVENANCE])
        checks = "".join(f",\n  CHECK {_has_value(c)}" for c in ("source_id", "retrieved_at", "raw_record_hash"))
        vs = ", ".join(f"'{v}'" for v in VERIFICATION_STATUSES)
        checks += f",\n  CHECK (verification_status IS NULL OR verification_status IN ({vs}))"
        for col in SCORE_COLUMNS.get(name, ()):
            checks += f",\n  CHECK ({col} >= 0 AND {col} <= 100)"
        if any(c.startswith("label ") for c in cols):
            checks += f",\n  CHECK (label IN ({labels}))"
        if name in PREDICTIVE:
            checks += f",\n  CHECK (label NOT IN {FACT} AND COALESCE(verification_status, '') NOT IN {FACT})"
        if name == "demand_predictions":
            checks += (",\n  CHECK (probability BETWEEN 0 AND 1 AND purchase_probability BETWEEN 0 AND 1"
                       " AND purchase_probability <= probability)")
        if name == "opportunity_scores":
            checks += ",\n  CHECK (value IS NOT NULL)"
        if name == "economic_credits":
            checks += (",\n  CHECK (amount > 0 AND amount < 1.0e308)"
                       ",\n  CHECK (contribution_share > 0 AND contribution_share <= 1)"
                       f",\n  CHECK ({_has_value('contributor_key')} AND {_has_value('approved_by')}"
                       f" AND {_has_value('approval_reference')})")
        if name == "activations":
            stages = ", ".join(f"'{stage}'" for stage in ACTIVATION_STAGES)
            checks += f",\n  CHECK (stage IN ({stages}))"
        if name == "demand_predictions":
            hz = ", ".join(f"'{h}'" for h in HORIZON_VALUES)
            checks += f",\n  CHECK (prediction_horizon IN ({hz}))"
        if name == "market_gaps":
            hz = ", ".join(f"'{h}'" for h in HORIZON_VALUES)
            checks += f",\n  CHECK (horizon IN ({hz}))"
        if name == "entity_fundamentals":  # jen známé metriky; UCI je vždy predikce
            metrics = ", ".join(f"'{m}'" for m in ALL_FEATURES)
            uci = ", ".join(f"'{m}'" for m in SUBFEATURES["UCI"])
            checks += f",\n  CHECK (metric IN ({metrics}))"
            checks += (f",\n  CHECK (metric NOT IN ({uci}) OR (label IN ('PREDICTED', 'UNKNOWN')"
                       f" AND COALESCE(verification_status, '') NOT IN {FACT}))")
        if name == "entity_relationships":
            rt = ", ".join(f"'{t}'" for t in RELATIONSHIP_TYPES)
            checks += f",\n  CHECK (relationship_type IN ({rt}))"
            checks += (f",\n  CHECK ({_has_value('evidence_key')} AND valid_from IS NOT NULL"
                       f" AND valid_from GLOB '{DATE_GLOB}'"
                       " AND verification_status IS NOT NULL)")
        if name == "supplier_capacities":
            checks += ",\n  CHECK (capacity_class IN ('NONE', 'C0', 'C1', 'C2'))"
            checks += ",\n  CHECK (capacity_class <> 'C2' OR confirmed_by_supplier = 1)"
            checks += f",\n  CHECK (capacity_class = 'C2' OR COALESCE(verification_status, '') NOT IN {FACT})"
        if name == "entity_regulatory_exposure":
            checks += ",\n  CHECK (rs_class IN ('RS0', 'RS1', 'RS2', 'RS3', 'RS4', 'RS5'))"
            checks += ",\n  CHECK (rs_class NOT IN ('RS4', 'RS5') OR scope_evidence_key IS NOT NULL)"
            checks += (f",\n  CHECK (rs_class IN ('RS4', 'RS5') OR (label NOT IN {FACT}"
                       f" AND COALESCE(verification_status, '') NOT IN {FACT}))")
        out.append(f"""CREATE TABLE {name} (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT NOT NULL,
  version INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  {col_sql},
  UNIQUE (key, version){checks}
);
CREATE TRIGGER {name}_no_replace BEFORE INSERT ON {name}
WHEN EXISTS (SELECT 1 FROM {name} WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT, 'history: {name} row id already exists'); END;
CREATE TRIGGER {name}_next_version BEFORE INSERT ON {name}
WHEN NEW.version IS NOT (SELECT COALESCE(MAX(version), 0) + 1 FROM {name} WHERE key = NEW.key)
BEGIN SELECT RAISE(ABORT, 'history: {name} accepts only the next version'); END;
CREATE TRIGGER {name}_no_update BEFORE UPDATE ON {name}
BEGIN SELECT RAISE(ABORT, 'history: {name} is append-only'); END;
CREATE TRIGGER {name}_no_delete BEFORE DELETE ON {name}
BEGIN SELECT RAISE(ABORT, 'history: {name} is append-only'); END;""")
    # důkaz se posuzuje jen podle své aktuální (poslední) verze
    out.append("""CREATE VIEW evidence_current AS SELECT e.* FROM evidence_records e
WHERE e.version = (SELECT MAX(version) FROM evidence_records x WHERE x.key = e.key);""")
    out.append("""CREATE TRIGGER entity_relationships_evidence_exists BEFORE INSERT ON entity_relationships
WHEN NOT EXISTS (SELECT 1 FROM evidence_current e WHERE e.key = NEW.evidence_key
                 AND e.entity_key IN (NEW.source_key, NEW.target_key))
BEGIN SELECT RAISE(ABORT, 'evidence: relationship without evidence record of its entities'); END;""")
    out.append("""CREATE TRIGGER demand_predictions_need_evidence BEFORE INSERT ON demand_predictions
WHEN NOT EXISTS (SELECT 1 FROM evidence_current WHERE key = NEW.evidence_key AND entity_key = NEW.entity_key)
BEGIN SELECT RAISE(ABORT, 'evidence: prediction without evidence record of the same entity'); END;""")
    out.append(economic_result_evidence_trigger())
    out.append(prediction_outcome_evidence_trigger())
    out.append(activation_evidence_trigger())
    out.append(economic_credit_trigger())
    out.append(f"""CREATE TRIGGER exposure_scope_evidence_exists BEFORE INSERT ON entity_regulatory_exposure
WHEN NEW.rs_class IN ('RS4', 'RS5')
 AND NOT EXISTS (SELECT 1 FROM evidence_current WHERE key = NEW.scope_evidence_key
                 AND entity_key = NEW.entity_key
                 AND substr(claim, 1, length('{SCOPE_CLAIM} ' || NEW.regulation_key || ' '))
                     = '{SCOPE_CLAIM} ' || NEW.regulation_key || ' ')
BEGIN SELECT RAISE(ABORT, 'evidence: RS4/RS5 without scope evidence record of the same entity'); END;""")
    out.append("""CREATE TRIGGER exposure_regulation_exists BEFORE INSERT ON entity_regulatory_exposure
WHEN NOT EXISTS (SELECT 1 FROM regulations WHERE key = NEW.regulation_key)
BEGIN SELECT RAISE(ABORT, 'regulation: unknown regulation_key'); END;""")
    for name in EVIDENCE_GATED:
        same = f" AND {SAME_ENTITY[name]}" if name in SAME_ENTITY else ""
        out.append(f"""CREATE TRIGGER {name}_fact_needs_evidence BEFORE INSERT ON {name}
WHEN NEW.label IN ('CONFIRMED', 'VERIFIED')
 AND NOT EXISTS (SELECT 1 FROM evidence_current e WHERE e.key = NEW.evidence_key{same})
BEGIN SELECT RAISE(ABORT, 'evidence: fact label without evidence record of the same entity'); END;""")
    return "\n".join(out)


def economic_result_evidence_trigger() -> str:
    return """CREATE TRIGGER IF NOT EXISTS economic_results_need_evidence BEFORE INSERT ON economic_results
WHEN NOT EXISTS (
    SELECT 1 FROM activations a
    JOIN opportunities o ON o.key = a.opportunity_key
      AND o.version = (SELECT MAX(ox.version) FROM opportunities ox WHERE ox.key = o.key)
    JOIN evidence_current e ON e.key = NEW.evidence_key AND e.entity_key = o.entity_key
    WHERE a.key = NEW.activation_key
      AND a.version = (SELECT MAX(ax.version) FROM activations ax WHERE ax.key = a.key)
      AND a.stage = 'VERIFIED' AND a.verification_status = 'VERIFIED'
      AND o.gate <> 'STOP' AND e.verification_status = 'VERIFIED'
)
BEGIN SELECT RAISE(ABORT, 'evidence: result requires verified activation and same-entity evidence'); END;"""


def prediction_outcome_evidence_trigger() -> str:
    return """CREATE TRIGGER IF NOT EXISTS prediction_outcomes_need_evidence BEFORE INSERT ON prediction_outcomes
WHEN NEW.outcome NOT IN ('ACTUALIZED', 'NOT_ACTUALIZED')
 OR COALESCE(NEW.verification_status, '') <> 'VERIFIED'
 OR NOT EXISTS (
    SELECT 1 FROM demand_predictions p
    JOIN evidence_current e ON e.key = NEW.evidence_key AND e.entity_key = p.entity_key
    WHERE p.key = NEW.prediction_key
      AND p.version = (SELECT MAX(px.version) FROM demand_predictions px WHERE px.key = p.key)
      AND e.verification_status = 'VERIFIED'
)
BEGIN SELECT RAISE(ABORT, 'evidence: outcome requires verified same-entity evidence'); END;"""


def activation_evidence_trigger() -> str:
    prior_stage_clauses = []
    for index, stage in enumerate(ACTIVATION_STAGES[1:], start=1):
        prior = ", ".join(f"'{name}'" for name in ACTIVATION_STAGES[:index])
        prior_stage_clauses.append(
            f"(NEW.stage = '{stage}' AND (SELECT COUNT(DISTINCT stage) FROM activations "
            f"WHERE opportunity_key = NEW.opportunity_key AND stage IN ({prior}) "
            f"AND verification_status = 'VERIFIED') <> {index})"
        )
    progression = " OR ".join(prior_stage_clauses)
    stages = ", ".join(f"'{stage}'" for stage in ACTIVATION_STAGES)
    return f"""CREATE TRIGGER IF NOT EXISTS activations_need_verified_evidence BEFORE INSERT ON activations
WHEN NEW.stage NOT IN ({stages})
 OR COALESCE(NEW.verification_status, '') <> 'VERIFIED'
 OR NOT EXISTS (
    SELECT 1 FROM opportunities o
    JOIN evidence_current e ON e.entity_key = o.entity_key AND e.key = NEW.evidence_key
    WHERE o.key = NEW.opportunity_key
      AND o.version = (SELECT MAX(ox.version) FROM opportunities ox WHERE ox.key = o.key)
      AND o.gate <> 'STOP' AND e.verification_status = 'VERIFIED'
)
 OR ({progression})
BEGIN SELECT RAISE(ABORT, 'evidence: activation requires an allowed opportunity, prior stages, and verified evidence'); END;"""


def economic_credit_trigger() -> str:
    """Require a verified activation/result and cap contributor shares."""
    return """CREATE TRIGGER IF NOT EXISTS economic_credits_verified_only BEFORE INSERT ON economic_credits
WHEN COALESCE(NEW.verification_status, '') <> 'VERIFIED'
 OR NEW.amount <= 0 OR NEW.amount >= 1.0e308
 OR NEW.contribution_share <= 0 OR NEW.contribution_share > 1
 OR NOT (
    NEW.contributor_key GLOB '*[0-9A-Za-z]*'
    AND NEW.approved_by GLOB '*[0-9A-Za-z]*'
    AND NEW.approval_reference GLOB '*[0-9A-Za-z]*'
 )
 OR NOT EXISTS (
    SELECT 1 FROM economic_results r
    JOIN activations a ON a.key = r.activation_key
      AND a.version = (SELECT MAX(ax.version) FROM activations ax WHERE ax.key = a.key)
      AND a.stage = 'VERIFIED' AND a.verification_status = 'VERIFIED'
    JOIN opportunities o ON o.key = a.opportunity_key
      AND o.version = (SELECT MAX(ox.version) FROM opportunities ox WHERE ox.key = o.key)
    JOIN evidence_current ea ON ea.key = a.evidence_key
      AND ea.entity_key = o.entity_key AND ea.verification_status = 'VERIFIED'
    JOIN evidence_current er ON er.key = r.evidence_key
      AND er.entity_key = o.entity_key AND er.verification_status = 'VERIFIED'
    WHERE r.key = NEW.result_key
      AND r.version = (SELECT MAX(rx.version) FROM economic_results rx WHERE rx.key = r.key)
      AND r.verification_status = 'VERIFIED'
      AND r.value > 0 AND r.value < 1.0e308 AND o.gate <> 'STOP'
 )
 OR EXISTS (SELECT 1 FROM economic_credits c
            WHERE c.result_key = NEW.result_key AND c.contributor_key = NEW.contributor_key)
 OR COALESCE((SELECT SUM(c.contribution_share) FROM economic_credits c
              WHERE c.result_key = NEW.result_key), 0) + NEW.contribution_share > 1
BEGIN SELECT RAISE(ABORT, 'credits: requires verified result, approval, and non-duplicated contribution'); END;"""
