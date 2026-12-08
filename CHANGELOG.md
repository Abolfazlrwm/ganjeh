# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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

[Unreleased]: https://github.com/Abolfazlrwm/ganjeh/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Abolfazlrwm/ganjeh/releases/tag/v0.1.0
