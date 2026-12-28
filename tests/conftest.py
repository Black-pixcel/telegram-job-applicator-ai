import socket
import subprocess

import pytest

from vacancy_pipeline.demo import settings


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("Network and subprocesses are prohibited in this suite")

    monkeypatch.setattr(socket, "socket", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)
    monkeypatch.setattr(subprocess, "Popen", deny)


@pytest.fixture
def setup(tmp_path):
    return settings(tmp_path)
