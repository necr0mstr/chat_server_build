#!/usr/bin/env bash
# Quick start for the full chat stack. Run from anywhere; it always works from its own folder.
#
# Usage:
#   ./start.sh                   start everything; rebuild only what changed
#   ./start.sh --rebuild-sandbox rebuild the sandbox image (sandbox-python:libs) first
#   ./start.sh --rebuild-model   rebuild the model image (slow: compiles llama.cpp)
#   ./start.sh --check           run the health checks only, change nothing
#
# Start order: SearXNG, sandbox runner, MCP tools server, model server.
set -euo pipefail

BASE="$(cd "$(dirname "$0")" && pwd)"
cd "$BASE"

REBUILD_SANDBOX=0
REBUILD_MODEL=0
CHECK_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --rebuild-sandbox) REBUILD_SANDBOX=1 ;;
    --rebuild-model)   REBUILD_MODEL=1 ;;
    --check)           CHECK_ONLY=1 ;;
    -h|--help)         sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

FAILED=0
say() { printf '\n==> %s\n' "$*"; }
die() { echo "ERROR: $*" >&2; exit 1; }

# Retry a check for up to ~30 seconds, because containers take a moment to come up.
wait_for() {
  local desc="$1"; shift
  for _ in $(seq 1 15); do
    if "$@" >/dev/null 2>&1; then
      echo "  ok    $desc"
      return 0
    fi
    sleep 2
  done
  echo "  FAIL  $desc"
  FAILED=1
}

tokens_match() {
  [ "$(docker exec chatbox_mcp printenv RUNNER_TOKEN | sha256sum)" = \
    "$(docker exec sandbox-runner printenv RUNNER_TOKEN | sha256sum)" ]
}

# ---------------------------------------------------------------------------
say "Checking prerequisites"
command -v docker >/dev/null || die "docker is not installed"
docker info >/dev/null 2>&1 || die "cannot reach the Docker daemon (is it running, and are you in the docker group?)"

for f in \
  searxng/compose.yml searxng/settings.yml searxng/.env \
  mcp_tools/runner/compose.yml mcp_tools/runner/Dockerfile mcp_tools/runner/runner.py mcp_tools/runner/.env \
  mcp_tools/sandbox-pillow/Dockerfile \
  mcp_tools/tools_server/compose.yml mcp_tools/tools_server/Dockerfile mcp_tools/tools_server/server.py mcp_tools/tools_server/.env \
  llama-router-server/compose.yml; do
  [ -f "$f" ] || die "missing $f"
done

# The token must be set and identical in both .env files. Values are compared, never printed.
token_of() { grep -h '^RUNNER_TOKEN=' "$1" | head -n1 | cut -d= -f2-; }
RUNNER_A="$(token_of mcp_tools/runner/.env)"
RUNNER_B="$(token_of mcp_tools/tools_server/.env)"
[ -n "$RUNNER_A" ] || die "RUNNER_TOKEN is empty in mcp_tools/runner/.env"
[ "$RUNNER_A" = "$RUNNER_B" ] || die "RUNNER_TOKEN differs between mcp_tools/runner/.env and mcp_tools/tools_server/.env"
grep -q '^SEARXNG_SECRET=.' searxng/.env || die "SEARXNG_SECRET is empty in searxng/.env"

if [ "$CHECK_ONLY" = 0 ]; then
  # Refuse to start if an old container still holds one of our names.
  for name in chatbox_mcp sandbox-runner searxng llama-chatbox; do
    if docker ps -a --format '{{.Names}}' | grep -qx "$name"; then
      owner="$(docker inspect "$name" --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' 2>/dev/null || true)"
      if [ -n "$owner" ] && [[ "$owner" != "$BASE"* ]]; then
        die "container '$name' belongs to another project ($owner). Stop it first: docker rm -f $name"
      fi
    fi
  done
fi

if [ "$CHECK_ONLY" = 1 ]; then
  say "Health checks"
else
  # ---------------------------------------------------------------------------
  say "Preparing networks and images"
  docker network inspect ai-tools >/dev/null 2>&1 || docker network create ai-tools >/dev/null

  if [ "$REBUILD_SANDBOX" = 1 ] || ! docker image inspect sandbox-python:libs >/dev/null 2>&1; then
    docker build -t sandbox-python:libs mcp_tools/sandbox-pillow
  else
    echo "  sandbox-python:libs already exists (use --rebuild-sandbox to rebuild)"
  fi

  if [ "$REBUILD_MODEL" = 0 ] && ! docker image inspect llama-router:latest >/dev/null 2>&1; then
    die "llama-router:latest image not found. Run ./start.sh --rebuild-model once."
  fi

  # ---------------------------------------------------------------------------
  say "Starting SearXNG"
  (cd searxng && docker compose up -d)

  say "Starting sandbox runner (creates runner_ctl)"
  (cd mcp_tools/runner && docker compose up -d --build)

  say "Starting MCP tools server"
  (cd mcp_tools/tools_server && docker compose up -d --build)

  say "Starting model server"
  if [ "$REBUILD_MODEL" = 1 ]; then
    (cd llama-router-server && docker compose up -d --build)
  else
    (cd llama-router-server && docker compose up -d)
  fi

  say "Waiting for containers to settle"
  sleep 5
  say "Health checks"
fi

wait_for "sandbox runner answers" \
  docker exec chatbox_mcp python -c "import urllib.request; urllib.request.urlopen('http://sandbox-runner:8080/healthz', timeout=5)"
wait_for "tokens match (MCP and runner)" tokens_match
wait_for "MCP server has run_code and delete_between" \
  docker exec chatbox_mcp sh -c "grep -q 'def run_code' /app/server.py && grep -q 'def delete_between' /app/server.py"
wait_for "SearXNG answers JSON search" \
  docker exec chatbox_mcp python -c "import urllib.request,json; json.loads(urllib.request.urlopen('http://searxng:8080/search?q=test&format=json', timeout=10).read())"
wait_for "model server resolves the MCP server" \
  docker exec llama-chatbox getent hosts llama-mcp-native
wait_for "sandbox image has Pillow" \
  docker run --rm --entrypoint python sandbox-python:libs -c "import PIL"

echo
if [ "$FAILED" = 0 ]; then
  echo "All checks passed. Model UI: http://100.104.129.101:8080"
else
  echo "Some checks failed. See the logs with: docker logs --tail 30 <container>"
  exit 1
fi
