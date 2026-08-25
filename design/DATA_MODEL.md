# Data Model

The service persists a single table in one SQLite database file. There is no
other durable state. This document records the schema, the short-code generation
choice (A-2) and its trade-off, and the atomic click-increment strategy.

## Table: `links`

```sql
CREATE TABLE IF NOT EXISTS links (
    code       TEXT PRIMARY KEY,
    url        TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    clicks     INTEGER NOT NULL DEFAULT 0
);
```

| Column       | Type      | Constraints                              | Meaning |
|--------------|-----------|------------------------------------------|---------|
| `code`       | TEXT      | PRIMARY KEY                              | The short code (A-2). Uniqueness is enforced by the primary key; a collision on insert raises `sqlite3.IntegrityError`, which the app catches to retry with a fresh code. |
| `url`        | TEXT      | NOT NULL                                 | The original URL, stored **verbatim** (A-3). It is returned byte-for-byte as the redirect `Location` header and in `/api/stats`. The `find_code_by_url(url)` read looks this column up to power A-1 idempotent dedupe (return the existing code instead of minting a new one). |
| `created_at` | TIMESTAMP | NOT NULL DEFAULT CURRENT_TIMESTAMP       | Creation time. The application always supplies an explicit ISO-8601 UTC string (`datetime.now(timezone.utc).isoformat()`) at insert time; the column DEFAULT is a schema-level safety net. Stored and returned verbatim, and remains `datetime.fromisoformat`-parseable (AC-5). |
| `clicks`     | INTEGER   | NOT NULL DEFAULT 0                       | Number of successful redirects served. A brand-new row starts at 0; every redirect hit increments it by exactly one. |

The schema is created idempotently (`IF NOT EXISTS`) when the storage layer
starts, so cold start on a fresh database file works with no migration step.

## Short-code generation (A-2)

- **Charset:** base62 = `[0-9A-Za-z]`.
- **Length:** a **fixed 7 characters**, which sits inside the allowed `[4, 12]`
  range. Seven base62 characters give 62^7 ≈ 3.5 × 10^12 distinct codes, so the
  probability of a random collision is negligible at any realistic corpus size,
  while the code stays short enough to be pleasant to share.
- **The single canonical pattern is `^[0-9A-Za-z]{7}$`.** This exact string is
  exported as `solution.codec.CODE_REGEX` and is byte-identical to the `pattern`
  declared in `design/openapi.yaml`. There is exactly one regex; it is never
  re-declared elsewhere.
- **Reserved segments:** a generated code is never one of the reserved top-level
  segments and never the empty string, so a code can never shadow a real route.
  Reserved set: `{"health", "api", "docs", "redoc", "openapi.json",
  "favicon.ico", ""}`. Reserved routes are also registered before the broad
  `GET /{code}` catch-all so they are never swallowed.

### Choice and trade-off: random base62 + collision retry

We generate a **random** base62 code from a seedable RNG (the seed comes from
`URLSHORT_SEED`, enabling reproducible tests) rather than encoding a sequential
counter.

- **Pro:** Simple and stateless to generate; the output is uniform and
  non-enumerable (a client cannot guess the next code by incrementing), and it
  requires no shared monotonic counter.
- **Con:** Randomness admits a *rare* collision with an existing `code`. We
  handle this by letting the `code` primary key reject the duplicate: `create()`
  raises `sqlite3.IntegrityError`, and the application retries with a freshly
  generated code, bounded to a small number of attempts. At 62^7 keyspace this
  retry essentially never fires, but the bound guarantees we never emit a code
  the datastore could not actually store.

The alternative — a sequential counter encoded to base62 — would avoid
collisions entirely but makes codes enumerable and reintroduces a shared,
monotonic write hotspot; we deliberately chose uniform random + retry.

## Atomic click-increment strategy

Exactness under concurrency, zero lock-error leakage, and the p95/p99 latency
budget must hold simultaneously. The strategy (adapted from the recommended
spike, `.ai/hard_parts/slot_1/SOLUTION.md`):

- **Datastore-owned arithmetic.** The increment is a single atomic SQL
  statement — never a read-modify-write in application code:

  ```sql
  UPDATE links SET clicks = clicks + 1 WHERE code = ?;
  ```

  Because the database performs the `+ 1`, no update can be lost to interleaving.

- **Single serialized writer thread.** Exactly one thread owns one write
  connection; all writes (`create`, `incr`, `delete`) are queued to it. With a
  single writer there is **no writer-vs-writer contention**, so a `SQLITE_BUSY`
  / "database is locked" error cannot arise and can never leak as a 5xx. Reads
  (`get_link`, `get_stats`, `find_code_by_url`, `ping`) use short-lived,
  read-only connections that, under WAL, proceed without blocking the writer.

- **WAL + `synchronous=NORMAL`.** Write-Ahead Logging lets readers and the
  writer proceed concurrently; `synchronous=NORMAL` commits after each job for
  durability across a clean shutdown while keeping per-write latency very low.
  Measured tail latency in the spike was ~1.15 ms p95 / ~1.35 ms p99 — far under
  the 50 ms / 150 ms budget.

- **404 never increments.** `incr` returns whether a row was actually updated
  (`rowcount > 0`). The redirect route only serves a 302 when `incr` reports a
  hit; an unknown, deleted, or hostile `{code}` updates zero rows → 404, with no
  phantom count. All `{code}` access is parameterized, so metacharacters and
  traversal sequences are just non-matching keys, never a query error.

- **Durability + drain on shutdown.** The writer commits after each job; on
  shutdown it drains its queue and joins within the 5 s budget (wired from the
  ASGI shutdown hook), so a code created just before SIGTERM survives a restart
  and its click count is exact.
