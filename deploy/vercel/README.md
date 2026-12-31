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
- Keyword search includes Persian normalization and Finglish. There is no model
  download, remote LLM, transcription, OCR, or paired client access. Links can
  contact external sites. Daily budgets per account are 50 saves, 5 link fetches
  and 20 `/ask` requests. The download limit is 5 MiB.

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
cp deploy/vercel/app.py deploy/vercel/vercel.json "$stage/"
printf '3.12\n' > "$stage/.python-version"
uv export --frozen --package ganjeh-worker --no-dev --no-emit-workspace \
  --output-file "$stage/requirements.txt"
cd "$stage"
vercel deploy --project "$PILOT_PROJECT" --prod
```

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
202 and does not reset that timer. Neither status proves a user received a reply.

Check a synthetic save and search separately on each platform. Confirm a note
is still searchable after a redeploy and absent from the other account. Then
remove the test archives. An ordinary update retry is deduplicated for 24 hours;
a crash between committing a save and acknowledging a job can still replay it.
A failed reply is not proof the save failed. Check `/recent` before resending.

To retire the pilot, stop the schedules, remove the Telegram webhook via the
official bot API, revoke the tokens and disable the project. Handle exports,
database retention and backups separately. Do not run desktop polling at the
same time as the hosted bots.
