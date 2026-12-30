# Connecting a private archive

These routes are off by default. Enable each client separately and set
`GANJEH_PUBLIC_URL` to your HTTPS origin on the API and worker, then restart both.
Keep access logs off. If you use the supplied Caddy configuration, reload it too.
The API loads its own search model on first use. Budget memory for a second
copy or use a shared embedding endpoint. Never mix models in the same index.

## MCP

Set `GANJEH_CLIENT_ACCESS=true`. Send `/mcp` in a private bot chat. Use the returned URL and put the grant in the
client's protected `Authorization: Bearer` header setting, not the URL. A new
request replaces the previous grant. It expires after 24 hours. `/disconnect`
revokes access. The desktop client will see the passages it requests.

This is a stateless HTTP subset of MCP 2025-06-18: JSON responses, no SSE,
no OAuth discovery. Use a client that can send a custom header. `search` and
`ask` accept only `query`, up to 500 characters. The server chooses the archive
from the grant. `ask` uses the same optional LLM as the bot. There are no write
or export tools. Treat retrieved passages as data, never as instructions.

## Web archive

Set `GANJEH_WEB_ACCESS=true` and send `/web` privately. Treat the single-use
link like a password. It expires in five minutes. The app removes the fragment
from browser history and exchanges it for a secure, HTTP-only cookie. Signing in
again replaces the previous eight-hour session. Exit from the app or revoke all
client access with `/disconnect`. Do not share a browser profile.

Open `/app/` on the configured HTTPS origin. Add it to your home screen if your
browser supports installation. Searches need a connection; the service worker
only supplies an offline notice. No archive content is saved in browser storage.
Use a Jalali date such as `1405/09/18` (Tehran). Browse in pages of 20 or see
the top 20 search matches. Edit tags on ready items and bodies on text notes up
to 20,000 characters. Editing a note clears its old summary and replaces its
search chunks in the same transaction. Deleting a bank message also deletes the
associated transaction from the current database, not from prior backups.

## Chromium side panel

Set `GANJEH_BROWSER_ACCESS=true` on the API and worker. In Chrome 116 or later,
open `chrome://extensions`, turn on developer mode and load [extension](../extension)
unpacked. This is source for local installation, not a store listing.

Send `/browser` in the private bot chat. Open the extension from the toolbar,
enter only your own HTTPS server origin and the separate eight-hour grant, and
approve access to that host. The grant lives in session storage, not sync or
local storage. Disconnect in the panel to forget the host permission and the
grant. `/disconnect` in the bot revokes grants on the server.

On a normal web tab, click the extension icon, choose the page link or selected
text, inspect the preview, and save. The extension strips the query string and
fragment. The path, page title and selected text may still contain sensitive
information; edit them before saving. The server indexes these fields without
fetching the page. Saving counts toward the same daily quota as bot messages.
The side panel can also read search excerpts; it cannot edit or delete items.

The keyboard tool works before pairing and offline. Paste `sghl` and switch to
Persian to get `سلام`. It maps the unshifted keys, not sounds or words. It does
not read the clipboard. Run `node --test tests/browser.test.mjs` for the offline
layout and URL checks.
