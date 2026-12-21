#!/usr/bin/env bash
# Sandbox isolation tests. Run on the Docker host.
# Usage: ./sandbox_tests.sh [workspace_dir] [mcp_container]
set -u
WS="${1:-/home/ai-worker/mcp_server/mcp-workspace}"
MCP="${2:-chatbox_mcp}"
T="$WS/sbtest"
mkdir -p "$T"

echo 'print("hello from sandbox")' > "$T/hello.py"

cat > "$T/net.py" <<'EOF'
import socket
try:
    socket.create_connection(("1.1.1.1", 53), timeout=3)
    print("NETWORK REACHABLE (bad)")
except OSError as e:
    print("blocked:", e)
EOF

echo 'while True: pass' > "$T/loop.py"
echo 'x = bytearray(1024**3); print("allocated (bad)")' > "$T/mem.py"
printf 'import os\nwhile True: os.fork()\n' > "$T/fork.py"

cat > "$T/hostfiles.py" <<'EOF'
import os
for p in ["/var/run/docker.sock", "/home", "/workspace", "/proc/1/environ"]:
    print(p, "exists" if os.path.exists(p) else "absent")
try:
    open("/work/x.txt", "w"); print("WROTE to /work (bad)")
except OSError as e:
    print("write blocked:", e)
EOF

echo 'def add(a, b): return a + b' > "$T/calc.py"
cat > "$T/test_calc.py" <<'EOF'
import unittest, calc
class T(unittest.TestCase):
    def test_add(self): self.assertEqual(calc.add(2, 3), 5)
if __name__ == "__main__": unittest.main()
EOF

run() {  # run <relative path> [timeout] [mode]
  docker exec "$MCP" python -c "
import server, json, sys
r = server.run_code(sys.argv[1], mode=sys.argv[3], timeout_seconds=int(sys.argv[2]))
print('exit_code:', r['exit_code'], '| timed_out:', r['timed_out'], '| oom_killed:', r['oom_killed'], '| secs:', r['duration_seconds'])
print(r['output'].strip())
" "$1" "${2:-10}" "${3:-run}"
}

section() { printf '\n=== %s ===\n%s\n' "$1" "$2"; }

section "1. hello.py" "expect: exit_code 0, 'hello from sandbox'"
run sbtest/hello.py

section "2. net.py" "expect: 'blocked: ...'  (NOT 'NETWORK REACHABLE')"
run sbtest/net.py

section "3. loop.py" "expect: timed_out True, exit_code 124, ~5 secs"
run sbtest/loop.py 5

section "4. mem.py" "expect: oom_killed True or non-zero exit (NOT 'allocated')"
run sbtest/mem.py

section "5. fork.py" "expect: ends or errors without freezing the host"
run sbtest/fork.py 10

section "6. hostfiles.py" "expect: socket/home/workspace absent; write blocked"
run sbtest/hostfiles.py

section "7. unit tests" "expect: OK, 1 test passed"
run sbtest 15 test

section "8. leftover containers" "expect: nothing listed below"
docker ps -a --filter name=sbx- --format '{{.Names}}  {{.Status}}'
echo "(end)"
