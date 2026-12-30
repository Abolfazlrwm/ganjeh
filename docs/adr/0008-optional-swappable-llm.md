# 0008 — Keep language generation optional

Accepted 2026-12-08. Updated for paired clients.

`GANJEH_LLM_PROVIDER=none` is the default. Summaries can use sentences from
the original, tags use rules, and `/ask` returns numbered passages. This does
not disable embeddings, speech recognition, OCR or link retrieval.

An operator can opt into an OpenAI-compatible chat endpoint such as a local
Ollama instance. During ingestion the service may receive text for summaries
and additional tags. Direct bank SMS tagging uses rules. During `/ask` the
service receives the question and retrieved passages, which can include
financial notes. The MCP `ask` tool uses the same path.

Keep only citations that refer to supplied passages. If a provider fails or
offers an answer without a valid citation, show excerpts instead. If the model
reports that it has no answer, do not present a fabricated source. A citation
number in range does not establish that the passage supports the claim.
