"""AC-12 click-count exactness under concurrency.

Adapted from ``.ai/hard_parts/slot_1/harness.py`` + ``stress.py``: instead of
driving the spike ``Counter`` object directly, we hammer the REAL service's
``GET /{code}`` redirect endpoint (which performs the atomic increment) from
many threads. The single-writer storage discipline must yield EXACTLY N clicks
with zero 5xx and no leaked "database is locked" error across repeated trials.
"""

from __future__ import annotations

import threading

from starlette.testclient import TestClient

N_REQUESTS = 200
N_WORKERS = 16
N_TRIALS = 3


def _hammer_redirects(
    client: TestClient, code: str, n: int, workers: int
) -> tuple[int, list[str]]:
    """Fire ``n`` GET /{code} calls across ``workers`` threads.

    Returns ``(count_of_302, error_messages)``. Any non-2xx/3xx status that is a
    5xx, or any raised exception, is recorded as an error (leakage we must not
    see under the single-writer discipline).
    """
    errors: list[str] = []
    hits = 0
    lock = threading.Lock()
    per = [n // workers] * workers
    for i in range(n - sum(per)):
        per[i] += 1

    def run(count: int) -> None:
        nonlocal hits
        local_hits = 0
        local_err: list[str] = []
        for _ in range(count):
            try:
                resp = client.get(f"/{code}", follow_redirects=False)
                if resp.status_code == 302:
                    local_hits += 1
                elif resp.status_code >= 500:
                    local_err.append(f"HTTP {resp.status_code}: {resp.text}")
            except Exception as exc:  # noqa: BLE001 - we WANT to catch leakage
                local_err.append(f"{type(exc).__name__}: {exc}")
        with lock:
            hits += local_hits
            errors.extend(local_err)

    threads = [threading.Thread(target=run, args=(c,)) for c in per]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return hits, errors


def test_click_count_is_exact_under_load(client: TestClient) -> None:
    """N=200 redirects from 16 workers, 3 trials, must count EXACTLY 200 each."""
    for trial in range(N_TRIALS):
        code = client.post(
            "/api/shorten", json={"url": f"https://example.com/trial{trial}"}
        ).json()["code"]

        hits, errors = _hammer_redirects(client, code, N_REQUESTS, N_WORKERS)

        # No error may leak (no 5xx, no "database is locked") -- AC-12.
        assert not errors, f"trial {trial}: leaked errors: {errors[:3]}"
        assert not any("locked" in e.lower() for e in errors)
        # Every request that hit the row returned a 302.
        assert hits == N_REQUESTS, f"trial {trial}: 302 count {hits} != {N_REQUESTS}"

        # The persisted click count is EXACTLY N (the whole point of AC-12).
        clicks = client.get(f"/api/stats/{code}").json()["clicks"]
        assert clicks == N_REQUESTS, f"trial {trial}: clicks {clicks} != {N_REQUESTS}"


def test_unknown_code_under_load_never_increments(client: TestClient) -> None:
    """Concurrent hits on a nonexistent code are all 404s, zero increments."""
    hits, errors = _hammer_redirects(client, "gh0stCd", 100, N_WORKERS)
    assert not errors
    assert hits == 0
    assert client.get("/api/stats/gh0stCd").status_code == 404


def test_parallel_distinct_codes_are_independent(client: TestClient) -> None:
    """Hammering several distinct codes in parallel keeps each count exact."""
    codes = []
    for i in range(6):
        code = client.post(
            "/api/shorten", json={"url": f"https://example.com/multi{i}"}
        ).json()["code"]
        codes.append(code)

    all_errors: list[str] = []
    lock = threading.Lock()

    def hammer_one(code: str) -> None:
        _, errs = _hammer_redirects(client, code, 100, 8)
        with lock:
            all_errors.extend(errs)

    threads = [threading.Thread(target=hammer_one, args=(c,)) for c in codes]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not all_errors, all_errors[:3]
    for code in codes:
        assert client.get(f"/api/stats/{code}").json()["clicks"] == 100
