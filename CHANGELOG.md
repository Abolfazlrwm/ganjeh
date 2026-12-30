# Changelog

## [Unreleased]

## [0.2.0]

### Upgrading from 0.1.0

Stop polling or pause webhook traffic, then stop the old worker. Back up
PostgreSQL and keep a separate copy of the existing master key. Run the Compose
migration service before starting the new worker. Migrations 0002 and 0003 add
reminder recurrence and delivery state. Re-register Telegram webhooks for button
callbacks.

Keep the same embedding model on every process. If you change it, rebuild the
entire index before resuming traffic. The web app, browser extension, MCP and
OCR are off by default. OCR requires a separate service on the deployment host.

### Changed
- Add read-only shortcuts to `/help`. Describe the limits of imports, exports,
  media and deletion in the bot. Revoke client grants after confirmed deletion.
- The setup example uses multilingual-e5-base for new indexes. Existing
  installations with no model configured keep e5-small. Reindex before switching.
  See the [synthetic comparison](eval/README.md) and [migration notes](docs/adr/0007-embedding-model.md).

### Fixed
- Keep provider response descriptions and exception bodies out of application
  logs. The operation, exception class or messenger status remain available.
- Reserve a daily slot per imported message. Refuse oversized batches before
  writing any items. Optional `GANJEH_DAILY_QUOTA_LINKS` limits fetch attempts
  across direct and background links, without discarding saved URLs.
- Reindex the same title, summary, body and URL that were indexed on save. When
  keyword and vector search find different passages, cite the larger RRF contribution.
- Advance a reminder only after the messenger accepts it. Failed sends and expired
  reservations retry after 2, 5, 15, 60 and then 360 minutes. A crash after the send
  but before acknowledgement can still result in a second notification.
- Save a bank SMS, its transaction and its search index in one transaction. A failed
  index write no longer leaves a charge in `/spent`. Bank SMS use rule-based tags only.
- Use the bank-sms-ir 0.3.2 release wheel. Keep negative balances and midnight times.
- A failed Redis append no longer makes the bot ignore the next delivery of that update.
- A failed reply no longer stops a worker from processing the next message.

### Added
- Chromium side panel for reviewing and saving a page link or selection,
  searching the paired archive and correcting the keyboard layout offline.
- Optional Persian OCR for uploaded photos and PDFs with no extractable text.
  The [internal sidecar](docs/ocr.md) is off by default.
- Optional web app for browsing, searching and editing an archive. Sign in with
  `/web` in a private bot chat. See [client setup](docs/clients.md).
- Optional read-only MCP endpoint for `search` and `ask`. Pair with `/mcp`, revoke
  with `/disconnect`. The API rejects client requests unless explicitly enabled.
- Confirm or cancel `/delete_all` in a private chat. Reminder notifications have a
  one-use ten-minute snooze that leaves recurring schedules alone. Re-register
  Telegram webhooks so they receive callback queries.
- Compare pinned E5 and BGE-M3 models in a manual Actions run. Report the configured
  weight separately from the development winner, with the same similarity margin.
- Finglish search: Latin-script queries such as `ramz wifi` match Persian notes. Keyword
  search ORs bounded Persian spellings into BM25 (#19, @Aaditya1305), and the vector half
  of hybrid search now embeds the query respelled with spellings found in the user's own
  archive (#25). Historical Finglish results used a different model and query set.
- Recurring reminders: «هر شنبه …» weekly and «هر ماه ۵ام …» on a Jalali day, with a
  nullable `reminders.recurrence` column (migration 0002) (#20, @Aaditya1305). «هر روز …»
  repeats daily; confirmations and `/reminders` show the rule and `/export`
  includes it (#26).
- `/tags` lists your tags with item counts (#18, @Aaditya1305).
- Pets and veterinary care (`#حیوان_خانگی`) in the topic lexicon (#15, @Aaditya1305).
- Benchmark: 25 everyday notes and 50 colloquial, typo and Finglish queries, now 386
  queries (#17, @Aaditya1305); optional Finglish (72) and English (24) query sets.

## [0.1.0] - 2026-12-08

First public release: the MVP of a Persian-first second brain for Telegram and Bale.

### Added
- Telegram **and** Bale bots from one codebase: shared adapter layer, contract tests
  on both platforms' update shapes, webhook verification (Telegram secret header, Bale
  path secret) and long-polling mode for hosts without public HTTPS.
- Save text, links (SSRF-guarded fetch, main-text extraction, summary), voice notes
  (speech-to-text via Sokhan or any OpenAI-compatible endpoint) and PDFs.
- Automatic tags (item kind, hashtags, link domain, Persian topic lexicon; optional
  LLM suggestions) and `/tag`.
- Hybrid Persian search: BM25 over a blind index + multilingual-e5-small embeddings,
  fused with weighted RRF; Persian normalization for ی/ک, ZWNJ and digit scripts.
- `/ask`: answers grounded in the user's archive with validated `[n]` citations;
  works without an LLM by returning the most relevant passages.
- Forwarded bank SMS -> transactions (bank-sms-ir) and `/spent` per Jalali month.
- Jalali reminders in natural Persian («۲۵ آذر ساعت ۱۰ یادم بنداز …»).
- Import of Telegram Desktop *Saved Messages* JSON exports, with background link enrichment.
- Privacy: per-user AES-256-GCM envelope encryption, encrypted queue payloads, no content
  logging, token redaction, `/export`, and `/delete_all` for the live database.
- Demo quotas: rategate-style token bucket and Tehran-midnight daily limits.
- One-command self-hosting with Docker Compose (polling, webhook + Caddy, Ollama profiles).
- Persian retrieval benchmark (336 queries) with Recall@k/MRR, bootstrap CIs and a CI quality gate.
- CI: ruff, mypy --strict, 168 tests on PostgreSQL+pgvector and Redis, gitleaks,
  Docker compose smoke test; releases publish a GHCR image.

[Unreleased]: https://github.com/Abolfazlrwm/ganjeh/commits/main/
[0.2.0]: https://github.com/Abolfazlrwm/ganjeh/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Abolfazlrwm/ganjeh/releases/tag/v0.1.0
