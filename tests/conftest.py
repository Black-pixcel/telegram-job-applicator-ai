import socket
import subprocess

import pytest

from vacancy_pipeline.demo import settings


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("Network and subprocesses are prohibited in this suite")

    # TestClient needs an internal socket pair for its local event loop.
    for method in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, method, deny)
    monkeypatch.setattr(socket, "create_connection", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)
    monkeypatch.setattr(subprocess, "Popen", deny)


@pytest.fixture
def setup(tmp_path):
    return settings(tmp_path)
