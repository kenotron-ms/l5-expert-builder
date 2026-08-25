"""Short-code generation (codec) implementing the A-2 resolution.

Generates URL-safe, fixed-length base62 short codes. The RNG is seedable (via
``URLSHORT_SEED`` through :class:`~solution.config.Config`) so that generated
sequences are reproducible for tests and the concurrency harness (AC-18, AC-26).

A-2 resolution (pinned values, from AS-3):
- Charset: base62 = ``[0-9A-Za-z]``.
- Length: a FIXED 7 characters (inside the allowed ``[4, 12]`` range, low
  collision probability). The single regex is ``^[0-9A-Za-z]{7}$``.
- A generated code is never a reserved segment and never the empty string
  (AC-11). Reserved segments are the top-level route names that must remain
  routable rather than being shadowed by a short code.

Uniqueness against the datastore is NOT enforced here; the caller (Task 04)
performs collision retry against the DB. This module only guarantees a
well-formed, non-reserved candidate.
"""

from __future__ import annotations

import random
import re

# Reserved top-level segments a generated code must never collide with (AC-11).
RESERVED: frozenset[str] = frozenset(
    {"health", "api", "docs", "redoc", "openapi.json", "favicon.ico", ""}
)

# Fixed code length (pinned inside the allowed [4, 12] range).
CODE_LENGTH: int = 7

# The single canonical short-code regex, exported for OpenAPI/DATA_MODEL reuse.
CODE_REGEX: str = r"^[0-9A-Za-z]{7}$"

# Compiled form of CODE_REGEX for validation.
CODE_PATTERN: re.Pattern[str] = re.compile(CODE_REGEX)

# The base62 alphabet used to build codes.
_ALPHABET: str = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


class Codec:
    """Seedable generator of fixed-length base62 short codes."""

    def __init__(self, seed: int | None = None) -> None:
        """Seed a private RNG.

        With a fixed ``seed`` the sequence of :meth:`generate` outputs is
        reproducible; with ``seed=None`` the RNG uses system entropy.
        """
        self._rng = random.Random(seed)

    def generate(self) -> str:
        """Return one non-reserved base62 code of fixed length.

        Uniqueness versus the datastore is enforced by the caller's collision
        retry (Task 04); this only guarantees a well-formed, non-reserved code.
        """
        while True:
            code = "".join(self._rng.choice(_ALPHABET) for _ in range(CODE_LENGTH))
            if code not in RESERVED:
                return code

    def is_valid(self, code: str) -> bool:
        """Return True iff ``code`` matches ``CODE_PATTERN`` and is not reserved."""
        return code not in RESERVED and CODE_PATTERN.fullmatch(code) is not None
