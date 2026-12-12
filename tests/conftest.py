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

    monkeypatch.setattr(socket.socket, "connect", guarded)
    monkeypatch.setattr(socket, "create_connection",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("network access blocked in tests")))
