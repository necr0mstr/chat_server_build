# mcp_tools/runner

The sandbox runner. It is the only container with access to the Docker socket. It
receives code from the MCP server and runs it in a new, throwaway container for each call.

## Files
- `compose.yml`: the `sandbox-runner` service, container name `sandbox-runner`
- `Dockerfile`: builds the runner image (`runner.py` only)
- `runner.py`: the HTTP service (`/run`, `/healthz`)
- `.env`: holds `RUNNER_TOKEN`. Must match `mcp_tools/tools_server/.env`.

Related folder: `mcp_tools/sandbox-pillow/Dockerfile` builds the sandbox image
`sandbox-python:libs`. The runner starts every sandbox from that image.

## Network
- `runner_ctl` (internal, named explicitly so `tools_server` can join it). It has no
  route off the host. Only `sandbox-runner` and `chatbox_mcp` belong on it.

## Commands
```bash
cd ~/chat_server_build/mcp_tools/runner
docker compose up -d --build     # build the runner and start it

# sandbox image (only when its packages change)
docker build -t sandbox-python:libs ~/chat_server_build/mcp_tools/sandbox-pillow
```

Rebuilding the sandbox image does not require restarting the runner. Each new `run_code`
call starts from whatever the tag points to.

## Checks
```bash
docker logs --tail 20 sandbox-runner
docker exec sandbox-runner printenv SANDBOX_PYTHON_IMAGE    # sandbox-python:libs
docker exec sandbox-runner printenv RUNNER_TOKEN | sha256sum
docker network inspect runner_ctl --format '{{range .Containers}}{{.Name}} {{end}}'
```

The token hash must match the MCP server's. The network must list both containers.

## Notes
- `SANDBOX_RUNTIME=runc`. Install gVisor later and switch to `runsc` for stronger isolation.
- Start this stack before `tools_server`.

## Create new secret - This secret should be copied to the tools_server/ directory
## It is used by both the Runner and the MCP server
- `echo "RUNNER_TOKEN=$(openssl rand -hex 32)" > .env`     # overwrites .env; move any other entries back in
- `chmod 600 .env`
