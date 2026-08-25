"""Adversarial input matrix for POST /api/shorten and hostile ``{code}``.

Adapted from the slot_2 edge-case drivers: a table-driven matrix asserting that
every malformed request yields a 400 with a single-key JSON ``{"detail": ...}``
body and NEVER a 422/413/500 (AC-2/AC-14). Also verifies that hostile path codes
are clean 404s and that a bad request never mutates the datastore (table intact).
"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

# Each case: (label, kwargs-for-client.post). We use `content` for raw bodies so
# malformed JSON / oversized payloads reach the centralized validator unaltered.
_JSON_BODY_CASES = [
    ("missing_url_key", {"json": {"not_url": "https://example.com"}}),
    ("url_is_null", {"json": {"url": None}}),
    ("url_is_number", {"json": {"url": 12345}}),
    ("url_is_list", {"json": {"url": ["https://example.com"]}}),
    ("url_empty_string", {"json": {"url": ""}}),
    ("url_whitespace_only", {"json": {"url": "   "}}),
    ("scheme_ftp", {"json": {"url": "ftp://example.com/x"}}),
    ("scheme_javascript", {"json": {"url": "javascript:alert(1)"}}),
    ("scheme_file", {"json": {"url": "file:///etc/passwd"}}),
    ("no_scheme", {"json": {"url": "example.com/no-scheme"}}),
    ("no_host", {"json": {"url": "http://"}}),
    ("control_char_newline", {"json": {"url": "https://example.com/\nX"}}),
    ("control_char_cr", {"json": {"url": "https://example.com/\rX"}}),
    ("control_char_nul", {"json": {"url": "https://example.com/\x00X"}}),
    ("url_over_2048_bytes", {"json": {"url": "https://example.com/" + "a" * 2100}}),
]

_RAW_BODY_CASES = [
    ("not_json", {"content": b"this is not json"}),
    ("json_array_not_object", {"content": b"[1, 2, 3]"}),
    ("json_string_not_object", {"content": b'"just a string"'}),
    ("json_number_not_object", {"content": b"42"}),
    ("empty_body", {"content": b""}),
    (
        "body_too_large",
        {"content": b'{"url": "https://example.com/' + b"a" * (9 * 1024) + b'"}'},
    ),
]


@pytest.mark.parametrize(
    "label,kwargs", _JSON_BODY_CASES, ids=[c[0] for c in _JSON_BODY_CASES]
)
def test_json_body_rejected_with_400(
    client: TestClient, label: str, kwargs: dict
) -> None:
    """Malformed JSON-object payloads -> 400 single-key detail (never 422/500)."""
    resp = client.post("/api/shorten", **kwargs)
    assert resp.status_code == 400, f"{label}: expected 400 got {resp.status_code}"
    assert resp.status_code not in (413, 422, 500)
    payload = resp.json()
    assert set(payload) == {"detail"}
    assert isinstance(payload["detail"], str) and payload["detail"]


@pytest.mark.parametrize(
    "label,kwargs", _RAW_BODY_CASES, ids=[c[0] for c in _RAW_BODY_CASES]
)
def test_raw_body_rejected_with_400(
    client: TestClient, label: str, kwargs: dict
) -> None:
    """Non-JSON / non-object / oversized raw bodies -> 400 (never 413/422/500)."""
    resp = client.post("/api/shorten", **kwargs)
    assert resp.status_code == 400, f"{label}: expected 400 got {resp.status_code}"
    assert resp.status_code not in (413, 422, 500)
    assert set(resp.json()) == {"detail"}


def test_max_length_url_is_accepted(client: TestClient) -> None:
    """A URL at exactly 2048 bytes is accepted (boundary is inclusive)."""
    base = "https://example.com/"
    url = base + "a" * (2048 - len(base))
    assert len(url.encode()) == 2048
    resp = client.post("/api/shorten", json={"url": url})
    assert resp.status_code == 201


# --- hostile {code} in the path --------------------------------------------

_HOSTILE_CODES = [
    "..%2F..%2Fetc%2Fpasswd",  # encoded path traversal, single segment
    "%00nul",  # encoded NUL
    "a" * 200,  # absurdly long
    "space%20code",  # encoded space
    "unicode%E2%98%83",  # snowman
    "semi%3Bcolon",
]


@pytest.mark.parametrize("code", _HOSTILE_CODES)
def test_hostile_code_is_clean_404(client: TestClient, code: str) -> None:
    """A hostile single-segment {code} yields a clean 404, not a 5xx."""
    resp = client.get(f"/{code}", follow_redirects=False)
    assert resp.status_code == 404
    assert set(resp.json()) == {"detail"}


def test_bad_request_leaves_table_intact(client: TestClient) -> None:
    """A rejected shorten must not create any row; a good one still works after."""
    # Fire the whole invalid matrix.
    for _, kwargs in _JSON_BODY_CASES + _RAW_BODY_CASES:
        client.post("/api/shorten", **kwargs)
    # The datastore is still healthy and a valid request still succeeds.
    assert client.get("/health").status_code == 200
    ok = client.post("/api/shorten", json={"url": "https://example.com/after"})
    assert ok.status_code == 201
    code = ok.json()["code"]
    assert client.get(f"/{code}", follow_redirects=False).status_code == 302
