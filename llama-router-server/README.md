# llama-router-server

Runs the model server (`llama-chatbox`) on the GPU. It is the only service here and is
the only container that is not part of the tools stack.

## Files
- `compose.yml`: the `llama-router` service, container name `llama-chatbox`
- `Dockerfile`: builds `llama-server` (CUDA 12.6, compiled for sm_89)

## Network
- `ai-tools` (external). `llama-chatbox` reaches the MCP server at `llama-mcp-native`
  (a network alias set in `mcp_tools/tools_server`). Do not add it to `runner_ctl`.

## Commands
```bash
cd ~/chat_server_build/llama-router-server
docker compose up -d            # start, or apply config changes
docker compose up -d --build    # rebuild the image first (only if the Dockerfile changed)
docker compose logs -f          # follow the log
```

Use `up -d` for routine changes. Avoid `--force-recreate` unless something is stuck:
it reloads the model onto the GPU and drops open chats.

## Checks
```bash
docker exec llama-chatbox getent hosts llama-mcp-native    # should show the chatbox_mcp IP
```

## Notes
- `depends_on` is not used. Start the tools stack first, by hand.
- The web UI is open without authentication (`--allow-unauthenticated-tools`). Keep the
  port bound to the Tailscale address.
