# Security policy

## Reporting a vulnerability

Please **do not open a public issue**. Use GitHub's
[private vulnerability reporting](https://github.com/Abolfazlrwm/ganjeh/security/advisories/new).
You will get an answer within 7 days. Supported version: the latest release.

## Threat model (v0.1)

**Protected against**
- Database dumps and backups leaking content: content, tags, transactions and reminder
  texts are AES-256-GCM encrypted with per-user keys wrapped by a master key; search
  uses keyed term hashes (ADR 0003).
- Cross-user access: every query filters on `user_id`; tested in integration tests.
- Forged webhooks: Telegram secret header / Bale path secret, constant-time compare.
- Duplicate webhook deliveries: de-duplicated by `update_id`.
- SSRF through saved links: http(s) only, public addresses only (checked on every
  redirect), size and time limits.
- Secrets in logs: bot tokens and bearer tokens are redacted; message content is never
  logged; the API access log is off because Bale webhook URLs carry the secret.
- Secrets in git: `.env` is ignored; gitleaks runs in CI and in pre-commit.

**Not protected against / known limits**
- A compromised server with the master key can read everything (the worker must
  decrypt to process). This is encryption at rest, not end-to-end encryption.
- `/delete_all` acts on the live database. It cannot erase prior database snapshots,
  a user's downloaded exports, jobs already queued in Redis, or messenger history.
  Document backup expiry and restoration procedures before accepting real archives.
- Embedding vectors are plaintext and leak some semantics; use
  `GANJEH_EMBEDDING_PROVIDER=none` if that matters to you.
- Blind-index frequency analysis, timestamps and item counts are visible to a DB reader.
- DNS rebinding between the SSRF check and the connection is not fully closed; run the
  worker without access to internal networks.
- Text sent to a configured LLM / STT endpoint leaves the server, by design.

## Operator checklist
- Generate a unique `GANJEH_MASTER_KEY`, back it up offline, never commit it.
- Use random webhook secrets (`openssl rand -hex 24`).
- Revoke and rotate bot tokens if they were ever pasted anywhere public.
