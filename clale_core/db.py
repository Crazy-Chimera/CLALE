"""Úložiště s historií nad SQLite (jen stdlib)."""
import sqlite3
from datetime import datetime, timezone

from .schema import PROVENANCE_FIELDS, TABLES, ddl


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
    return con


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
