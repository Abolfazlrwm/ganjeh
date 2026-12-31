# 0007 — E5 base for new installations, E5 small for existing indexes

Accepted 2026-12-30. Revises the 2026-12-08 choice of E5 small.

Use `intfloat/multilingual-e5-base` in the installation example. Keep the
vector weight at 5 and the similarity margin at 0.03. The [comparison](../../eval/README.md)
uses synthetic Persian notes, not customer traffic. Only the development
partition and the resource limits informed the choice. E5 small needed less
memory but missed the development MRR window. BGE-M3 exceeded the memory budget.

Keep the settings fallback at `intfloat/multilingual-e5-small` for installations
that never set a model name. E5 small and base produce 384 and 768 dimensions.
Changing a default in code would make existing vectors unusable on upgrade.
Prefer small or an external embedding endpoint on a constrained host. The
in-memory benchmark does not include the database or a second client process.

## Changing models

Set the same model on every reader and writer. Pause intake, stop the worker and
API, back up the database and protect its key separately. With PostgreSQL and
Redis available, update the environment, then run:

```sh
docker compose run --rm worker ganjeh-worker reindex
```

This loads the model on the deployment host. Reindexing commits per user, not
per deployment. Only resume traffic after the full run succeeds. On interruption,
rerun to completion; rolling back also requires reindexing with the old model.
Do not compare vectors from different models even if their dimensions match.

## Weak vector fallbacks

Leave `GANJEH_HYBRID_FALLBACK_MIN_COSINE` unset to preserve existing rankings.
The relative margin cannot reject a weak first result. With an explicit floor,
hybrid search returns no items when BM25 found nothing and the best cosine is
strictly below that floor. Any keyword hit bypasses this check, even an
irrelevant one. Keyword-only and vector-only modes are unchanged.

The [single-author synthetic notebooks](../../eval/README.md#what-changed-on-the-test-notebook)
support trying `0.81` with the pinned E5 base revision, not enabling it by default.
The cutoff hid a real match in the test notebook. Calibrate again for a different
model or archive. Set the same value on the worker and API, then restart both.
To revert, unset it and restart. Neither change requires reindexing or avoids
the cost of embedding a query.
