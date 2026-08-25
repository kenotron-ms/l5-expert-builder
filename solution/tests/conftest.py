"""Shared pytest fixtures for the URL-shortener test suite.

Provides an in-process Starlette ``TestClient`` bound to a fresh temporary
SQLite database per test (so tests never share state) plus a couple of small
helpers. The access-log logger is quieted so the pytest output stays readable.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from solution.app import create_app
from solution.config import Config

# Quiet the per-request JSON access log during tests (it prints to stdout).
logging.getLogger("urlshort.access").disabled = True


def make_config(
    db_path: str, *, seed: int | None = 1234, base_url: str | None = None
) -> Config:
    """Build a Config pointing at ``db_path`` with a deterministic seed."""
    return Config(
        host="127.0.0.1",
        port=8000,
        db_path=db_path,
        seed=seed,
        base_url=base_url,
    )


@pytest.fixture
def db_path(tmp_path: Path) -> str:
    """Return a fresh, unique SQLite path inside pytest's tmp dir."""
    return str(tmp_path / "urlshort.db")


@pytest.fixture
def client(db_path: str) -> Iterator[TestClient]:
    """Yield a TestClient over a freshly built app on a private DB.

    Using the client as a context manager drives the ASGI lifespan so the
    storage writer thread is drained on teardown.
    """
    app = create_app(make_config(db_path))
    with TestClient(app) as test_client:
        yield test_client
