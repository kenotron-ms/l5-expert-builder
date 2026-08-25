"""FastAPI transport layer for the URL shortener.

This is the HTTP seam that wires :class:`~solution.storage.Storage` (Task 02) and
:class:`~solution.codec.Codec` (Task 03) behind the five endpoints. It contains NO
SQL string literals (AC-15): every persistence operation goes through the Storage
seam. All adversarial-input validation lives in one centralized function so the
framework never emits a 422/413 for ``/api/shorten`` (AC-2, AC-14).

Adapted from ``.ai/hard_parts/slot_2/approach_2/app.py`` (the RECOMMENDED raw-body
centralized-validator approach). Reused verbatim: ``_read_body_capped`` (early
streaming 8 KiB cap with a Content-Length fast-path), ``_validate_url`` (ordered
url policy checks), and the global JSON error handlers (AC-21, AC-22). Adapted: the
toy in-memory datastore is replaced with the Storage/Codec seams; the redirect is a
real 302 with a ``Location`` header (AC-3); redirect increments the click counter
(AC-4); ``/api/shorten`` applies A-1 dedupe + A-2 minting with bounded collision
retry (AC-11, AC-25); reserved routes are registered before the broad catch-all so
they are never swallowed (AC-11); and one JSON log line is emitted per request
(AC-23).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import sys
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from solution.codec import Codec
from solution.config import Config
from solution.storage import Storage

# --- validation constants (REUSED from slot_2/approach_2) --------------------
MAX_URL_BYTES = 2048
MAX_BODY_BYTES = 8 * 1024
ALLOWED_SCHEMES = {"http", "https"}
CONTROL_CHARS = ("\r", "\n", "\x00")

# Bounded number of mint attempts before giving up (collision retry, AC-11).
_MINT_ATTEMPTS = 8


def _err(status: int, msg: str) -> JSONResponse:
    """Build the single-key JSON error envelope ``{"detail": ...}`` (AC-21)."""
    return JSONResponse(status_code=status, content={"detail": msg})


async def _read_body_capped(request: Request) -> bytes | None:
    """Read the body but stop early if it exceeds MAX_BODY_BYTES.

    Returns None if over the cap (caller -> 400). Uses the streaming interface
    so we never buffer an unbounded payload into memory. REUSED verbatim from
    the recommended spike.
    """
    # Fast reject via declared Content-Length when present.
    cl = request.headers.get("content-length")
    if cl is not None:
        try:
            if int(cl) > MAX_BODY_BYTES:
                return None
        except ValueError:
            return None
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_BODY_BYTES:
            return None  # bail out early, do not keep buffering
        chunks.append(chunk)
    return b"".join(chunks)


def _validate_url(url: object) -> str | JSONResponse:
    """Central URL policy. Returns the url on success or a 400 JSONResponse.

    REUSED verbatim from the recommended spike: ordered checks (str type,
    <=2048 encoded bytes, empty/whitespace, control chars, scheme allowlist,
    real host).
    """
    if not isinstance(url, str):
        return _err(400, "url must be a string")
    raw = url.encode("utf-8")
    if len(raw) > MAX_URL_BYTES:
        return _err(400, "url exceeds 2048 bytes")
    if url.strip() == "":
        return _err(400, "url must not be empty")
    for ch in CONTROL_CHARS:
        if ch in url:
            return _err(400, "url must not contain control characters")
    parts = urlsplit(url)
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        return _err(400, "url scheme must be http or https")
    if not parts.hostname:
        return _err(400, "url must have a host")
    return url


def _redact_userinfo(url: str) -> str:
    """Strip any ``user:pass@`` credentials from a URL for logging (AC-23)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if "@" not in parts.netloc:
        return url
    host = parts.hostname or ""
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment))


def _make_logger() -> logging.Logger:
    """Return a stdout logger that emits raw pre-formatted JSON lines."""
    logger = logging.getLogger("urlshort.access")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    return logger


def _request_base(request: Request) -> str:
    """Derive an absolute ``scheme://host[:port]`` origin from the request.

    Prefers the ASGI-parsed ``request.url`` (which already honors the ``Host``
    header) and strips any path/query so only the origin remains. Falls back to
    the raw ``Host`` header with an assumed ``http`` scheme if needed.
    """
    scheme = request.url.scheme or "http"
    netloc = request.url.netloc
    if not netloc:
        netloc = request.headers.get("host", "127.0.0.1")
    return f"{scheme}://{netloc}"


def _short_url(config: Config, request: Request, code: str) -> str:
    """Build the absolute short URL whose path is exactly ``/{code}`` (AC-1).

    When ``URLSHORT_BASE_URL`` is set it is used verbatim as the prefix, joined
    to the code with exactly one slash (AC-18). ``base_url`` is carried verbatim
    by Config, so it may or may not have a trailing slash. When ``base_url`` is
    unset the origin is derived from the incoming request (scheme + host) so the
    returned URL is always absolute, never root-relative.
    """
    if config.base_url:
        return f"{config.base_url.rstrip('/')}/{code}"
    return f"{_request_base(request)}/{code}"


def create_app(config: Config) -> FastAPI:
    """Build the FastAPI app wiring Storage + Codec behind the five routes.

    Constructs one :class:`Storage` and one :class:`Codec` for the app lifetime,
    registers reserved routes before the broad ``GET /{code}`` catch-all, wires
    the global JSON error handlers, per-request logging, and a shutdown hook that
    drains the writer thread.
    """
    storage = Storage(config.db_path)
    codec = Codec(config.seed)
    access_log = _make_logger()

    app = FastAPI()

    # --- global error handlers (REUSED: JSON envelope, no stack trace) --------
    @app.exception_handler(StarletteHTTPException)
    async def _http_exc(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail if isinstance(exc.detail, str) else "error"
        return _err(exc.status_code, detail)

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, __: Exception) -> JSONResponse:
        return _err(500, "internal error")

    # --- per-request JSON access log (AC-23) ---------------------------------
    @app.middleware("http")
    async def _access_log(request: Request, call_next: Any) -> Response:
        start = time.perf_counter()
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - start) * 1000, 3)
        route = request.scope.get("route")
        template = getattr(route, "path", request.url.path)
        entry: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "method": request.method,
            "path": request.url.path,
            "route": template,
            "status": response.status_code,
            "duration_ms": duration_ms,
        }
        code = request.path_params.get("code")
        if code is not None:
            entry["code"] = code
        access_log.info(json.dumps(entry))
        return response

    # --- reserved routes: register BEFORE the broad GET /{code} catch-all -----
    @app.get("/health")
    async def health() -> JSONResponse:
        """Liveness probe: touches the datastore, no auth, works empty (AC-7)."""
        await run_in_threadpool(storage.ping)
        return JSONResponse(status_code=200, content={"status": "ok"})

    @app.post("/api/shorten")
    async def shorten(request: Request) -> JSONResponse:
        """Validate raw body centrally; A-1 dedupe + A-2 minting; 201 on success."""
        body = await _read_body_capped(request)
        if body is None:
            return _err(400, "request body too large")
        try:
            data = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return _err(400, "body must be valid JSON")
        if not isinstance(data, dict):
            return _err(400, "body must be a JSON object")
        if "url" not in data:
            return _err(400, "url is required")
        result = _validate_url(data["url"])
        if isinstance(result, JSONResponse):
            return result
        url = result

        # A-1: idempotent dedupe -- return the EXISTING code (do not reset clicks).
        existing = await run_in_threadpool(storage.find_code_by_url, url)
        if existing is not None:
            return JSONResponse(
                status_code=201,
                content={
                    "code": existing,
                    "short_url": _short_url(config, request, existing),
                },
            )

        # A-2: mint a fresh code, retrying on PK collision (bounded).
        code = await run_in_threadpool(_mint, storage, codec, url)
        if code is None:
            return _err(500, "could not allocate a code")
        return JSONResponse(
            status_code=201,
            content={"code": code, "short_url": _short_url(config, request, code)},
        )

    @app.get("/api/stats/{code}")
    async def stats(code: str) -> JSONResponse:
        """Return ``{url,code,clicks,created_at}`` or 404 (AC-5)."""
        row = await run_in_threadpool(storage.get_stats, code)
        if row is None:
            return _err(404, "not found")
        return JSONResponse(status_code=200, content=row)

    @app.delete("/api/{code}")
    async def delete(code: str) -> Response:
        """Delete: 204 empty body on removal, 404 otherwise; 2nd delete -> 404."""
        removed = await run_in_threadpool(storage.delete, code)
        if not removed:
            return _err(404, "not found")
        return Response(status_code=204)

    # --- broad catch-all LAST so reserved segments are never swallowed --------
    @app.get("/{code}")
    async def redirect(code: str) -> Response:
        """Real 302 to the stored URL (A-3 verbatim); increments on hit (AC-4).

        A 404 never increments: gate the redirect on ``incr`` returning True so a
        concurrent delete yields 404, not a 5xx.
        """
        hit = await run_in_threadpool(storage.incr, code)
        if not hit:
            return _err(404, "not found")
        url = await run_in_threadpool(storage.get_link, code)
        if url is None:
            # Raced with a delete between incr and read: treat as gone.
            return _err(404, "not found")
        return Response(status_code=302, headers={"Location": url})

    @app.on_event("shutdown")
    async def _shutdown() -> None:
        """Drain the writer thread on clean shutdown (AC-19)."""
        await run_in_threadpool(storage.close)

    # Expose the seams for the entrypoint (Task 05) and tests.
    app.state.storage = storage
    app.state.codec = codec
    app.state.config = config
    return app


def _mint(storage: Storage, codec: Codec, url: str) -> str | None:
    """Insert ``url`` under a fresh code, retrying on PK collision (bounded).

    Returns the persisted code, or ``None`` if every attempt collided (so a code
    the service cannot serve is never emitted, AC-11). Runs on a worker thread.
    """
    for _ in range(_MINT_ATTEMPTS):
        code = codec.generate()
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            storage.create(code, url, now_iso)
        except sqlite3.IntegrityError:
            continue
        return code
    return None
