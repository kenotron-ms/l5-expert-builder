"""Functional lifecycle + CRUD + status-code tests.

Covers the happy-path contract: health on an empty DB (AC-7), shorten->201,
redirect->302 with an exact ``Location`` (AC-3), stats->200 with clicks==1
(AC-4/AC-5), delete->204 then subsequent 404s and a safe second delete
(AC-6/AC-31), 405 on the wrong method for a known path (AC-9), plus the
A-1/A-2/A-3 behaviors (dedupe, minted-code shape, verbatim redirect).
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from starlette.testclient import TestClient

from solution.codec import CODE_PATTERN, RESERVED
from solution.config import Config
from solution.tests.conftest import make_config


def test_health_ok_on_empty_db(client: TestClient) -> None:
    """/health returns 200 {"status":"ok"} against a fresh, empty DB (AC-7)."""
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_full_lifecycle(client: TestClient) -> None:
    """shorten -> redirect -> stats -> delete -> 404s, with exact statuses."""
    target = "https://example.com/landing?a=1&b=2"

    created = client.post("/api/shorten", json={"url": target})
    assert created.status_code == 201
    body = created.json()
    code = body["code"]
    assert set(body) == {"code", "short_url"}
    assert CODE_PATTERN.fullmatch(code) is not None
    # short_url is an absolute http(s) URL whose path is exactly /{code} (AC-1).
    short_url = body["short_url"]
    assert short_url.startswith(("http://", "https://"))
    assert urlsplit(short_url).path == f"/{code}"

    # Redirect is a real 302 whose Location is the stored URL byte-for-byte (A-3).
    redirect = client.get(f"/{code}", follow_redirects=False)
    assert redirect.status_code == 302
    assert redirect.headers["location"] == target

    # The redirect incremented the click counter exactly once (AC-4).
    stats = client.get(f"/api/stats/{code}")
    assert stats.status_code == 200
    stats_body = stats.json()
    assert stats_body == {
        "url": target,
        "code": code,
        "clicks": 1,
        "created_at": stats_body["created_at"],
    }

    # Delete returns 204 with an empty body (AC-6).
    deleted = client.delete(f"/api/{code}")
    assert deleted.status_code == 204
    assert deleted.content == b""

    # Everything about the code is now gone -> 404s (AC-31).
    assert client.get(f"/{code}", follow_redirects=False).status_code == 404
    assert client.get(f"/api/stats/{code}").status_code == 404
    # Second delete is safe and idempotent -> 404, not a crash (AC-31).
    assert client.delete(f"/api/{code}").status_code == 404


def test_created_at_is_iso_parseable(client: TestClient) -> None:
    """stats.created_at round-trips through datetime.fromisoformat (AC-5)."""
    from datetime import datetime

    code = client.post("/api/shorten", json={"url": "https://example.org/x"}).json()[
        "code"
    ]
    created_at = client.get(f"/api/stats/{code}").json()["created_at"]
    # Must not raise; the app mints UTC ISO-8601 at insert time.
    parsed = datetime.fromisoformat(created_at)
    assert parsed.tzinfo is not None


def test_redirect_unknown_code_404(client: TestClient) -> None:
    """An unknown code never redirects and never increments (404)."""
    resp = client.get("/doesNOTx", follow_redirects=False)
    assert resp.status_code == 404
    assert set(resp.json()) == {"detail"}


def test_stats_and_delete_unknown_404(client: TestClient) -> None:
    """stats/delete for an unknown code are clean 404s."""
    assert client.get("/api/stats/n0tThere").status_code == 404
    assert client.delete("/api/n0tThere").status_code == 404


def test_wrong_method_405(client: TestClient) -> None:
    """A wrong method on a known path returns 405, not 404/500 (AC-9)."""
    # /api/shorten only accepts POST.
    assert client.get("/api/shorten").status_code == 405
    # /health only accepts GET.
    assert client.post("/health").status_code == 405


def test_error_body_is_single_detail_key(client: TestClient) -> None:
    """Every error response is JSON with the single key ``detail`` (AC-21)."""
    resp = client.get("/api/stats/nothere")
    assert resp.status_code == 404
    payload = resp.json()
    assert set(payload) == {"detail"}
    assert isinstance(payload["detail"], str) and payload["detail"]


# --- A-1: idempotent dedupe -------------------------------------------------


def test_dedupe_returns_existing_code_without_resetting_clicks(
    client: TestClient,
) -> None:
    """Re-shortening the same URL returns the SAME code; clicks are preserved (A-1/AC-25)."""
    url = "https://dedupe.example.com/same"
    first = client.post("/api/shorten", json={"url": url})
    assert first.status_code == 201
    code = first.json()["code"]

    # Rack up some clicks.
    for _ in range(3):
        client.get(f"/{code}", follow_redirects=False)
    assert client.get(f"/api/stats/{code}").json()["clicks"] == 3

    # Re-shorten: same code, still 201, and clicks are NOT reset.
    second = client.post("/api/shorten", json={"url": url})
    assert second.status_code == 201
    assert second.json()["code"] == code
    assert client.get(f"/api/stats/{code}").json()["clicks"] == 3


# --- A-2: minted-code shape -------------------------------------------------


def test_minted_codes_are_wellformed_unique_nonreserved(db_path: str) -> None:
    """>=50 minted codes match ^[0-9A-Za-z]{7}$, are unique, non-reserved (AC-26)."""
    # Fresh app with NO seed so we exercise real system-entropy minting.
    from solution.app import create_app

    app = create_app(make_config(db_path, seed=None))
    codes: set[str] = set()
    pattern = re.compile(r"^[0-9A-Za-z]{7}$")
    with TestClient(app) as client:
        for i in range(60):
            code = client.post(
                "/api/shorten", json={"url": f"https://uniq.example/{i}"}
            ).json()["code"]
            assert pattern.fullmatch(code) is not None
            assert code not in RESERVED
            codes.add(code)
    assert len(codes) == 60  # all unique


# --- A-3: verbatim redirect + base_url short_url ----------------------------


def test_location_is_byte_identical(client: TestClient) -> None:
    """The 302 Location is byte-identical to the submitted URL (A-3/AC-27)."""
    tricky = "https://example.com/p?q=a%20b&x=1#frag"
    code = client.post("/api/shorten", json={"url": tricky}).json()["code"]
    resp = client.get(f"/{code}", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == tricky


def test_base_url_prefix_one_slash(db_path: str) -> None:
    """short_url joins a configured base_url + code with exactly one slash."""
    from solution.app import create_app

    cfg = Config(
        host="127.0.0.1",
        port=8000,
        db_path=db_path,
        seed=7,
        base_url="https://sho.rt/",  # trailing slash must be normalized
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        body = client.post("/api/shorten", json={"url": "https://example.com/z"}).json()
        code = body["code"]
        assert body["short_url"] == f"https://sho.rt/{code}"
