import socket

import pytest


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Invariant: jádro nepoužívá síť. Každé spojení mimo unixový socket selže."""
    real_connect = socket.socket.connect

    def guarded(self, address):
        if self.family == socket.AF_UNIX:
            return real_connect(self, address)
        raise RuntimeError(f"network access blocked in tests: {address!r}")

    def refuse(*a, **k):
        raise RuntimeError("network access blocked in tests")

    def guarded_ex(self, address):
        if self.family == socket.AF_UNIX:
            return real_connect_ex(self, address)
        raise RuntimeError(f"network access blocked in tests: {address!r}")

    real_connect_ex = socket.socket.connect_ex
    monkeypatch.setattr(socket.socket, "connect", guarded)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_ex)
    monkeypatch.setattr(socket.socket, "sendto", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "gethostbyname", refuse)
    monkeypatch.setattr(socket, "gethostbyname_ex", refuse)
    monkeypatch.setattr(socket, "create_connection",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("network access blocked in tests")))


PG_ADMIN = "host=/tmp/pg port=5433 user=postgres dbname=postgres"


def _fresh_pg():
    """Čerstvá databáze PostgreSQL s migracemi pro jeden test; po testu se smaže."""
    import uuid

    import psycopg

    from clale_core import pg

    name = "clale_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(PG_ADMIN, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    con = pg.connect(f"host=/tmp/pg port=5433 user=postgres dbname={name}")
    pg.migrate(con)
    try:
        yield con
    finally:
        con.close()
        with psycopg.connect(PG_ADMIN, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def pg_db():
    yield from _fresh_pg()


@pytest.fixture
def pg_db2():
    yield from _fresh_pg()
