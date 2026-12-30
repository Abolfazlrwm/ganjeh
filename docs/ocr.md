# Persian OCR

Opt in on the deployment host. Append `ocr` to `COMPOSE_PROFILES` and set
`GANJEH_OCR_BASE_URL=http://ocr:8080`. Rebuild the worker and the OCR image.
Do not publish the OCR port: this service is for the worker on an internal
Compose network. Keep the URL unset to disable recognition. Never point it at
an untrusted server. It receives entire uploaded files, not just thumbnails.

The worker sends JPEG/PNG photos and uploaded PDFs with **no** text layer.
It skips PDFs with any extractable text, mixed documents, encrypted PDFs and
PDF links. Tesseract uses Persian language data, not a handwriting model.
The worker can still send recognized text to an embedding or language endpoint
if configured. The service processes one request at a time. Rendered PDF pages
use temporary memory-backed storage. Input is limited to 20 MiB. Recognition
has a 40-second budget and returns at most six pages and 30,000 characters.
The bot flags truncated results. If a photo cannot be read it saves only a
non-empty caption, not a blank note. Check numbers against the original image.

## Comparison protocol

Run **Compare Persian OCR** in Actions. The evaluation image uses Pango to draw
six synthetic Persian notes as PNG and PDF. Recognition of PDFs uses the same
page rasterizer as the service. These are clean text fixtures, not real phone
screenshots, photos, handwriting or a general accuracy estimate.

Compare automatic layout (PSM 3) and one text block (PSM 6). Both use `fas`
with one OpenMP thread. Normalize NFKC, Arabic yeh and kaf, and whitespace on
both sides; retain digits and punctuation. Character error rate is total edit
distance divided by reference characters. Count all examples, including blank
outputs. Measure subprocess CPU time, including PDF rendering but not fixture
generation. Prefer the lower combined edit count; break ties with CPU time.

## Recorded run

[Actions run 52815745875](https://github.com/Abolfazlrwm/ganjeh/actions/runs/52815745875)
used Tesseract 5.5.0 on the six synthetic notes above. [Unmodified report](../eval/results/ocr-tesseract-fas.json).
These are edit counts divided by the number of reference characters, not a
percentage of documents recognized correctly. CPU times cover all six inputs.

| Layout | PNG errors | PNG CPU (s) | PDF errors | PDF CPU (s) |
|---|---:|---:|---:|---:|
| Automatic (3) | 36/243 | 0.154563 | 100/243 | 1.004408 |
| Single block (6) | 36/243 | 0.148799 | 127/243 | 0.853221 |

Use automatic layout. It made fewer errors overall at higher CPU cost.
PDF error counts are high even on clean text. Use OCR as a search aid, not
as an authoritative transcript or a source of transaction amounts.
