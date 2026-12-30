# Private desktop trial

Use invented text only. This is not a deployment of the worker or a public bot.
It runs the Telegram and Bale adapters and the same in-memory BM25 index used
by the evaluation. It does not load embeddings, visit links, save files or run
PostgreSQL, Redis, reminders, OCR or an LLM. Results here do not measure production
latency or semantic search quality.

On Windows with Python 3.12+, Tk and the workspace already installed:

```sh
uv run --no-sync python trial/desktop.py
```

Try the two sample buttons before connecting. The local notebook is independent
of both messengers. Save a note, then search for `؟kelid` or a number with a
different digit script. Closing the window discards all the notebooks.

## Test a messenger

1. Create a **new test bot** with [Bale](https://ble.ir/botfather) or
   [Telegram](https://t.me/BotFather). Do not use an existing bot. Polling consumes
   pending updates and can interrupt another poller. An active webhook stops the
   trial; the app never removes it.
2. Paste the test token into the masked field for that messenger only. Connect.
   The app uses the selected messenger's HTTPS API directly. It does not write
   the token to disk. Do not put it in chat, issue reports or screenshots.
3. Copy the invitation from the window into the bot's **private chat**. This
   command admits up to ten accounts until the connection ends. Keep it private.
   Each account has a separate notebook, limited to 50 notes of 800 characters.
4. Save a synthetic note. Try `/search`, `/recent` and `/delete_all` with its
   confirmation button. A second account should not find the first account's note.
5. Stop the connection to discard its notebooks and invalidate the invitation.
   The computer must stay awake and online while polling. If the connection ends,
   reconnect and use the new invitation. Messenger history and clipboard contents
   are not erased. Revoke the dedicated token with BotFather after the trial.
