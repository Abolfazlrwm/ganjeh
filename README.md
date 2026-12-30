# Ganjeh · گنجه

Save «قسط وام را ۲۵ آذر پرداخت کنم» in a private Telegram or Bale chat.
Send `؟قسط وام` to find the note later. Each messenger account has a separate
archive on the server you run.

[فارسی](README.fa.md) · [Try five sample searches](https://abolfazlrwm.github.io/ganjeh/) · [Roadmap](ROADMAP.md) · [CI](https://github.com/Abolfazlrwm/ganjeh/actions/workflows/ci.yml)

The sample page uses synthetic notes and keyword search. It is not a public bot.
This guide describes `main`; check the [release notes](CHANGELOG.md) before upgrading.

## Use the bot

| Send | Result |
|---|---|
| A note with `#سفر` | Searchable text and tags |
| A link | The worker tries to fetch and summarize the page. If it cannot, the URL stays searchable. |
| A voice message | A transcript if [Sokhan](https://github.com/Abolfazlrwm/sokhan) or a compatible speech service is configured |
| A PDF or photo | Text extraction for PDFs; optional [Persian OCR](docs/ocr.md) for uploaded images and textless PDFs |
| A supported bank SMS | A transaction. Send `/spent آذر` for the Jalali month. Check the amount against the original. |
| «هر روز ساعت ۸ یادم بنداز دارو» | A daily reminder in Tehran time; snoozing once does not move the series |
| «هر شنبه یادم بنداز مرور برنامه» or «هر ماه ۵ام یادم بنداز مرور برنامه» | Weekly or monthly reminder on the Jalali calendar, skipping months without that day |
| A Telegram Desktop JSON export of Saved Messages | Text, captions and available file names, not the media bytes. Imported links can be fetched later. |

Commands include `/search` (or start a message with `؟`), `/ask`, `/recent`,
`/tag`, `/tags` (list tag counts), `/spent`, `/reminders`, `/cancel`, `/delete`,
`/import`, `/export`, and `/delete_all`.

`/help` offers shortcuts. The [web app, Chromium extension and read-only MCP endpoint](docs/clients.md)
are separate opt-ins. Pair with `/web`, `/browser` or `/mcp`. Use `/disconnect`
to revoke access. Never share a pairing link or key.

## Search results

BM25 uses normalized keywords, including variants of `ی` and `ک`, spacing and
digit scripts. Embeddings can match paraphrases. Weighted reciprocal rank fusion
combines positions in the two lists rather than adding unrelated raw scores.
Without a language model, `/ask` returns numbered excerpts, not a generated answer.

**Synthetic benchmark, not user traffic.** One author produced the original
336 queries; another contributor added 50. There are 167 documents. The same
192 test queries have been used before. They are separate from the 194 tuning
queries, not a fresh blind sample.

| Search | Target in first five (Recall@5) |
|---|---:|
| Normalized BM25 | 160/192 |
| Multilingual E5 base alone | 188/192 |
| BM25 and E5 base, vector weight 5, margin 0.03 | 185/192 |

Fusion did not beat vectors alone here. E5 base was selected using development
rank, memory and latency, not the test scores. The ordinary CI gate checks
keyword retrieval, not embeddings. [Protocol, limitations and all models](eval/README.md) · [Raw result](eval/results/v2-multilingual-e5-base.json)

## Run from source

Use a machine with Docker Compose and network access to the chosen messenger.
The worker needs a running process. PostgreSQL and Redis need persistent storage. A static site alone
cannot run the bot.

```sh
git clone --filter=blob:none https://github.com/Abolfazlrwm/ganjeh.git
cd ganjeh
cp .env.example .env
```

1. On a fresh deployment, set a private `GANJEH_MASTER_KEY` (32 random bytes in URL-safe Base64) and at least one of `GANJEH_TELEGRAM_TOKEN` or `GANJEH_BALE_TOKEN`. Back up the master key offline, separately from the database.
2. Replace the sample database password in both `POSTGRES_PASSWORD` and `GANJEH_DATABASE_URL`. Use `GANJEH_IMAGE=ganjeh:local` for a source build. Do not commit the environment file.
3. For a first run without model downloads, set `GANJEH_EMBEDDING_PROVIDER=none`. The example otherwise loads E5 base. Keep `GANJEH_LLM_PROVIDER=none` unless you have chosen a provider.
4. Run `docker compose up -d --build`. The default is polling. Send `/start` in a private chat. A successful container health check alone does not verify delivery.

For webhooks, set `COMPOSE_PROFILES=webhook`, `GANJEH_DOMAIN`, the HTTPS
`GANJEH_PUBLIC_URL` and separate webhook secrets. After starting the services,
run `docker compose run --rm api ganjeh-bot set-webhook`. Repeat registration on
upgrade so Telegram delivers button callbacks. Do not run polling for that bot
at the same time.

**Upgrades:** back up first. Compose runs database migrations. Keep the previous
embedding model unless you [reindex the archive](docs/adr/0007-embedding-model.md).
Installations without an explicit model name still use E5 small. Enabling archive
clients may load a second model process.

## What stays private

- Groups are ignored. The server decrypts content to process it. This is encryption at rest with per-user keys, not end-to-end encryption. Identifiers, timestamps, term frequencies and embedding vectors are visible in storage.
- Saving or importing a link through the bot can contact the destination. A remote embedding service receives passages and queries. A configured LLM may receive text for tags and summaries when saving, and questions with excerpts for `/ask`. Speech and OCR services receive the files they process.
- `/export` sends a readable JSON archive with notes, transactions and reminders, not original attachments. Confirming `/delete_all` deletes the current database rows and wrapped user key. It does not erase old backups, exports, queued jobs or messenger history.

See [data handling](SECURITY.md) and [architecture decisions](docs/adr).

## Development and license

Python 3.12+ and a uv workspace: `core` owns storage and search, `bot` adapts
messenger updates, `worker` processes jobs and reminders, and `api` serves
webhooks and optional clients. [Contributing and tests](CONTRIBUTING.md).

[MIT](LICENSE) · [Notices](NOTICE). [bank-sms-ir](https://github.com/Abolfazlrwm/bank-sms-ir)
parses supported bank messages. Sokhan is a separate PolyForm Noncommercial
service; commercial use requires a separate license.
