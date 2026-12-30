# 0002 — How the author's existing projects are reused

- Status: accepted
- Date: 2026-12-08

| Project | License | How Ganjeh uses it | Why |
|---|---|---|---|
| bank-sms-ir | MIT | Pinned [v0.3.2 release wheel](https://github.com/Abolfazlrwm/bank-sms-ir/releases/tag/v0.3.2) | The lockfile records the distribution hash. Image builds do not need a Git checkout of the parser. |
| sokhan | PolyForm Noncommercial | Separate service over its OpenAI-compatible `/v1/audio/transcriptions` | Copying its code into an MIT project is not allowed by its license; an HTTP boundary also lets any Whisper-compatible server replace it |
| docubot | MIT | Algorithms copied with attribution: Reciprocal Rank Fusion and the provider pattern for embeddings/LLM | docubot is Django; Ganjeh is async SQLAlchemy, so the code cannot be imported, only adapted |
| rategate | Apache-2.0 | Token-bucket Lua script ported (attributed in `ratelimit.py`) | rategate is Go; the atomic Redis script is the reusable part |
| persianeval | Apache-2.0 | Dev dependency: bootstrap confidence intervals and the paired permutation test; benchmark rows use its `{id, prompt, expected, metadata}` sample schema | persianeval evaluates LLM generations, not retrieval, so Recall@k/MRR are computed in `eval/` |
| nexusagent, flowforge | — | Not used in v0.1 | `/ask` is a single grounded completion; a tool loop or workflow engine adds moving parts without benefit yet. Revisit for multi-step agents (roadmap) |
| stacksmith | — | Conventions only (ADRs, compose profiles, release hygiene) | Its blue-green tooling targets docubot specifically |

## Consequences
Self-hosters who enable Sokhan for a commercial purpose need Sokhan's commercial
license; Ganjeh itself stays MIT. This is stated in the README.
