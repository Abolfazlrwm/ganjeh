# Roadmap

## Before a live trial

- [Public bot trial](https://github.com/Abolfazlrwm/ganjeh/issues/16): choose a
  persistent host and retention period. Test reachability, quotas, synthetic
  uploads, two isolated accounts, reminder delivery, export and deletion on that
  host. The [public page](https://abolfazlrwm.github.io/ganjeh/) only shows
  precomputed keyword searches. There is no verified live bot link.
- Collect a separate, independently written set of synthetic notes and queries.
  Freeze relevance labels before scoring. Keep no-match queries and failures.
  [Current evaluation and limits](eval/README.md).
- Check web installation on a phone and the unpacked side panel in a real browser.
  Measure OCR on more fonts, mobile screenshots and scanned pages before making
  claims beyond the [clean synthetic fixtures](docs/ocr.md).
- [More banks](https://github.com/Abolfazlrwm/ganjeh/issues/2): contribute
  anonymized message formats upstream. Never attach a customer's SMS or export.

## Available on main

- [E5 and BGE-M3 comparison](eval/README.md) and an [index migration guide](docs/adr/0007-embedding-model.md).
- Confirmation buttons for archive deletion, recurring reminders and one-time snooze.
- Opt-in [web, browser and MCP clients](docs/clients.md) and [Persian OCR](docs/ocr.md).

## Later

Consider opt-in account linking across messengers, expense categories, a mobile
client and more adapters. Reading unrelated private conversations or group
messages is not planned. None of these ideas has a release date.
