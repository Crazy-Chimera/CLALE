"""Úložiště s historií nad SQLite (jen stdlib)."""
import sqlite3
from datetime import datetime, timezone

from .schema import (
    PROVENANCE_FIELDS, TABLES, activation_evidence_trigger, ddl, economic_credit_trigger,
    economic_result_evidence_trigger, prediction_outcome_evidence_trigger,
)


def now() -> str:
    """Skutečný čas zápisu v UTC. Do radarů se nepromítá, takže výstup zůstává deterministický."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def connect(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA recursive_triggers = ON")  # druhá pojistka: REPLACE pak spustí i DELETE trigger
    exists = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'entities'").fetchone()
    if not exists:
        con.executescript(ddl())
    _upgrade_economic_credits(con)
    return con


def _upgrade_economic_credits(con: sqlite3.Connection) -> None:
    """Upgrade existing SQLite files with CLALE 3.0 additions."""
    entity_columns = {row["name"] for row in con.execute("PRAGMA table_info(entities)")}
    if "legal_form" not in entity_columns:
        con.execute("ALTER TABLE entities ADD COLUMN legal_form TEXT")
    activation_columns = {row["name"] for row in con.execute("PRAGMA table_info(activations)")}
    if "origin_project_key" not in activation_columns:
        con.execute("ALTER TABLE activations ADD COLUMN origin_project_key TEXT")
    if "evidence_key" not in activation_columns:
        con.execute("ALTER TABLE activations ADD COLUMN evidence_key TEXT NOT NULL DEFAULT ''")
    for name in ("economic_results", "prediction_outcomes"):
        columns = {row["name"] for row in con.execute(f"PRAGMA table_info({name})")}
        if "evidence_key" not in columns:
            con.execute(f"ALTER TABLE {name} ADD COLUMN evidence_key TEXT NOT NULL DEFAULT ''")
    columns = {row["name"] for row in con.execute("PRAGMA table_info(economic_credits)")}
    additions = {
        "contributor_key": "TEXT NOT NULL DEFAULT ''",
        "contribution_share": "REAL NOT NULL DEFAULT 0",
        "approved_by": "TEXT NOT NULL DEFAULT ''",
        "approval_reference": "TEXT NOT NULL DEFAULT ''",
    }
    for name, definition in additions.items():
        if name not in columns:
            con.execute(f"ALTER TABLE economic_credits ADD COLUMN {name} {definition}")
    for trigger in (
        "activations_need_verified_evidence",
        "economic_results_need_evidence",
        "prediction_outcomes_need_evidence",
        "economic_credits_disabled",
        "economic_credits_verified_only",
    ):
        con.execute(f"DROP TRIGGER IF EXISTS {trigger}")
    con.executescript("\n".join((
        activation_evidence_trigger(),
        economic_result_evidence_trigger(),
        prediction_outcome_evidence_trigger(),
        economic_credit_trigger(),
    )))


def put(con: sqlite3.Connection, table: str, key: str, prov: dict, **cols) -> int:
    """Zapíše novou verzi záznamu `key` s proveniencí `prov`. Předchozí verze zůstávají beze změny.
    Vrací číslo verze."""
    if table not in TABLES:
        raise KeyError(f"unknown table {table}")
    unknown = set(prov) - set(PROVENANCE_FIELDS)
    if unknown:
        raise KeyError(f"unknown provenance fields {sorted(unknown)}")
    cols = {**cols, **prov}
    row = con.execute(f"SELECT MAX(version) FROM {table} WHERE key = ?", (key,)).fetchone()
    version = (row[0] or 0) + 1
    names = ["key", "version", "created_at", *cols]
    marks = ", ".join("?" for _ in names)
    con.execute(f"INSERT INTO {table} ({', '.join(names)}) VALUES ({marks})",
                (key, version, now(), *cols.values()))
    return version


def current(con: sqlite3.Connection, table: str) -> list[sqlite3.Row]:
    """Poslední verze každého klíče."""
    return con.execute(
        f"SELECT t.* FROM {table} t JOIN (SELECT key, MAX(version) v FROM {table} GROUP BY key) m "
        f"ON t.key = m.key AND t.version = m.v ORDER BY t.key").fetchall()


def history(con: sqlite3.Connection, table: str, key: str) -> list[sqlite3.Row]:
    return con.execute(f"SELECT * FROM {table} WHERE key = ? ORDER BY version", (key,)).fetchall()
