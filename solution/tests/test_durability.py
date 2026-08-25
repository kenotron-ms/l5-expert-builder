"""AC-10/AC-19 durability across a real SIGTERM + restart.

Adapted from ``.ai/hard_parts/slot_1/durability_test.py``: instead of the spike
``Counter`` in a bespoke child, we launch the REAL entrypoint
``python -m solution.main`` as a subprocess bound to a free localhost port,
create a link and rack up clicks over HTTP, send SIGTERM (which must drain the
single writer cleanly), then start a SECOND server against the SAME
``URLSHORT_DB`` and assert the link, its click count, and its ``created_at`` all
survived byte-for-byte.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    """Grab an ephemeral localhost port, then release it for the child to bind."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _spawn_server(db_path: str, port: int) -> subprocess.Popen[bytes]:
    """Start ``python -m solution.main`` bound to 127.0.0.1:port on ``db_path``."""
    env = dict(os.environ)
    env["PORT"] = str(port)
    env["URLSHORT_DB"] = db_path
    env["PYTHONPATH"] = str(_REPO_ROOT)
    env["URLSHORT_SEED"] = "99"
    return subprocess.Popen(
        [sys.executable, "-m", "solution.main"],
        cwd=str(_REPO_ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _wait_healthy(port: int, timeout: float = 10.0) -> None:
    """Poll /health until the server answers 200 or we exceed ``timeout``."""
    deadline = time.time() + timeout
    url = f"http://127.0.0.1:{port}/health"
    while time.time() < deadline:
        try:
            if httpx.get(url, timeout=0.5).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    raise AssertionError("server did not become healthy in time")


def test_sigterm_then_restart_preserves_clicks(tmp_path: Path) -> None:
    """Links + clicks + created_at survive a clean SIGTERM and a restart (AC-10)."""
    db_path = str(tmp_path / "durable.db")
    port = _free_port()
    n_clicks = 25

    # --- Phase 1: run, create, click, verify, then SIGTERM ------------------
    proc = _spawn_server(db_path, port)
    rc: int = 0
    try:
        _wait_healthy(port)
        base = f"http://127.0.0.1:{port}"
        code = httpx.post(
            f"{base}/api/shorten", json={"url": "https://example.com/persist"}
        ).json()["code"]
        for _ in range(n_clicks):
            httpx.get(f"{base}/{code}", follow_redirects=False)
        pre = httpx.get(f"{base}/api/stats/{code}").json()
        assert pre["clicks"] == n_clicks
        created_at = pre["created_at"]
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            rc = proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
            pytest.fail("server did not exit cleanly within 6s of SIGTERM")
    # A clean graceful shutdown returns 0 (or -SIGTERM if it declined to catch).
    assert rc in (0, -signal.SIGTERM), f"unexpected exit code {rc}"

    # --- Phase 2: restart against the SAME db and assert persistence --------
    proc2 = _spawn_server(db_path, port)
    try:
        _wait_healthy(port)
        base = f"http://127.0.0.1:{port}"
        after = httpx.get(f"{base}/api/stats/{code}").json()
        assert after["clicks"] == n_clicks
        assert after["created_at"] == created_at  # verbatim
        assert after["url"] == "https://example.com/persist"
        # The redirect still resolves to the stored URL byte-for-byte.
        redirect = httpx.get(f"{base}/{code}", follow_redirects=False)
        assert redirect.status_code == 302
        assert redirect.headers["location"] == "https://example.com/persist"
    finally:
        proc2.send_signal(signal.SIGTERM)
        try:
            proc2.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc2.kill()
            proc2.wait(timeout=5)
