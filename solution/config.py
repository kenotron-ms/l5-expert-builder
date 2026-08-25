"""Environment-variable configuration seam for the URL shortener.

Reads the harness environment once and returns an immutable :class:`Config`.
This module has no business logic; every later task depends on this seam.

Rules honored here (AC-18, AC-32):
- Bind host is ALWAYS ``127.0.0.1`` (never ``0.0.0.0``).
- ``base_url``, when set, is used verbatim as the short_url prefix; the final
  short_url path is always ``/{code}`` (prefix + code joined with exactly one
  slash). The join itself is performed by the app layer (Task 04); this module
  only carries the verbatim prefix.
- ``seed`` is passed to the codec RNG (Task 03); if ``None``, the codec uses
  system entropy.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_PORT = 8000
_DEFAULT_DB_PATH = "urlshort.db"


@dataclass(frozen=True)
class Config:
    """Immutable runtime configuration resolved from the environment."""

    host: str  # always "127.0.0.1"
    port: int  # from PORT env (int), default 8000
    db_path: str  # from URLSHORT_DB, default "urlshort.db"
    seed: int | None  # from URLSHORT_SEED (int) if set, else None
    base_url: str | None  # from URLSHORT_BASE_URL verbatim if set, else None


def _parse_int(value: str | None, default: int | None) -> int | None:
    """Parse ``value`` as an int, falling back to ``default`` on missing/invalid."""
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def load_config() -> Config:
    """Read env vars once and return an immutable :class:`Config`.

    Never raises on missing optional vars. ``PORT`` and ``URLSHORT_SEED`` are
    parsed as ints; an invalid ``PORT`` falls back to the documented default
    (8000) and an invalid/missing ``URLSHORT_SEED`` resolves to ``None``.
    """
    port = _parse_int(os.environ.get("PORT"), _DEFAULT_PORT)
    # port default is a concrete int, so this is never None; guard for the type
    # checker and to keep the contract explicit.
    if port is None:
        port = _DEFAULT_PORT

    db_path = os.environ.get("URLSHORT_DB") or _DEFAULT_DB_PATH

    seed = _parse_int(os.environ.get("URLSHORT_SEED"), None)

    base_url_raw = os.environ.get("URLSHORT_BASE_URL")
    base_url = base_url_raw if base_url_raw else None

    return Config(
        host=_DEFAULT_HOST,
        port=port,
        db_path=db_path,
        seed=seed,
        base_url=base_url,
    )
