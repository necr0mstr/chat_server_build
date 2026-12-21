# 03 — gVisor (runsc) as the sandbox runtime

Goal: code the model runs in the sandbox gets a user-space kernel (gVisor's Sentry) between it and the host kernel.

This is a host-level install. It applies only to containers that request the `runsc` runtime. The llama container stays on `runc`.

## Status

| Item | Status |
|---|---|
| `runsc` installed (`20261221.0`) | Done |
| `containerd-shim-runsc-v1` present at `/usr/bin/containerd-shim-runsc-v1` | Done |
| `runsc` registered in `/etc/docker/daemon.json` | Done |
| NVIDIA runtime preserved in `daemon.json` | Done, confirmed by diff |
| Docker restarted; `runsc` runs containers | Done |
| Kernel check: sandbox reports `4.19.0-gvisor`, host reports `6.8.0-155-generic` | Done |
| Runner set to `SANDBOX_RUNTIME=runsc` and recreated | Done |
| Isolation suite (`sandbox_tests.sh`) under `runsc` | Pending |
| Timing comparison `runc` vs `runsc` | Pending |

## Backup

Before any change to `daemon.json`:

```bash
sudo cp /etc/docker/daemon.json /etc/docker/daemon.json.bak
```

The backup is the pre-gVisor config. It contains the NVIDIA runtime entry.

## Step 1 — Install

Installed from gVisor's apt repository:

```bash
sudo apt-get update && sudo apt-get install -y runsc
runsc --version
which containerd-shim-runsc-v1
```

Notes:
- `containerd-shim-runsc-v1` was present on this host. Check for it with `which` rather than trying to install a separate package by that name. Installing `runsc` by itself did not fail the way a missing shim would; `apt-get install containerd-shim-runsc-v1` returned `Unable to locate package`, so do not rely on that package name.
- `runsc --version` prints a version. The shim does not accept `--version`, which is normal.
- apt's `No VM guests are running outdated hypervisor (qemu) binaries` line is a `needrestart` notice, not an error.

## Step 2 — Register with Docker

```bash
sudo runsc install
python3 -m json.tool /etc/docker/daemon.json >/dev/null && echo "JSON OK"
sudo cat /etc/docker/daemon.json
```

Expected `daemon.json` on this host:

```json
{
    "runtimes": {
        "nvidia": {
            "args": [],
            "path": "nvidia-container-runtime"
        },
        "runsc": {
            "path": "/usr/bin/runsc"
        }
    }
}
```

`runsc install` adds the `runsc` entry with the default platform and leaves the NVIDIA entry alone. It can be rerun safely; the second run rewrites the same entry.

If `diff` against the backup shows the NVIDIA entry changed or removed, restore the backup and stop:

```bash
sudo cp /etc/docker/daemon.json.bak /etc/docker/daemon.json
```

## Step 3 — Restart and confirm

Restarting Docker briefly restarts running containers, including llama and the MCP server.

```bash
sudo systemctl restart docker
docker info --format '{{json .Runtimes}}'
docker run --rm --runtime=runsc hello-world
docker run --rm --runtime=runsc python:3.12-slim python -c "import os; print(os.uname().release)"
uname -r
docker ps --format '{{.Names}} {{.Status}}'
```

Expected:
- `runsc` appears in the runtimes list.
- The Python container reports a gVisor kernel (`4.19.0-gvisor` on this host). The host reports its own kernel (`6.8.0-155-generic`). A matching release means gVisor is not in use.
- llama and the MCP server are back up.

The first `hello-world` run pulls the image; that is expected.

## Step 4 — Runner

In `~/chat_server_build/mcp_tools/runner/compose.yml`, the setting is in list form:

```yaml
    environment:
      - SANDBOX_RUNTIME=runsc
```

Keep the value free of trailing spaces. Earlier, a stray space caused a failure.

```bash
cd ~/chat_server_build/mcp_tools/runner
docker compose up -d --force-recreate
docker exec sandbox-runner printenv SANDBOX_RUNTIME    # must print runsc
```

## Step 5 — Isolation tests (pending)

Run `sandbox_tests.sh` with the runner set to `runsc`. All eight tests must still pass:

- Network blocked (`net.py`): fails to connect.
- Docker socket absent (`hostfiles.py`): not present in the sandbox.
- Memory limit (`mem.py`): OOM-killed. gVisor's memory accounting can differ, so note the result.
- Fork bomb (`fork.py`): stops at the PID limit.

Paste the results into this file when they're in.

## Step 6 — Timing (pending)

Run the same workloads under `runc` and `runsc` and record the difference. Measure:
- A test suite run.
- 100 short `run_code` calls, which measures per-container startup.

To switch the runner between them, change `SANDBOX_RUNTIME` and recreate the runner.

## Problems we hit and how they were fixed

**1. `E: Unable to locate package containerd-shim-runsc-v1`**
Cause: that package name isn't in the apt repository used here. The shim was already installed at `/usr/bin/containerd-shim-runsc-v1`.
Fix: check with `which containerd-shim-runsc-v1` and install only `runsc`. Don't rely on the separate package name.

**2. `containerd-shim-runsc-v1 --version` printed `flag provided but not defined: -version`.**
Cause: the shim doesn't accept `--version`. This is normal.
Fix: confirm the package with `dpkg -l | grep runsc`, which showed `runsc 20261221.0`.

**3. `No VM guests are running outdated hypervisor (qemu) binaries on this host.`**
Cause: a `needrestart` message from apt about the host's QEMU processes. Not an error.
Fix: none needed.

**4. `runsc install` printed `Clobber is set. Overwriting runtime runsc not found: adding`.**
Cause: the wording is confusing. It means the `runsc` entry didn't exist and is being added. Running `runsc install` again rewrites the same entry.
Fix: none needed. Verify with `diff` against the backup.

**5. Possible NVIDIA entry loss.**
Check: `sudo diff /etc/docker/daemon.json.bak /etc/docker/daemon.json` showed only the `runsc` addition. The NVIDIA entry was intact.
Fix if it ever happens: restore the backup and stop.

**6. `hello-world` pulled an image on first run.**
Cause: the image wasn't cached locally. Expected behavior, not an error.

**7. Kernel check.**
The sandbox reported `4.19.0-gvisor` while the host reported `6.8.0-155-generic`. That difference confirms gVisor is handling the container's kernel calls.

**8. Runner setting in list form.**
Cause: the runner's `compose.yml` uses list syntax, `- SANDBOX_RUNTIME=runc`. The first edit attempt assumed the key-value form.
Fix: change the line to `- SANDBOX_RUNTIME=runsc` with `sed` against the list line, then recreate the runner and confirm with `printenv`.

## Rollback

1. Set `- SANDBOX_RUNTIME=runc` in the runner's `compose.yml` and recreate the runner.
2. Optionally restore `daemon.json.bak` and restart Docker. Keeping the `runsc` entry is harmless as long as nothing requests it.

## Notes

- The 256 MB memory cap and 128-PID limit apply under gVisor too. gVisor's own processes use extra memory, so raise the cap only if a real test fails.
- `read_only: true` and the tmpfs mounts still apply.
- Keep llama and the MCP server on `runc`; gVisor's GPU support is limited.
