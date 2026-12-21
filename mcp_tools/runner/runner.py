"""Sandbox runner: the only component with Docker access.

Accepts source files and a mode, never images, mounts, or flags. All security
settings are hardcoded below. Listen on an internal-only network.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import docker

TOKEN = os.environ["RUNNER_TOKEN"]
RUNTIME = os.environ.get("SANDBOX_RUNTIME", "runsc")  # set to "" to use default runc
# Must be the SAME path inside this container and on the Docker host, because
# bind-mount sources are resolved by the host's Docker daemon.
JOBS_DIR = os.environ.get("JOBS_DIR", "/srv/sandbox-jobs")
PORT = int(os.environ.get("PORT", "8080"))

MAX_BODY = 2_000_000
MAX_FILES = 100
MAX_TOTAL_BYTES = 1_000_000
MAX_OUT_BYTES = 20_000
MAX_TIMEOUT = 60
MAX_CONCURRENT = 4
LABEL = "sandbox-runner-start"
NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]*(/[A-Za-z0-9_][A-Za-z0-9_.\-]*)*$")

LANGUAGES = {
    "python": {
        "image": os.environ.get("SANDBOX_PYTHON_IMAGE", "python:3.12-slim"),
        "run": lambda entry: ["python", "-B", "-s", entry],
        # Use pytest if the image has it, otherwise fall back to stdlib unittest.
        "test": lambda entry: [
            "sh", "-c",
            "if python -c 'import pytest' 2>/dev/null; then "
            "exec python -B -s -m pytest -q -p no:cacheprovider --maxfail=20; "
            "else exec python -B -s -m unittest discover -v; fi",
        ],
    },
}

client = docker.from_env()
slots = threading.BoundedSemaphore(MAX_CONCURRENT)


def validate(req: dict) -> tuple[dict, str, dict[str, str], str, int]:
    lang = LANGUAGES.get(req.get("language", "python"))
    if not lang:
        raise ValueError("Unsupported language.")
    mode = req.get("mode", "run")
    if mode not in ("run", "test"):
        raise ValueError("mode must be 'run' or 'test'.")
    files = req.get("files")
    if not isinstance(files, dict) or not files or len(files) > MAX_FILES:
        raise ValueError(f"files must be a non-empty object with at most {MAX_FILES} entries.")
    total = 0
    for name, content in files.items():
        if not isinstance(name, str) or not NAME_RE.match(name) or ".." in name.split("/"):
            raise ValueError(f"Invalid file name: {name!r}")
        if not isinstance(content, str):
            raise ValueError("File contents must be strings.")
        total += len(content.encode("utf-8"))
    if total > MAX_TOTAL_BYTES:
        raise ValueError("Total file size exceeds the limit.")
    entry = req.get("entry", "")
    if mode == "run" and entry not in files:
        raise ValueError("entry must name one of the supplied files.")
    timeout = max(1, min(int(req.get("timeout", 15)), MAX_TIMEOUT))
    return lang, mode, files, entry, timeout


def execute(req: dict) -> dict:
    lang, mode, files, entry, timeout = validate(req)
    job_dir = tempfile.mkdtemp(prefix="job-", dir=JOBS_DIR)
    container = None
    try:
        for name, content in files.items():
            path = os.path.join(job_dir, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(content)
        for root, dirs, names in os.walk(job_dir):  # readable by the unprivileged sandbox user
            os.chmod(root, 0o755)
            for name in names:
                os.chmod(os.path.join(root, name), 0o644)
        os.chmod(job_dir, 0o755)

        command = lang[mode](entry)
        kwargs = dict(
            name=f"sbx-{uuid.uuid4().hex[:12]}",
            labels={LABEL: str(int(time.time()))},
            detach=True,
            working_dir="/work",
            environment={
                "PYTHONPATH": "/work:/tmp/pkgs",
                "PYTHONDONTWRITEBYTECODE": "1",
                "HOME": "/tmp",
                "PIP_TARGET": "/tmp/pkgs",
                "HTTP_PROXY": "http://172.30.10.10:3128",
                "HTTPS_PROXY": "http://172.30.10.10:3128",
                "http_proxy": "http://172.30.10.10:3128",
                "https_proxy": "http://172.30.10.10:3128",
            },
            network_mode="sandbox_net",
            read_only=True,
            tmpfs={"/tmp": "rw,noexec,nosuid,size=64m"},
            volumes={job_dir: {"bind": "/work", "mode": "ro"}},
            user="65534:65534",
            cap_drop=["ALL"],
            security_opt=["no-new-privileges"],
            pids_limit=128,
            mem_limit="256m",
            memswap_limit="256m",
            nano_cpus=1_000_000_000,
            ulimits=[docker.types.Ulimit(name="nofile", soft=256, hard=256)],
            log_config=docker.types.LogConfig(
                type="json-file", config={"max-size": "1m", "max-file": "1"}
            ),
        )
        if RUNTIME:
            kwargs["runtime"] = RUNTIME

        started = time.monotonic()
        container = client.containers.run(lang["image"], command, **kwargs)
        timed_out = False
        try:
            exit_code = container.wait(timeout=timeout)["StatusCode"]
        except Exception:  # wait() raises on timeout
            timed_out = True
            exit_code = 124
            try:
                container.kill()
            except docker.errors.APIError:
                pass
        duration = round(time.monotonic() - started, 2)
        container.reload()
        oom = bool(container.attrs.get("State", {}).get("OOMKilled"))
        raw = container.logs(stdout=True, stderr=True, tail=400)
        output = raw[-MAX_OUT_BYTES:].decode("utf-8", errors="replace")
        return {
            "exit_code": exit_code,
            "timed_out": timed_out,
            "oom_killed": oom,
            "duration_seconds": duration,
            "output": output,
            "output_truncated": len(raw) > MAX_OUT_BYTES,
        }
    finally:
        if container is not None:
            try:
                container.remove(force=True)
            except docker.errors.APIError:
                pass
        shutil.rmtree(job_dir, ignore_errors=True)


def reaper() -> None:
    """Remove leaked sandbox containers (e.g. after a runner crash)."""
    while True:
        time.sleep(30)
        try:
            for c in client.containers.list(all=True, filters={"label": LABEL}):
                started = int(c.labels.get(LABEL, "0"))
                if time.time() - started > MAX_TIMEOUT + 60:
                    c.remove(force=True)
        except Exception:
            pass


class Handler(BaseHTTPRequestHandler):
    server_version = "sandbox-runner"

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._send(200, {"ok": True}) if self.path == "/healthz" else self._send(404, {})

    def do_POST(self) -> None:
        if self.path != "/run":
            return self._send(404, {"error": "not found"})
        supplied = self.headers.get("Authorization", "")
        if not hmac.compare_digest(supplied, f"Bearer {TOKEN}"):
            return self._send(401, {"error": "unauthorized"})
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_BODY:
            return self._send(413, {"error": "bad body size"})
        try:
            req = json.loads(self.rfile.read(length))
            if not isinstance(req, dict):
                raise ValueError("Body must be a JSON object.")
        except (ValueError, json.JSONDecodeError) as exc:
            return self._send(400, {"error": str(exc)})
        if not slots.acquire(timeout=5):
            return self._send(429, {"error": "runner busy"})
        try:
            self._send(200, execute(req))
        except ValueError as exc:
            self._send(400, {"error": str(exc)})
        except Exception as exc:  # do not leak internals
            print("execute failed:", repr(exc), flush=True)
            self._send(500, {"error": "sandbox execution failed"})
        finally:
            slots.release()

    def log_message(self, fmt: str, *args) -> None:
        print(self.address_string(), fmt % args, flush=True)


if __name__ == "__main__":
    os.makedirs(JOBS_DIR, exist_ok=True)
    threading.Thread(target=reaper, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
