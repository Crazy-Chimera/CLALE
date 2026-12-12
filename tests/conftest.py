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
