# mcp_tools/tools_server

The MCP tools server. The model calls it for workspace files, code editing, sandboxed runs,
archive extraction, web search, and loop detection.

## Files
- `compose.yml`: the `llama-mcp-native` service, container name `chatbox_mcp`
- `Dockerfile`: builds `mcp_tools:latest`, with `server_apps/` copied in at build time
- `server_apps/`: the MCP tools package (modular split of the server)
  - `__init__.py`: package entry point — imports all modules and runs the FastMCP server
  - `core.py`: FastMCP instance, constants, and shared configuration
  - `filesystem.py`: file system operations (list, read, write, move, delete)
  - `code_tools.py`: viewing, editing, validation, linting, and outlining Python files
  - `text_utils.py`: stats, transforms, JSON path access, math evaluation, time
  - `network.py`: web search via SearXNG, SSRF-protected page fetching
  - `archive_tools.py`: sandboxed code execution and safe archive extraction
  - `loop_guard.py`: detection, reporting, and enforcement for repeated tool calls
- `.env`: holds `RUNNER_TOKEN`. Must match `mcp_tools/runner/.env`.

## Networks
- `ai-tools` (external): the model reaches the server at `llama-mcp-native:8001`, and
  reaches SearXNG at `searxng:8080`.
- `runner_ctl` (external, created by `mcp_tools/runner`): used only to reach `sandbox-runner`.

## Storage
- Workspace: `/home/ai-worker/ai-workspace` (mounted at `/workspace`)
- Loop reports, edit backups, and extracted archives are kept inside the workspace.

## Commands
```bash
cd ~/chat_server_build/mcp_tools/tools_server
docker compose up -d --build     # rebuild after any change to server_apps/, then restart
docker compose logs -f
```

`server_apps/` is copied into the image, so the image must be rebuilt after each edit.
Do not add a mount for `server_apps/`, because a mount would hide the copy in the image.

## Checks
```bash
docker exec chatbox_mcp grep -c "def delete_between" /app/server_apps/code_tools.py     # 1 means current code
docker exec chatbox_mcp printenv RUNNER_TOKEN | sha256sum               # matches sandbox-runner
docker exec llama-chatbox getent hosts llama-mcp-native                 # one IP, chatbox_mcp's
```

## Tests
```bash
bash sandbox_tests.sh    # isolation tests, run from the host
```

## Notes
- Environment: `MCP_FILES_ROOT`, `SEARXNG_URL`, `RUNNER_URL`, `RUNNER_TOKEN`, optional `LOOP_GUARD=off`.
- The MCP endpoint has no authentication and DNS-rebinding protection is off. Keep the
  container on internal networks only.
- Start `runner` before this stack.