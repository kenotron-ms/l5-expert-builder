# Product Requirements — URL Shortener

## Summary

A single-process HTTP service that turns http/https URLs into short, stable
base62 codes and redirects those codes back to the original URLs. It is built on
FastAPI over a single SQLite database file, binds only to `127.0.0.1`, and is
designed for exactness under concurrency, robust rejection of adversarial input,
and clean, durable lifecycle behavior.

## Goals

- Provide a small, predictable REST API (five endpoints) for creating,
  following, inspecting, and deleting short links.
- Guarantee **exact** click counts under heavy concurrent load with no lost
  updates and no leaked database-lock errors.
- Reject adversarial or malformed input with a uniform JSON error envelope and
  the correct status code (never a stack trace, HTML page, `422`, or `413`).
- Preserve submitted URLs **verbatim** so redirects land exactly where intended.
- Be reproducible (seedable code generation) and operationally clean (fast cold
  start, graceful SIGTERM that drains in-flight writes, durable across restart).

## Non-goals

- Multi-process / horizontally-scaled writers against one DB file (out of scope;
  the single-writer discipline assumes one process on one DB file).
- Authentication, user accounts, custom vanity codes, or link expiry.
- Analytics beyond a single per-code click count.

## API surface

| Method | Path                | Success | Errors            | Purpose |
|--------|---------------------|---------|-------------------|---------|
| POST   | `/api/shorten`      | 201     | 400, 405          | Create (or return existing, A-1) short code for a URL. |
| GET    | `/{code}`           | 302     | 404               | Redirect to the stored URL; increments the click counter. |
| GET    | `/api/stats/{code}` | 200     | 404, 405          | Return `{url, code, clicks, created_at}`. |
| DELETE | `/api/{code}`       | 204     | 404, 405          | Delete a mapping (empty body on success). |
| GET    | `/health`           | 200     | —                 | Liveness probe; works against an empty DB. |

- `POST /api/shorten` returns `{code, short_url}`. `short_url` is an absolute
  http(s) URL whose path is exactly `/<code>`: `<base_url>/<code>` when
  `URLSHORT_BASE_URL` is set (joined with exactly one slash), otherwise the
  `scheme://host` origin is derived from the request's `Host` header.
- Every error response is `application/json` with exactly one key, `detail`,
  carrying a non-empty message. Wrong method on a known path yields `405`,
  distinct from `404`.
- The canonical short-code pattern is `^[0-9A-Za-z]{7}$` (see `codec.CODE_REGEX`);
  it is byte-identical across the codec, `design/openapi.yaml`, and
  `design/DATA_MODEL.md`.

## Key product decisions (A-1 / A-2 / A-3)

### A-1 — Idempotent dedupe
Re-shortening a URL that already exists returns the **same** existing `code`
(still `201`) and does **not** reset its click statistics. This is required by the
primary job-to-be-done: a user re-shortening the same URL expects the same stable
short link, not a new one or reset stats (see `design/JTBD.md`). Implemented via a
`find_code_by_url` lookup before minting.

### A-2 — Code generation
Codes are **random** base62 of **fixed length 7** (within the allowed `[4, 12]`
range), drawn from a seedable RNG, and never a reserved segment or the empty
string. Uniqueness is enforced by the `code` primary key: an insert collision is
caught and retried with a fresh code, bounded so the service never emits a code it
cannot serve. Trade-off and rationale are detailed in `design/DATA_MODEL.md`.

### A-3 — Store verbatim
The submitted URL is stored byte-for-byte and returned unchanged as the redirect
`Location` header and in `/api/stats`, so redirects are exact and no
normalization can change the destination.

## Quality requirements

- **Concurrency exactness:** a single serialized writer thread applies the atomic
  `UPDATE links SET clicks = clicks + 1 WHERE code = ?`; concurrent redirects
  produce exact totals with zero lost updates and zero leaked lock errors.
- **Latency:** redirect p95 < 50 ms and p99 < 150 ms under contention (ample
  headroom measured in the spike).
- **Input validation:** raw-body, centralized, ordered checks — 8192-byte body
  cap (streamed, pre-buffer), 2048-byte URL cap (UTF-8 bytes), control-character
  rejection, http/https scheme allowlist (case-insensitive), real-host
  requirement — all malformed classes mapped to `400`.
- **Safety of `{code}`:** all code access is parameterized SQL, so traversal /
  SQL-metacharacter / unknown codes are a clean `404` and never corrupt or error
  the datastore.
- **Lifecycle:** binds `127.0.0.1:PORT` only; fast cold start; one structured
  JSON startup log line; one JSON access-log line per request; graceful SIGTERM
  drains the writer within 5 s; state is durable across restart.
- **Configuration** (env vars): `PORT` (default 8000), `URLSHORT_DB` (default
  `urlshort.db`), `URLSHORT_SEED` (optional; reproducible codes), and
  `URLSHORT_BASE_URL` (optional short_url prefix, used verbatim).
