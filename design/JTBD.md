# Jobs To Be Done (JTBD)

This document captures the jobs the URL shortener exists to serve, framed as
JTBD statements. The A-1 dedupe decision is justified directly from the primary
job below.

## Primary job — Get a stable, shareable short link for a URL

> **When** I have a long URL I want to share or reuse,
> **I want to** turn it into a short link,
> **so I can** distribute it easily and reliably.

### The A-1 sub-job that justifies idempotent dedupe

> **When** I re-shorten a URL I have already shortened before,
> **I want to** get back the **same** stable short link — not a brand-new one,
> and **without** my existing click statistics being reset,
> **so I can** trust that a given URL always maps to one durable code I can keep
> using and keep measuring.

**Decision A-1 = idempotent dedupe.** `POST /api/shorten` with a URL that already
exists returns the **existing** `code` (still `201`) and does **not** mint a new
code or reset that code's `clicks`. This is the behavior the job above demands:
the user's mental model is "this URL has *a* short link," so producing a second,
divergent code (and silently orphaning the first, or zeroing its stats) would
break the very stability they came for. Implementation: the shorten path looks up
the URL via `find_code_by_url` before minting and returns the existing code on a
hit, leaving its counter untouched.

## Supporting jobs

### Follow a short link and land on the original destination

> **When** I click or open a short link,
> **I want to** be taken to the exact URL that was shortened,
> **so I can** reach the intended destination without surprises.

This justifies **A-3 = store-verbatim**: the redirect `Location` header is the
submitted URL byte-for-byte, so no normalization or re-encoding can change where
the user lands.

### Understand how a link is performing

> **When** I have shared a short link,
> **I want to** see how many times it has been followed,
> **so I can** gauge its reach.

This justifies the exact, never-lost click counter surfaced by `/api/stats/{code}`
— and reinforces A-1: resetting stats on a re-shorten would destroy the very
measurement this job depends on.

### Retire a link I no longer want

> **When** a short link is no longer needed,
> **I want to** delete its mapping,
> **so I can** ensure it no longer resolves.

This justifies `DELETE /api/{code}` returning `204` on removal and `404`
thereafter.

### Trust that the service is up and my links are safe

> **When** I operate or depend on the service,
> **I want to** confirm it is alive and that hostile input cannot break it,
> **so I can** rely on it in production.

This justifies the `/health` probe and the centralized, fail-closed input
validation (every malformed input becomes a clean `400`, never a stack trace or
an unexpected `422`/`413`).
