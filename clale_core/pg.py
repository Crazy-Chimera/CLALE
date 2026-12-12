"""Připojení k PostgreSQL a migrace (RHE 1.1).

DSN se bere z argumentu, z proměnné CLALE_DSN, jinak lokální server přes unixový socket (bez sítě).
"""
import os
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

DEFAULT_DSN = "host=/tmp/pg port=5433 user=postgres dbname=clale"
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


def dsn() -> str:
    return os.environ.get("CLALE_DSN", DEFAULT_DSN)


def connect(conninfo: str | None = None) -> psycopg.Connection:
    return psycopg.connect(conninfo or dsn(), row_factory=dict_row)


def migrate(con: psycopg.Connection) -> list[str]:
    """Použije migrace z migrations/ v pořadí názvů, každou jen jednou. Vrací názvy použitých migrací."""
    con.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, "
                "applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW())")
    done = {r["name"] for r in con.execute("SELECT name FROM schema_migrations").fetchall()}
    applied = []
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name in done:
            continue
        con.execute(path.read_text(encoding="utf-8"))
        con.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
        applied.append(path.name)
    con.commit()
    return applied
