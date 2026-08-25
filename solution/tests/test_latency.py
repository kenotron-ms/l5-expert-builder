"""AC-13 redirect-latency smoke test on localhost.

Adapted from the latency budget in ``.ai/hard_parts/slot_1/harness.py``: warm
up, then time a burst of redirect requests through the in-process TestClient and
assert the p95/p99 stay within a generous localhost budget. This is a smoke
check (in-process, no network), so the budget is intentionally loose -- its job
is to catch a gross regression, not to certify production SLOs.
"""

from __future__ import annotations

import time

from starlette.testclient import TestClient


def _pct(values: list[float], p: float) -> float:
    """Return the ``p``-th percentile (nearest-rank) of ``values`` in ms."""
    if not values:
        return float("nan")
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, round((p / 100.0) * (len(ordered) - 1))))
    return ordered[k]


def test_redirect_latency_smoke(client: TestClient) -> None:
    """p95 < 50ms and p99 < 150ms for warm in-process redirects (AC-13)."""
    code = client.post(
        "/api/shorten", json={"url": "https://example.com/latency"}
    ).json()["code"]

    # Warm up caches / JIT-y paths before measuring.
    for _ in range(20):
        client.get(f"/{code}", follow_redirects=False)

    latencies: list[float] = []
    for _ in range(200):
        start = time.perf_counter()
        resp = client.get(f"/{code}", follow_redirects=False)
        latencies.append((time.perf_counter() - start) * 1000.0)
        assert resp.status_code == 302

    p95 = _pct(latencies, 95)
    p99 = _pct(latencies, 99)
    assert p95 < 50.0, f"p95={p95:.2f}ms exceeds 50ms budget"
    assert p99 < 150.0, f"p99={p99:.2f}ms exceeds 150ms budget"
