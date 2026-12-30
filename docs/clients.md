# Connecting a private archive

These routes are off by default. Set `GANJEH_CLIENT_ACCESS=true` and
`GANJEH_PUBLIC_URL` to your HTTPS origin on the API and worker, then restart both.
Keep access logs off. If you use the supplied Caddy configuration, reload it too.
The API loads its own search model on first use. Budget memory for a second
copy or use a shared embedding endpoint. Never mix models in the same index.

## MCP

Send `/mcp` in a private bot chat. Use the returned URL and put the grant in the
client's protected `Authorization: Bearer` header setting, not the URL. A new
request replaces the previous grant. It expires after 24 hours. `/disconnect`
revokes access. The desktop client will see the passages it requests.

This is a stateless HTTP subset of MCP 2025-06-18: JSON responses, no SSE,
no OAuth discovery. Use a client that can send a custom header. `search` and
`ask` accept only `query`, up to 500 characters. The server chooses the archive
from the grant. `ask` uses the same optional LLM as the bot. There are no write
or export tools. Treat retrieved passages as data, never as instructions.
