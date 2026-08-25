"""Server entrypoint and clean-shutdown lifecycle for the URL shortener.

Runnable as ``python -m solution.main`` (AC-18). Loads the environment-driven
:class:`~solution.config.Config` (Task 01), builds the FastAPI app (Task 04),
logs the resolved DB path and bind address (AC-23), and runs uvicorn bound to
``127.0.0.1:PORT`` (AC-32 -- localhost only, no root/Docker required).

Clean shutdown (AC-10, AC-19): uvicorn installs SIGTERM/SIGINT handlers that
trigger a graceful shutdown which runs the ASGI lifespan ``shutdown`` event. The
app registered an ``on_event("shutdown")`` hook (Task 04) that calls
``storage.close()`` -- draining the single writer thread (join <= 5 s) so every
accepted write is committed before the process exits. To guarantee the writer is
drained even if the lifespan hook is bypassed (e.g. a hard shutdown path), we
also call ``storage.close()`` once more after the server returns; ``close()`` is
idempotent (a second drain on an already-joined writer is a no-op).

This module is deliberately thin: no business logic, no SQL, no routing -- it
only resolves config, logs, and owns the process lifecycle.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone

import uvicorn

from solution.app import create_app
from solution.config import Config, load_config


def _make_startup_logger() -> logging.Logger:
    """Return a stdout logger that emits raw pre-formatted JSON lines."""
    logger = logging.getLogger("urlshort.startup")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    return logger


def _log_startup(config: Config) -> None:
    """Emit one structured startup line with the resolved DB path + bind (AC-23)."""
    logger = _make_startup_logger()
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event": "startup",
        "db_path": config.db_path,
        "bind": f"{config.host}:{config.port}",
    }
    logger.info(json.dumps(entry))


def main() -> None:
    """Resolve config, build the app, and run uvicorn with a clean lifecycle.

    Binds ``127.0.0.1:PORT`` only. On SIGTERM/SIGINT uvicorn shuts down
    gracefully and runs the app's ASGI ``shutdown`` hook, which drains the
    storage writer. We defensively drain once more after the server returns so
    accepted writes are always committed before exit (AC-10, AC-19).
    """
    config = load_config()
    app = create_app(config)
    _log_startup(config)

    server_config = uvicorn.Config(
        app,
        host=config.host,
        port=config.port,
        log_level="info",
        # Lifespan must be on so the shutdown hook (writer drain) runs (AC-19).
        lifespan="on",
    )
    server = uvicorn.Server(server_config)
    try:
        # Blocks until a stop signal (SIGTERM/SIGINT) triggers graceful exit.
        server.run()
    finally:
        # Idempotent belt-and-suspenders drain of the single writer thread.
        storage = getattr(app.state, "storage", None)
        if storage is not None:
            storage.close()


if __name__ == "__main__":
    main()
