# URL Shortener

A small HTTP service that shortens http/https URLs, redirects short codes to their targets, and tracks click counts with durable SQLite persistence.

## What this is

This is a single-process REST service built with FastAPI and SQLite. It turns any valid http/https URL into a short base62 code, redirects visitors from `/{code}` to the original URL, and keeps an exact click count per code even under concurrent traffic. It binds only to `127.0.0.1`, stores data durably (surviving restarts), and rejects malformed or adversarial input with a uniform JSON error response. Re-shortening the same URL returns the same existing code without resetting its stats.

## Install

```bash
pip install -r solution/requirements.txt
```

Pinned runtime dependencies: `fastapi==0.141.1`, `uvicorn==0.52.4`.

## Usage

Start the service (it serves on `127.0.0.1:8000` by default; set `PORT` to change the port):

```bash
python -m solution.main
```

Configuration is read from the environment:

| Variable            | Default        | Meaning |
|---------------------|----------------|---------|
| `PORT`              | `8000`         | TCP port to bind on `127.0.0.1`. |
| `URLSHORT_DB`       | `urlshort.db`  | Path to the SQLite database file (created if missing). |
| `URLSHORT_SEED`     | *(unset)*      | Optional integer seed for reproducible code generation. |
| `URLSHORT_BASE_URL` | *(unset)*      | Optional verbatim prefix for the returned `short_url`. When unset, the origin is derived from the request. |

### Example 1 — Shorten a URL

```bash
curl -s -X POST http://127.0.0.1:8000/api/shorten \
  -H 'Content-Type: application/json' \
  -d '{"url": "https://example.com/some/long/path"}'
```

Expected output (the `code` is randomly generated, 7 base62 characters):

```json
{"code": "Ab3xK9z", "short_url": "http://127.0.0.1:8000/Ab3xK9z"}
```

### Example 2 — Follow the short code (redirect + click count)

```bash
curl -s -i http://127.0.0.1:8000/Ab3xK9z
```

Expected output — a `302` whose `Location` is the original URL, verbatim:

```
HTTP/1.1 302 Found
location: https://example.com/some/long/path
```

### Example 3 — Read click statistics

```bash
curl -s http://127.0.0.1:8000/api/stats/Ab3xK9z
```

Expected output (`clicks` reflects the redirect above; `created_at` is ISO-8601 UTC):

```json
{"url": "https://example.com/some/long/path", "code": "Ab3xK9z", "clicks": 1, "created_at": "2026-08-25T12:00:00+00:00"}
```

## Endpoints

| Method | Path                | Success | Errors   | Purpose |
|--------|---------------------|---------|----------|---------|
| POST   | `/api/shorten`      | 201     | 400, 405 | Create (or return existing) short code for a URL. Returns `{code, short_url}`. |
| GET    | `/{code}`           | 302     | 404      | Redirect to the stored URL; increments the click counter. |
| GET    | `/api/stats/{code}` | 200     | 404, 405 | Return `{url, code, clicks, created_at}`. |
| DELETE | `/api/{code}`       | 204     | 404, 405 | Delete a mapping (empty body on success). |
| GET    | `/health`           | 200     | —        | Liveness probe. Returns `{"status":"ok"}`. |

Every error response is JSON with a single `detail` key carrying a non-empty message.
