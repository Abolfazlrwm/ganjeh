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
