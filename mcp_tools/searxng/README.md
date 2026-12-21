# searxng

Private SearXNG instance for web search. The MCP server calls it at `http://searxng:8080`.

## Files
- `compose.yml`: the `searxng` service, container name `searxng`
- `settings.yml`: instance configuration. `json` must stay in `search.formats`, because the
  MCP server requests JSON results.
- `.env`: holds `SEARXNG_SECRET`. Keep it private, and don't commit it.

## Network
- `ai-tools` (external). No ports are published, so only containers on `ai-tools` can reach it.

## Commands
```bash
cd ~/chat_server_build/mcp_tools/searxng
docker compose up -d
docker compose logs -f
docker compose pull && docker compose up -d     # update to the latest image
```

## Checks
```bash
docker exec chatbox_mcp python -c "import urllib.request,json; r=json.loads(urllib.request.urlopen('http://searxng:8080/search?q=test&format=json').read()); print(len(r['results']), 'results')"
```

It should print a number of results. HTTP 403 usually means `json` was removed from `search.formats`.

## Notes
- Changing `SEARXNG_SECRET` only invalidates existing sessions. It is safe to rotate.
- Only one container may answer to `searxng` on `ai-tools`. Remove any old copies.

## Create new secret
- `echo "SEARXNG_SECRET=$(openssl rand -hex 32)" > .env`
- `chmod 600 .env`
