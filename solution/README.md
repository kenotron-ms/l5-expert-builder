# URL Shortener

A single-process HTTP service (FastAPI + SQLite) that turns http/https URLs into
short, stable base62 codes and redirects those codes back to the original URLs.
It binds only to `127.0.0.1`, keeps exact click counts under concurrent load, and
rejects adversarial input with a uniform JSON error envelope.

## Install & run

```bash
pip install -r solution/requirements.txt
python -m solution.main
```

Pinned runtime dependencies (`solution/requirements.txt`): `fastapi==0.141.1`,
`uvicorn==0.52.4`.

`python -m solution.main` loads configuration from the environment, opens (or
creates) the SQLite database, emits one structured JSON startup log line, and
serves the API on `127.0.0.1:PORT`. A `SIGTERM`/`SIGINT` triggers a graceful
shutdown that drains the single writer thread (within 5 s) so in-flight writes
are not lost; state is durable across restarts against the same `URLSHORT_DB`.

### Environment variables

| Variable            | Default        | Meaning |
|---------------------|----------------|---------|
| `PORT`              | `8000`         | TCP port to bind on `127.0.0.1`. Invalid values fall back to `8000`. |
| `URLSHORT_DB`       | `urlshort.db`  | Path to the SQLite database file (created if missing). |
| `URLSHORT_SEED`     | *(unset)*      | Optional integer seed for the code generator's RNG. When set, code generation is reproducible; invalid/missing values mean an unseeded RNG. |
| `URLSHORT_BASE_URL` | *(unset)*      | Optional prefix for the returned `short_url`. Used verbatim (joined to the code with exactly one slash). When unset, the `scheme://host` origin is derived from the request's `Host` header so `short_url` is always an absolute http(s) URL with path `/<code>`. |

## Endpoints

| Method | Path                | Success | Errors     | Purpose |
|--------|---------------------|---------|------------|---------|
| POST   | `/api/shorten`      | 201     | 400, 405   | Create (or return existing, A-1) short code for a URL. Returns `{code, short_url}`. |
| GET    | `/{code}`           | 302     | 404        | Redirect to the stored URL (verbatim `Location`); increments the click counter. |
| GET    | `/api/stats/{code}` | 200     | 404, 405   | Return `{url, code, clicks, created_at}`. |
| DELETE | `/api/{code}`       | 204     | 404, 405   | Delete a mapping (empty body on success). |
| GET    | `/health`           | 200     | —          | Liveness probe; works against an empty DB. Returns `{"status":"ok"}`. |

Every error response is `application/json` with exactly one key, `detail`,
carrying a non-empty message — never a stack trace, HTML page, `422`, or `413`.
Wrong method on a known path yields `405`, distinct from `404`.

`created_at` in `/api/stats` is a verbatim ISO-8601 UTC timestamp minted at
creation time.

## Ambiguity resolutions

These resolutions match `design/PRD.md`, `design/JTBD.md`,
`design/DATA_MODEL.md`, and `design/openapi.yaml`.

### A-1 (idempotency) — dedupe, return existing

Re-`POST`ing the **same** (verbatim) URL returns the **existing** `code` (still
`201`) and does **not** reset that code's click statistics. The lookup is keyed on
the stored form of the URL, which — because URLs are stored verbatim (A-3) — is
the exact bytes submitted. Implemented via a `find_code_by_url` lookup before
minting. Rationale: a user re-shortening a URL expects the same stable short link
and intact stats, not a new divergent code (see `design/JTBD.md`).

### A-2 (code length / charset) — random base62, fixed length 7

Codes are **random** base62 over `[0-9A-Za-z]` with a **fixed length of 7**,
matching the regex `^[0-9A-Za-z]{7}$` (the canonical `codec.CODE_REGEX`). Reserved
segments (e.g. `health`, `api`, `docs`, `redoc`, `openapi.json`, `favicon.ico`)
and the empty string are never emitted. Codes are drawn from a seedable RNG
(`URLSHORT_SEED`) for reproducibility. Uniqueness is enforced by the `code`
primary key: an insert collision is caught and retried with a fresh code, bounded
so the service never emits a code it cannot serve.

### A-3 (URL normalization) — store verbatim

The submitted URL is stored byte-for-byte with **no normalization**. The redirect
`Location` header and `stats.url` are byte-identical to what was submitted, so a
redirect always lands exactly where intended.
