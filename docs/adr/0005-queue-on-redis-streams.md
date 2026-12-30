# 0005 — Queue messages on Redis Streams and deduplicate deliveries

- Status: accepted
- Date: 2026-12-08

## Context
Webhooks must be answered fast; voice, link and PDF processing take seconds to
minutes. Telegram retries webhooks that fail or time out.

## Decision
The bot encrypts the job before sending it to Redis. One Lua script checks
`platform:update_id`, appends the job with `XADD`, then marks the update as seen
for 24 hours. Concurrent deliveries cannot interleave these steps. The order matters:
Redis does not roll back earlier writes if a script fails. If `XADD` fails, the
messenger can deliver the update again without hitting a stale marker.

Workers read with `XREADGROUP` and remove completed jobs with `XACK` and `XDEL`.
If sending a reply fails, the worker logs the job ID and status code and moves on.
It does not retry the message: the note may already be in PostgreSQL. Background
link enrichment has a separate limit of three attempts.

## Consequences
Deduplication covers admission to the queue, not database writes. A worker can
crash after saving a note but before acknowledging its job. `XAUTOCLAIM` can
then deliver that job again. A missing reply also does not mean the save failed.
