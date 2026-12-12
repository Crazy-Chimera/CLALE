"""SQLite schéma RHE 1.0 (oddíl XV): 26 tabulek s historií a proveniencí.

Každá tabulka je verzovaná: řádek se nikdy nepřepisuje ani nemaže, změna = nový řádek se stejným
`key` a o jedna vyšší `version` a se skutečným časem zápisu. Triggery odmítnou UPDATE, DELETE a každý
INSERT, jehož verze není poslední + 1 nebo jehož id už existuje, takže historii nepřepíše ani
INSERT OR REPLACE (poučení z T-001 v1, Kontrolor kola 1 a 2). Každý řádek nese proveniencí z oddílu III; source_id, retrieved_at
a raw_record_hash jsou povinné, bez nich databáze záznam odmítne.
"""
from .labels import ALL as LABELS

PROVENANCE = ("source_id TEXT NOT NULL", "source_url TEXT", "retrieved_at TEXT NOT NULL", "published_at TEXT",
              "valid_from TEXT", "valid_to TEXT", "license_status TEXT", "data_quality REAL",
              "verification_status TEXT", "raw_record_hash TEXT NOT NULL")
PROVENANCE_FIELDS = tuple(c.split()[0] for c in PROVENANCE)

TABLES: dict[str, list[str]] = {
    "entities": ["name TEXT NOT NULL", "region TEXT", "nace TEXT", "role TEXT NOT NULL", "synthetic INTEGER NOT NULL"],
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
    "activations": ["opportunity_key TEXT NOT NULL", "stage TEXT NOT NULL"],
    "economic_results": ["activation_key TEXT NOT NULL", "value REAL"],
    "economic_credits": ["result_key TEXT NOT NULL", "amount REAL NOT NULL"],
    "prediction_outcomes": ["prediction_key TEXT NOT NULL", "outcome TEXT NOT NULL"],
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
        checks = ""
        if any(c.startswith("label ") for c in cols):
            checks = f",\n  CHECK (label IN ({labels}))"
        if name in PREDICTIVE:
            checks += ",\n  CHECK (label NOT IN ('CONFIRMED', 'VERIFIED'))"
        if name == "demand_predictions":
            checks += (",\n  CHECK (probability BETWEEN 0 AND 1 AND purchase_probability BETWEEN 0 AND 1"
                       " AND purchase_probability <= probability)")
        if name == "opportunities":
            checks += ",\n  CHECK (ops >= 0 AND ops <= 100)"
        if name == "supplier_capacities":
            checks += ",\n  CHECK (capacity_class <> 'C2' OR confirmed_by_supplier = 1)"
        if name == "entity_regulatory_exposure":
            checks += ",\n  CHECK (rs_class NOT IN ('RS4', 'RS5') OR scope_evidence_key IS NOT NULL)"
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
    out.append("""CREATE TRIGGER demand_predictions_need_evidence BEFORE INSERT ON demand_predictions
WHEN NOT EXISTS (SELECT 1 FROM evidence_records WHERE key = NEW.evidence_key AND entity_key = NEW.entity_key)
BEGIN SELECT RAISE(ABORT, 'evidence: prediction without evidence record of the same entity'); END;""")
    out.append("""CREATE TRIGGER economic_credits_disabled BEFORE INSERT ON economic_credits
BEGIN SELECT RAISE(ABORT, 'credits: economic credits are not enabled in T-001'); END;""")
    out.append("""CREATE TRIGGER exposure_scope_evidence_exists BEFORE INSERT ON entity_regulatory_exposure
WHEN NEW.rs_class IN ('RS4', 'RS5')
 AND NOT EXISTS (SELECT 1 FROM evidence_records WHERE key = NEW.scope_evidence_key)
BEGIN SELECT RAISE(ABORT, 'evidence: RS4/RS5 without scope evidence record'); END;""")
    for name in EVIDENCE_GATED:
        same = f" AND {SAME_ENTITY[name]}" if name in SAME_ENTITY else ""
        out.append(f"""CREATE TRIGGER {name}_fact_needs_evidence BEFORE INSERT ON {name}
WHEN NEW.label IN ('CONFIRMED', 'VERIFIED')
 AND NOT EXISTS (SELECT 1 FROM evidence_records e WHERE e.key = NEW.evidence_key{same})
BEGIN SELECT RAISE(ABORT, 'evidence: fact label without evidence record of the same entity'); END;""")
    return "\n".join(out)
