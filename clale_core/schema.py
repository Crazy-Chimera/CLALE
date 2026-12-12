"""SQLite schéma CLALE 3.0 (oddíl VIII): 21 tabulek s historií.

Každá tabulka je verzovaná: řádek se nikdy nepřepisuje ani nemaže, změna = nový řádek se stejným
`key` a o jedna vyšší `version` a se skutečným časem zápisu v `created_at`. Triggery zakazují UPDATE
a DELETE a každý INSERT, jehož verze není přesně poslední + 1 nebo jehož id už existuje. Tím padá
INSERT OR REPLACE přes (key, version) i přes id, který by jinak starou verzi tiše smazal (DELETE trigger
se při REPLACE bez recursive_triggers nespustí). db.connect navíc recursive_triggers zapíná.
"""
from .labels import ALL as LABELS

# tabulka -> sloupce (kromě společných id, key, version, created_at)
TABLES: dict[str, list[str]] = {
    "entities": ["name TEXT NOT NULL", "ico TEXT", "nace TEXT", "region TEXT", "synthetic INTEGER NOT NULL",
                 "label TEXT NOT NULL DEFAULT 'UNKNOWN'"],
    "entity_locations": ["entity_key TEXT NOT NULL", "region TEXT", "address TEXT"],
    "entity_fundamentals": ["entity_key TEXT NOT NULL", "metric TEXT NOT NULL", "value REAL",
                            "label TEXT NOT NULL", "evidence_key TEXT"],
    "data_sources": ["name TEXT NOT NULL", "kind TEXT NOT NULL", "synthetic INTEGER NOT NULL"],
    "evidence_records": ["source_key TEXT NOT NULL", "entity_key TEXT", "claim TEXT NOT NULL",
                         "retrieved_at TEXT NOT NULL", "raw_hash TEXT NOT NULL",
                         "label TEXT NOT NULL DEFAULT 'UNKNOWN'"],
    "regulatory_signals": ["regulation TEXT NOT NULL", "description TEXT", "effective_date TEXT",
                           "label TEXT NOT NULL", "evidence_key TEXT"],
    "legal_obligations": ["entity_key TEXT NOT NULL", "regulation TEXT NOT NULL", "label TEXT NOT NULL",
                          "evidence_key TEXT"],
    "demand_predictions": ["entity_key TEXT NOT NULL", "category TEXT NOT NULL", "horizon TEXT NOT NULL",
                           "p_need REAL NOT NULL", "p_not REAL NOT NULL", "volume REAL", "uncertainty REAL",
                           "label TEXT NOT NULL", "evidence_key TEXT NOT NULL"],
    "product_categories": ["name TEXT NOT NULL"],
    "supply_capacities": ["entity_key TEXT NOT NULL", "category TEXT NOT NULL", "capacity REAL",
                          "label TEXT NOT NULL"],
    "market_gaps": ["category TEXT NOT NULL", "region TEXT", "demand REAL", "supply REAL", "label TEXT NOT NULL"],
    "opportunities": ["entity_key TEXT NOT NULL", "ops REAL NOT NULL", "opc REAL NOT NULL", "ap REAL NOT NULL",
                      "label TEXT NOT NULL"],
    "entity_relationships": ["source_key TEXT NOT NULL", "target_key TEXT NOT NULL", "kind TEXT NOT NULL",
                             "label TEXT NOT NULL", "evidence_key TEXT"],
    "synergy_networks": ["name TEXT NOT NULL", "members TEXT NOT NULL", "msi REAL", "label TEXT NOT NULL"],
    "equilibrium_assessments": ["subject_key TEXT NOT NULL", "regulatory_ok INTEGER NOT NULL", "sei REAL"],
    "economic_activations": ["opportunity_key TEXT NOT NULL", "stage TEXT NOT NULL", "evidence_key TEXT"],
    "value_contributions": ["activation_key TEXT NOT NULL", "participant_key TEXT NOT NULL", "amount REAL",
                            "evidence_key TEXT"],
    "economic_credits": ["contribution_key TEXT NOT NULL", "amount REAL NOT NULL"],
    "prediction_outcomes": ["prediction_key TEXT NOT NULL", "outcome TEXT NOT NULL"],
    "model_versions": ["name TEXT NOT NULL", "params TEXT NOT NULL"],
    "feedback_iterations": ["iteration INTEGER NOT NULL", "summary TEXT NOT NULL"],
}

# Odhady modelu: nikdy nesmí nést štítek faktu (invariant 2).
PREDICTION_TABLES = ("demand_predictions", "opportunities", "market_gaps")

# Tabulky, kde CONFIRMED/VERIFIED vyžaduje existující důkazní záznam.
EVIDENCE_GATED = ("entity_fundamentals", "regulatory_signals", "legal_obligations", "entity_relationships")
# Důkaz faktu musí patřit stejné firmě. Regulační signál se netýká jedné firmy, stačí existující důkaz
# (tabulka v SAME_ENTITY chybí, takže se žádná podmínka na firmu nepřidá).
SAME_ENTITY = {
    "entity_fundamentals": "e.entity_key = NEW.entity_key",
    "legal_obligations": "e.entity_key = NEW.entity_key",
    "entity_relationships": "e.entity_key IN (NEW.source_key, NEW.target_key)",
}


def ddl() -> str:
    labels = ", ".join(f"'{x}'" for x in LABELS)
    out = []
    for name, cols in TABLES.items():
        col_sql = ",\n  ".join(cols)
        checks = ""
        if any(c.startswith("label ") for c in cols):
            checks = f",\n  CHECK (label IN ({labels}))"
        if name in PREDICTION_TABLES:
            checks += ",\n  CHECK (label NOT IN ('CONFIRMED', 'VERIFIED'))"
        if name == "demand_predictions":
            checks += ",\n  CHECK (label = 'PREDICTED')"
            checks += ",\n  CHECK (p_need >= 0 AND p_need <= 1 AND abs(p_need + p_not - 1) < 1e-9)"
            checks += ",\n  CHECK (horizon IN ('T0', 'T1', 'T2', 'T3', 'T4', 'BEYOND_T4'))"
            checks += ",\n  CHECK (volume IS NULL OR (volume >= 0 AND volume <= 1.7976931348623157e308))"
            checks += ",\n  CHECK (uncertainty IS NULL OR (uncertainty >= 0 AND uncertainty <= 1))"
        if name == "opportunities":
            checks += (",\n  CHECK (ops >= 0 AND ops <= 100 AND opc >= 0 AND opc <= 100 AND ap >= 0 AND ap <= 100"
                       " AND ap <= ops + 1e-9)")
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
WHEN NOT EXISTS (SELECT 1 FROM evidence_records WHERE key = NEW.evidence_key
                 AND entity_key = NEW.entity_key)
BEGIN SELECT RAISE(ABORT, 'evidence: prediction without evidence record of the same entity'); END;""")
    out.append("""CREATE TRIGGER economic_credits_disabled BEFORE INSERT ON economic_credits
BEGIN SELECT RAISE(ABORT, 'credits: economic credits are not enabled in T-001'); END;""")
    for name in EVIDENCE_GATED:
        same = f" AND {SAME_ENTITY[name]}" if name in SAME_ENTITY else ""
        out.append(f"""CREATE TRIGGER {name}_fact_needs_evidence BEFORE INSERT ON {name}
WHEN NEW.label IN ('CONFIRMED', 'VERIFIED')
 AND NOT EXISTS (SELECT 1 FROM evidence_records e WHERE e.key = NEW.evidence_key{same})
BEGIN SELECT RAISE(ABORT, 'evidence: fact label without evidence record of the same entity'); END;""")
    return "\n".join(out)
