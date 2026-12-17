<div align="center">

# Ganjeh · گنجه

**A Persian-first second brain for Telegram and Bale.**
Forward anything — notes, links, voice, PDFs, bank SMS — and find it again in Farsi.
Ask your own archive questions and get answers that cite their sources.

[![CI](https://github.com/Abolfazlrwm/ganjeh/actions/workflows/ci.yml/badge.svg)](https://github.com/Abolfazlrwm/ganjeh/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Abolfazlrwm/ganjeh?sort=semver)](https://github.com/Abolfazlrwm/ganjeh/releases)
[![Search R@5](https://img.shields.io/badge/Persian%20search%20Recall%405-0.938-2ea44f)](eval/README.md)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776ab)](pyproject.toml)
[![mypy strict](https://img.shields.io/badge/mypy-strict-1f5082)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

[فارسی](README.fa.md) · [Website](https://abolfazlrwm.github.io/ganjeh) · [Roadmap](ROADMAP.md) · [Architecture decisions](docs/adr)

<img src="docs/assets/demo.png" alt="A Ganjeh conversation: saving a Wi-Fi password, a dentist's address, a forwarded bank SMS and a Jalali reminder, then finding them in Persian" width="420">

<sub>Real replies from v0.1.0 (worker + PostgreSQL + multilingual-e5-small, no LLM), rendered as a chat.</sub>

</div>

## Why

Millions of Iranians use Telegram's *Saved Messages* as a notebook. Nothing in it can
be found later: Persian search trips over `ي`/`ی`, half-spaces and digit scripts, and
voice notes and PDFs are not searchable at all. Ganjeh fixes that, in Persian, on
both Telegram and Bale, and on a server you control.

| | Ganjeh | Karakeep | Khoj |
|---|---|---|---|
| Persian normalization (ی/ک, ZWNJ, digits) | ✅ measured | ❌ | ❌ |
| Bale messenger | ✅ | ❌ | ❌ |
| Jalali reminders and months | ✅ | ❌ | ❌ |
| Iranian bank SMS -> expenses | ✅ ([bank-sms-ir](https://github.com/Abolfazlrwm/bank-sms-ir)) | ❌ | ❌ |
| Content encrypted per user at rest | ✅ | ❌ | ❌ |
| Works with no LLM at all | ✅ | partly | ❌ |

## Quick start

```bash
git clone https://github.com/Abolfazlrwm/ganjeh && cd ganjeh
cp .env.example .env   # set GANJEH_MASTER_KEY (openssl rand -base64 32 | tr '+/' '-_') and a bot token
docker compose up -d
```

That runs in **polling mode**: no domain, no TLS, nothing exposed. Message your bot.
For webhooks behind automatic HTTPS, set `COMPOSE_PROFILES=webhook`, `GANJEH_DOMAIN`,
`GANJEH_PUBLIC_URL` and the webhook secrets, then
`docker compose run --rm api ganjeh-bot set-webhook`.

> **Back up `GANJEH_MASTER_KEY`.** It wraps every user's encryption key; without it the
> database is unreadable — that is the point.

## What it does (v0.1.0)

| Send | Ganjeh |
|---|---|
| Text | saves, auto-tags (`#سلامت`, `#مالی`, your own `#hashtags`) |
| A link | fetches the page (SSRF-guarded), extracts the article, summarizes it |
| A voice note | transcribes it with [Sokhan](https://github.com/Abolfazlrwm/sokhan) or any Whisper-compatible server |
| A PDF | extracts its text (Arabic presentation forms fixed) |
| A forwarded bank SMS | records the transaction; `/spent آذر` sums a Jalali month |
| «۲۵ آذر ساعت ۱۰ یادم بنداز قسط وام» | schedules a reminder (Tehran time) |
| «هر روز ساعت ۸ یادم بنداز قرص»، «هر شنبه یادم بنداز مرور برنامه» or «هر ماه ۵ام یادم بنداز قسط» | repeats daily, weekly or on a Jalali calendar day (months without that day are skipped); `/reminders` marks repeating ones with 🔁 |
| `result.json` from Telegram Desktop | imports your whole *Saved Messages* history in one go |

Commands include `/search` (or start a message with `؟`), `/ask`, `/recent`,
`/tag`, `/tags` (list tag counts), `/spent`, `/reminders`, `/cancel`, `/delete`,
`/import`, `/export`, and `/delete_all`.

## Search quality

What makes Persian retrieval hard? The same note might say «رمز وای‌فای کافه»
while the query says «پسورد اینترنت کافه». Compare a spelling change (`ی` vs `ي`)
with a change of meaning-preserving phrasing: the first tests normalization,
the second tests whether semantic search can recover the note.

**Scope:** these are synthetic examples written by one author, not user traffic.
The shipped score covers all 336 queries, including development examples.
Use the separate 168-query held-out half to assess the selected fusion weight.
[Dataset and split](eval/README.md) · [Saved evaluation](eval/results/e5-small-shipped.json).

Measured on a frozen benchmark of **336 Persian queries** over a 142-document archive
(hand-written keyword and paraphrase queries, plus keyboard spelling variants), with
95% bootstrap CIs from [persianeval](https://github.com/Abolfazlrwm/persianeval):

| | Recall@5 | MRR@10 |
|---|---|---|
| BM25 without Persian normalization (baseline) | 0.652 | 0.566 |
| Ganjeh keyword (BM25 + normalization) | 0.821 | 0.761 |
| **Ganjeh hybrid, shipped config** (BM25 + multilingual-e5-small, RRF) | **0.938** | **0.852** |
| Ganjeh hybrid on the held-out half only | 0.940 [0.905, 0.976] | 0.851 [0.803, 0.895] |

Normalization alone lifts misspelled-keyboard queries from 0.68 to 0.99 Recall@5;
embeddings carry paraphrases ("پسورد اینترنت کافه" -> "رمز وای‌فای کافه"). Method,
per-variant tables and limitations: [eval/README.md](eval/README.md). CI fails if
keyword Recall@5 drops below 0.78.

## Architecture

```mermaid
flowchart LR
    TG[Telegram] -- webhook / polling --> BOT
    BL[Bale] -- webhook / polling --> BOT
    subgraph edge [bot · api]
      BOT[Adapters<br/>verify · parse · de-dup]
    end
    BOT -- encrypted job --> Q[(Redis Streams)]
    Q --> W[Worker]
    W -- fetch, SSRF-guarded --> WEB[(Web)]
    W -- audio --> STT[Sokhan / Whisper API]
    W -- optional --> LLM[Ollama / any OpenAI-compatible]
    W --> EMB[e5-small ONNX, local]
    W <--> PG[(PostgreSQL + pgvector<br/>AES-GCM content · blind-index BM25)]
    W -- replies, reminders --> TG & BL
```

- **One codebase, two messengers.** A shared adapter base; Telegram and Bale differ only
  in forward parsing and webhook auth (Bale has no `secret_token`, so its secret is a
  path segment). Contract tests feed both platforms' update shapes. [ADR 0006](docs/adr/0006-messenger-adapters-and-webhook-auth.md)
- **Encrypted at rest, still searchable.** Per-user AES-256-GCM data keys wrapped by a
  master key; BM25 runs in SQL over keyed term hashes (a blind index), with scores
  tested equal to a reference implementation. [ADR 0003](docs/adr/0003-encryption-and-blind-index.md)
- **Exact per-user vector search**, no ANN filtering surprises. [ADR 0004](docs/adr/0004-exact-per-user-vector-search.md)
- **The bot only enqueues.** Heavy work happens in the worker; queue payloads are
  encrypted too. [ADR 0005](docs/adr/0005-queue-on-redis-streams.md)
- **The LLM is optional.** Default is none: extractive summaries, lexicon tags and
  `/ask` that returns cited passages. Plug in Ollama or any OpenAI-compatible API to get
  generated answers with validated `[n]` citations. [ADR 0008](docs/adr/0008-optional-swappable-llm.md)

Monorepo: `core/` (Persian text, Jalali, crypto, storage, search, providers),
`bot/` (adapters, webhook router, poller), `worker/` (pipeline, commands, reminders),
`api/` (FastAPI), `eval/`, `deploy/`, `docs/adr/`.

## Privacy

- Each user's data is isolated by `user_id` in every query and encrypted with that user's key.
- Message content is never logged; bot tokens are redacted from all log records.
- `/export` returns the archive as JSON; `/delete_all` removes the user and wrapped key from the live database, not previous backups or messenger history.
- Group chats are ignored. What leaves the server is your choice: the LLM and STT
  endpoints you configure receive the text/audio they process.

Threat model and limits: [SECURITY.md](SECURITY.md).

## Reused projects

[bank-sms-ir](https://github.com/Abolfazlrwm/bank-sms-ir) (dependency) ·
[sokhan](https://github.com/Abolfazlrwm/sokhan) (separate STT service — PolyForm
Noncommercial; commercial use of Sokhan needs its own license) ·
[docubot](https://github.com/Abolfazlrwm/docubot) (RRF, provider pattern) ·
[rategate](https://github.com/Abolfazlrwm/rategate) (token bucket) ·
[persianeval](https://github.com/Abolfazlrwm/persianeval) (statistics). Why each one is
used the way it is: [ADR 0002](docs/adr/0002-reusing-existing-projects.md).

## Development

```bash
uv sync --all-packages --group dev
docker run -d -p 55432:5432 -e POSTGRES_USER=ganjeh -e POSTGRES_PASSWORD=ganjeh -e POSTGRES_DB=ganjeh_test pgvector/pgvector:pg17
docker run -d -p 56379:6379 redis:7-alpine
export GANJEH_TEST_DATABASE_URL=postgresql+asyncpg://ganjeh:ganjeh@localhost:55432/ganjeh_test
export GANJEH_TEST_REDIS_URL=redis://localhost:56379/0
uv run pytest          # 168 tests: unit, contract (Telegram + Bale), integration
uv run ruff check . && uv run mypy
```

See [CONTRIBUTING.md](CONTRIBUTING.md) — good first issues are labelled.

## License

MIT © Abolfazl Ranjbaran. Third-party notices: [NOTICE](NOTICE).
