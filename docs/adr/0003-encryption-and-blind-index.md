# 0003 — Content encrypted at rest; BM25 over a blind index

- Status: accepted
- Date: 2026-12-08

## Context
People save passwords, bank SMS, medical notes. A leaked database dump or
backup must not expose them. But the product is search, and PostgreSQL full-text
search (`tsvector`) needs plaintext words — and has no Persian configuration anyway.

## Decision
- Envelope encryption: a random 256-bit data key per user, stored only wrapped
  by the deployment master key (AES-256-GCM). Every content column (`*_ct`) is
  AES-GCM encrypted with associated data `user_id:field`, so ciphertexts cannot be
  moved between users or columns.
- Search terms are stored as keyed 64-bit HMACs (HKDF-derived from the user's
  data key) in `chunk_terms(user_id, term, tf)`. BM25 is computed in SQL over these
  hashes; the in-memory reference implementation must produce identical scores
  (integration test).
- Transactions are encrypted too; `/spent` decrypts one month and sums in Python.
- Queue payloads in Redis are encrypted with a key derived from the master key.
- `/delete_all` removes the user's row, wrapped key and dependent rows from the live
  PostgreSQL database. A snapshot made before deletion can still contain the wrapped
  key and can be decrypted with the deployment master key. Operators must define a
  backup retention period and avoid reintroducing deleted data when restoring.

## What this does not protect against
- An attacker with the database **and** the master key (e.g. full server compromise).
  The worker must decrypt to process content; this is encryption at rest, not
  end-to-end encryption.
- Blind-index leakage: term frequencies and co-occurrence per user are visible as
  hashes; with enough auxiliary knowledge some frequent terms could be guessed.
- Embedding vectors are stored in plaintext (pgvector needs them); text can be
  partially reconstructed from embeddings by a determined attacker. Deployments that
  care can set `GANJEH_EMBEDDING_PROVIDER=none` (keyword search only).
- Timestamps, item kinds and sizes are visible.

## Consequences
No `tsvector`, no trigram index, no SQL `LIKE` over content — every search feature
must work through the tokenizer and blind index. Losing the master key means losing
all data: the README says so in bold.

## Identifier lookups

A number or Latin code containing a digit can be a lookup on its own. Keep
leading zeros and separators (`-` and `_`), fold case and digit scripts.
A bare lookup returns only whole matches, including an empty list on a miss.
In prose, prefer a single code or a number of at least three digits. Don't
pick one of several numbers. Keep semantic candidates for contextual queries.

The existing index splits a code such as `XY-0042`. Fetch candidates for an
indexed component under the same account, tag and day filters as BM25. Check
the whole reference in the application, never with plaintext SQL. Verification
precedes the top-50 cutoff and can scan many candidates for a common component.
Rank verified items first and cite the matching chunk, then use RRF within
each group. Its score alone no longer determines order. No reindex is needed.
