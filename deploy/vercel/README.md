# Private bot pilot on Vercel

This is an alternative to the resident Compose services for a small, invited trial.
It uses the existing PostgreSQL archive, encrypted Redis queue and worker, not the
desktop trial's in-memory index. Existing desktop notes are not imported. Keep
real financial and personal records out of the trial. Read [the storage and
deletion boundaries](../../SECURITY.md) before inviting anyone.

- Send `/start <invitation>` in a private chat. Wait for the reply before saving a note.
  Ten accounts share this deployment; Telegram and Bale count separately. Changing
  the invitation closes the old entry link, not existing accounts. `/delete_all`
  needs confirmation and removes the account from the active database.
- Telegram posts authenticated webhooks. Bale authenticates webhooks by URL, and
  the hosting access log records paths, so this deployment polls Bale instead.
  A QStash schedule sends an empty POST every two minutes, with no retries. A
  Vercel schedule also runs every 15 minutes with platform jitter. These are
  targets, not time guarantees. Don't rely on this pilot for urgent reminders.
- Search works without a model. The optional E5 build below adds semantic
  matches to the Persian and Finglish keyword search. Neither build enables
  a remote LLM, transcription, OCR or paired clients. Links can contact
  external sites. Per account, the daily limits are 50 saves, 5 link fetches
  and 20 `/ask` requests. The file limit is 5 MiB.

## What changes with E5

The builder fetches a pinned quantized E5 Small graph and tokenizer from
Hugging Face, checks each file and ranks two synthetic notes offline. The
function keeps only the model warm. For each eligible query it reads that
account's encrypted chunks, decrypts them in memory and embeds them again.
It neither calls an embedding service nor writes vectors to storage. Existing
notes need no reindex. This is still server-side processing, not end-to-end
encryption.

The pinned graph targets AVX-512 VNNI. The pilot checks the flags common to
all cores. Where native support is missing or unknown it requests ONNX
Runtime's x64 precision option. It does not change the index or need another
model download. [CPU replays](../../eval/README.md#reproducibility-across-cpus)
still show some ranking differences, and the protected path can be slower.
Do not use a change of host as a before/after test of a ranking rule.

Bare identifiers bypass the model. Tagged and date-filtered searches, queries
longer than 512 characters, and archives over 96 chunks or 8,192 characters of
indexed text use BM25 alone. The limit applies to the whole archive, never a
sample. If the model is busy, fails or exceeds six seconds, the pilot uses
keyword hits and checks the requested detail against the passages already
read for that search. Timing out does not stop an active CPU call.

When BM25 finds nothing and the best cosine is below 0.82, the bot offers
suggestions instead of printing notes. It also checks whether several notes
score almost alike. Exact references stay first. Matching the whole phrase
in one passage or agreeing on the top note can resolve a close race.

Both methods may just match a shared phrase. If a Persian qualifier differs
in the same position, the pilot looks up the missing part on its own. It must
pick the same passage from the existing in-memory vectors. A tie, a failed
qualifier check or a single-note archive cannot confirm the match. The check
can still defer useful synonyms or miss a subject change. See the
[paired results](../../eval/README.md#does-the-note-cover-the-subject).
A list made entirely of vector hits is labeled as suggestions.

The pilot also compares short Persian phrases against this account's current
passages. A recognized spelling or synonym needs a second concept in the same
clause. The pilot ranks matching passages with the existing vectors, even if
they missed the first five. It does not change saved text or the index.
Bare references and verified codes take precedence.

Mirror directions assume a left-hand-drive vehicle. The pilot can match
`آینهٔ راست` with `آینه بغل سمت شاگرد`, not an arbitrary occurrence of
`شاگرد`. Explicit steering information, a mixed direction or an ambiguous
phrase disables that inference. An opposite-side match alone is not a source
for `/ask`. These are [limited phrasing rules](../../eval/README.md#persian-wording-and-colloquial-forms),
not a general Persian paraphrase model.

After ranking, the pilot looks for the [requested detail](../../eval/README.md#does-the-passage-contain-the-answer)
in the passage it would show. For `قیمت کتاب فیزیک`, a note about the book
without a price cannot borrow a price from another note. A duration is not a
start time. The check can also distinguish a conflicting qualifier, such as
the east and west wings of a building. It skips verified identifiers.

For measurements and counts, the words near the value matter too.
`دمای فر برای پخت کروسان چند درجه‌ست؟` needs more than a temperature in
a different recipe. A duration alone is not a calendar date. The check can
remove hits but cannot add or reorder them. It runs on eligible keyword
fallback results too, with no new embedding request. See the
[paired replay](../../eval/README.md#which-object-does-the-number-describe).

Before saving a button, the pilot [filters the shortlist](../../eval/README.md#which-suggestions-are-worth-opening).
A receipt for the right book can help even if the price is missing. A price
for a different book should not. If nothing survives, the bot offers no
button and stores no list. Close vector scores alone do not force a literal
word match on a free-form question.

The last [answer check](../../eval/README.md#does-the-passage-answer-this-kind-of-question)
distinguishes a person, time, place, price, colour or material. For example,
`کی قرض دادم؟` asks when, but `به کی قرض دادم؟` asks who received the loan.
Only a single partial match with the full subject and an explicit transfer
in the requested direction can move from a button to a direct source. A weak
vector lead cannot. A missing fact can leave a more specific hint instead.

These are Persian wording rules, not a fact extractor. They can miss an
unlisted colour, an implicit subject or a distant pronoun. They run on the
passages already read for an eligible search, including a busy-model fallback,
without another model call. They never override a verified code.

`نمایش پیشنهادهای نزدیک` opens the remaining list once within five minutes.
The bot reads the referenced passages again without a second embedding call.
A deleted or replaced passage disappears from the list. An unmatched bare
code never offers approximate results. `/ask` never cites suggestions.

## Provision

Use a dedicated, noncommercial project and empty data stores. Connect Neon
(`DATABASE_URL_UNPOOLED`), Upstash Redis (`REDIS_URL`, TLS, no eviction) and
Upstash QStash (`QSTASH_URL`, `QSTASH_TOKEN`) to production only. Use the same
region as the function. Enable system environment variables. Check current
quotas and disable automatic plan upgrades. Do not attach a shared queue or
point this at a Compose database.

Add the following as sensitive production variables, not build arguments:

- `GANJEH_MASTER_KEY`: URL-safe base64 of 32 random bytes. Back it up outside
  the project and apart from database snapshots. Keep it across deployments.
- `GANJEH_PILOT_CONTROL`, `CRON_SECRET`, `GANJEH_TELEGRAM_WEBHOOK_SECRET`:
  independent random URL-safe strings, at least 32 characters each. Only the
  clock secret is forwarded to QStash, with the authorization header redacted.
- `GANJEH_PILOT_INVITE`: a random private invitation, at least 16 characters.
- `GANJEH_PILOT_USERNAME`: the expected bot username without `@`, identical
  on both services. Add `GANJEH_TELEGRAM_TOKEN` and `GANJEH_BALE_TOKEN` only
  after stopping all other bot consumers. Use new tokens if any were disclosed.

## Deploy

From a clean checkout, stage just the worker and its dependencies outside the
repository. `uv export` reads the lock; it doesn't install the workspace.

```sh
stage=$(mktemp -d)
for package in core bot worker; do
  git archive "HEAD:$package/src" | tar -x -C "$stage"
done
cp deploy/vercel/app.py deploy/vercel/prepare_model.py deploy/vercel/vercel.json "$stage/"
printf '3.12\n' > "$stage/.python-version"
uv export --offline --frozen --package ganjeh-worker --no-dev --no-emit-workspace \
  --output-file "$stage/requirements.txt"
```

For keyword search, deploy this directory without a model build flag. For
semantic search, replace the dependency list and try a protected preview first:

```sh
uv export --offline --frozen --package ganjeh-worker --package ganjeh-core \
  --extra local-embeddings --no-dev --no-emit-workspace \
  --output-file "$stage/requirements.txt"
cd "$stage"
vercel deploy --project "$PILOT_PROJECT" --build-env GANJEH_PILOT_MODEL=e5-small-qint8 \
  --env GANJEH_PILOT_PROBE=1
vercel curl /healthz --deployment "$PREVIEW_URL"
```

Set `PREVIEW_URL` to the URL from the preceding deployment. Only a preview
started with the probe flag reports `model: ready` after ranking synthetic
notes at startup. Do not pass production credentials to a preview. Deploy the
same staged files with `--prod` and the same build flag, without the probe
flag. To remove the model, deploy the keyword build from a fresh stage.
Neither switch needs a database migration.

On first deployment and after a configuration or schema change, POST to
`/internal/activate` on the stable project `.vercel.app` domain using
`Authorization: Bearer <control secret>`
over HTTPS. Never put secrets in a URL or log the request. Activation checks
bot names and existing webhooks before running migrations, setting the clock
and registering Telegram. It rejects unrelated webhooks. With no bot tokens
it prepares storage only. Code-only deployments retain approval. Redis stores
an HMAC of the approved configuration and migration head, not the credentials.
The deployment-specific hostname and preview environments cannot process updates.

`GET /healthz` is liveness, not proof of delivery. For an operator check, GET
`/internal/status` with the control header on the same stable domain. A 503 can
indicate that activation is needed. `recent_tick` means this configuration
finished a scheduled or manual poll in the past six minutes. A busy worker yields
202 and does not reset that timer. On the model build, `semantic` reports
whether the function ranked the synthetic travel note first, without opening
any user archive. It can be false while the model is busy. None of these
checks proves a user received a reply.

Check a synthetic save and search separately on each platform. Confirm a note
is still searchable after a redeploy and absent from the other account. Then
remove the test archives. An ordinary update retry is deduplicated for 24 hours;
a crash between committing a save and acknowledging a job can still replay it.
A failed reply is not proof the save failed. Check `/recent` before resending.

To retire the pilot, stop the schedules, remove the Telegram webhook via the
official bot API, revoke the tokens and disable the project. Handle exports,
database retention and backups separately. Do not run desktop polling at the
same time as the hosted bots.
