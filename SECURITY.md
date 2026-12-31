# Handling private archives

Use [private reporting](https://github.com/Abolfazlrwm/ganjeh/security/advisories/new)
for security problems. Do not post account data, archives, credentials or raw logs
in a public issue. Use synthetic examples. The supported version is the latest release.

## What the host can see

Ganjeh is not end-to-end encrypted. The worker and enabled archive clients need
plaintext during processing. A host with the database and the deployment key
can decrypt the stored content. Keep the key outside the repository and back it
up separately from database snapshots.

- PostgreSQL stores encrypted item content, tags, transaction details and reminder
  text. Each user has a wrapped data key. Account and chat IDs, timestamps, item
  types, lengths, counts, keyed term frequencies and embedding vectors are not
  hidden. The vectors can reveal meaning. See [ADR 0003](docs/adr/0003-encryption-and-blind-index.md).
- Redis holds encrypted job payloads, delivery and quota state, button state and
  expiring digests of the random parts of client grants. Do not expose Redis or
  PostgreSQL to the public internet. Restrict administrative access to backups.
- The hosted pilot's suggestion button contains a random handle. For five minutes
  at most, its account-scoped Redis entry holds encrypted item and chunk IDs,
  not the query, excerpts or embeddings. Opening it consumes the entry and
  reads only passages still present in that account. Redis backups can outlive
  the timer. The normal encrypted message queue is separate.
- Accounts on different messengers are separate. Only private bot chats are
  processed. The messenger still receives messages, bot replies and exports.

## External processing

- Sending a link can contact its destination, including links imported from a
  Telegram export. Redirect, size and timeout checks are not a replacement for
  outbound network controls. Restrict worker egress to required services. The
  extension stores a reviewed URL and optional selection without fetching the page.
- With local embeddings, model weights may be downloaded on first use. A remote
  embedding endpoint receives document chunks and queries. To run without vectors,
  set `GANJEH_EMBEDDING_PROVIDER=none` and reindex existing archives if necessary.
- The LLM is off by default. When enabled, it can receive saved text for summaries
  and tags, and questions with numbered passages for `/ask`. Bank SMS tagging is
  rule-based, but those messages can appear in search results and answer excerpts.
  Citation numbers are checked for range, not for factual support.
- Speech-to-text and [OCR](docs/ocr.md) receive entire uploads when enabled. The
  operator must choose trusted endpoints and disclose their retention policies.
- [Paired clients](docs/clients.md) are off by default. Enable only the interfaces
  you need over HTTPS. Keep pairing messages private. Use `/disconnect` to revoke
  grants; revocation cannot retract excerpts already sent to a client.

## Operations and deletion

Keep request logging disabled in the API and reverse proxy. The Bale webhook URL
carries its secret. Do not log bodies, authorization headers, cookies or bot
responses. Review proxy, tracing and provider settings separately. Rotate exposed
credentials and invalidate any affected sessions.

`/export` sends readable JSON, not a backup of attachments. Confirming `/delete_all`
deletes the user, wrapped key and dependent rows from the live PostgreSQL database.
It does not purge earlier snapshots, exports, messenger history, previously sent
content or pending Redis jobs. Jobs in flight can finish after deletion. Define
retention and restore procedures before accepting personal archives, and prevent
restores from reintroducing deleted records.

For a limited trial, set per-user daily budgets for saves, `/ask` and link fetches
with `GANJEH_DAILY_QUOTA_ITEMS`, `GANJEH_DAILY_QUOTA_ASKS` and
`GANJEH_DAILY_QUOTA_LINKS`. They reset at midnight in Tehran. The bot reserves
one slot per imported message before inserting any. These are attempt limits:
a failure after admission can consume quota and leave a partial import. The
administrative import CLI is not a public ingestion route. Per-user budgets are
not a global cap on hosting cost.
