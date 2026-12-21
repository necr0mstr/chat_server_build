# 02 — Egress proxy (domain allowlist)

Goal: the sandbox can fetch packages from PyPI and nothing else. The proxy is the only container with a route to the internet, and it allows only the domains listed below.

Requires doc 01 (host firewall) for the outer boundary.

## Status

| Item | Status |
|---|---|
| Squid container running (`egress-proxy`) | Done |
| `via off` removed from `squid.conf` | Done |
| Access log written to `/var/log/squid/access.log` | Done |
| Tmpfs mounts owned by the `proxy` user | Done |
| Allowlist test through the proxy (PyPI OK, `example.com` refused) | Pending |
| Sandbox attached to `sandbox_net` in `runner.py` | Pending. Do not change until the allowlist test passes |
| Minimal `cap_add` list confirmed | Pending. Current list works; not yet trimmed |

## Location

`~/chat_server_build/mcp_tools/egress-proxy/`

```
compose.yml
squid.conf
```

## Design

- `sandbox_net` (internal, no route out) holds the sandbox containers and the proxy.
- `egress_net` (normal bridge) holds the proxy, which reaches the internet through the host firewall.
- Sandbox containers will use `HTTPS_PROXY` and `HTTP_PROXY` set to `http://egress-proxy:3128`.

Fixed addresses:
- Proxy on `sandbox_net`: `172.30.10.10`
- Proxy on `egress_net`: `172.30.20.10`

The firewall matches on bridge names (`br-sandbox`, `br-egress`), not these addresses.

## Allowed domains

```
pypi.org
files.pythonhosted.org
```

Add a domain only when a specific test needs it, and record the reason and date below.

## squid.conf

Squid matches the domain in the CONNECT request, so HTTPS is allowed or refused by hostname without decrypting traffic. Do not enable SSL bumping.

```conf
http_port 3128

acl allowed_domains dstdomain .pypi.org .pythonhosted.org
acl SSL_ports port 443
acl Safe_ports port 80 443
acl CONNECT method CONNECT

http_access deny CONNECT !SSL_ports
http_access deny !Safe_ports
http_access allow allowed_domains
http_access deny all

cache deny all

forwarded_for delete
request_header_access X-Forwarded-For deny all

access_log stdio:/var/log/squid/access.log
cache_log /dev/null
cache_store_log none
coredump_dir /var/spool/squid
```

Notes:
- `access_log` must point to a file in a writable tmpfs. `/dev/stdout` fails because the `proxy` user cannot open it in this read-only container.
- `via off` was removed. It triggered a `HTTP requires the use of Via` warning and was not needed.
- A leading dot (`.pypi.org`) matches subdomains as well.

## compose.yml

```yaml
name: egress

networks:
  sandbox_net:
    name: sandbox_net
    internal: true
    driver_opts:
      com.docker.network.bridge.name: br-sandbox
    ipam:
      config:
        - subnet: 172.30.10.0/24

  egress_net:
    name: egress_net
    driver_opts:
      com.docker.network.bridge.name: br-egress
    ipam:
      config:
        - subnet: 172.30.20.0/24

services:
  egress-proxy:
    image: ubuntu/squid:latest        # pin to a reviewed tag before relying on it
    container_name: egress-proxy
    restart: unless-stopped
    read_only: true
    tmpfs:
      - /run
      - /var/run/squid:uid=13,gid=13,mode=0755
      - /var/spool/squid:uid=13,gid=13,mode=0755
      - /var/log/squid:uid=13,gid=13,mode=0755
    volumes:
      - ./squid.conf:/etc/squid/squid.conf:ro
    networks:
      sandbox_net:
        ipv4_address: 172.30.10.10
      egress_net:
        ipv4_address: 172.30.20.10
    cap_drop: [ALL]
    cap_add: [SETUID, SETGID, CHOWN, DAC_OVERRIDE]
    security_opt: ["no-new-privileges:true"]
    mem_limit: 256m
    pids_limit: 128
```

Notes on the tmpfs entries (these were the fixes that got Squid running):
- `/run` must be writable for `/run/squid.pid`.
- `uid=13,gid=13` is the `proxy` user on this image. Without it, the tmpfs mounts are root-owned with mode 755 and Squid cannot write to them.
- The `cap_add` list is what the container runs with now. It works; it has not been trimmed. To trim it, drop one capability at a time and check that Squid still starts. Add back only what the log names.
- The image's entrypoint runs Squid with `-f /etc/squid/squid.conf -NYC`.

## Start and check

```bash
cd ~/chat_server_build/mcp_tools/egress-proxy
docker compose up -d --force-recreate
docker ps --filter name=egress-proxy --format '{{.Names}} {{.Status}}'
docker exec egress-proxy ls -ld /var/log/squid /var/spool/squid
```

The status should read `Up`, not `Restarting`. Both directories should be owned by `proxy`.

If the container restarts, read the foreground output, which shows the real error:

```bash
docker compose run --rm --no-deps --entrypoint /bin/sh egress-proxy \
  -c 'squid -N -d 1 -f /etc/squid/squid.conf 2>&1 | tail -40'
```

## Allowlist test (pending)

Run from a throwaway container on `sandbox_net`, using the proxy. PyPI must be `OK`; `example.com` must `FAIL`:

```bash
docker run --rm --network sandbox_net -e HTTPS_PROXY=http://172.30.10.10:3128 python:3.12-slim python -c "
import urllib.request as u
for url in ['https://pypi.org/simple/', 'https://example.com/']:
    try:
        print('OK  ', url, u.urlopen(url, timeout=10).status)
    except Exception as e:
        print('FAIL', url, type(e).__name__, e)
"
```

Read the proxy's decisions:

```bash
docker exec egress-proxy tail -n 20 /var/log/squid/access.log
```

Look for `TCP_TUNNEL` (allowed) and `TCP_DENIED` (refused).

## Connecting the runner (pending)

Do not do this until the allowlist test passes.

The runner creates sandbox containers with the Docker SDK, so it must attach them itself. In `runner.py`:
- Replace `network_mode="none"` with `network="sandbox_net"`.
- Add `environment={"HTTPS_PROXY": "http://egress-proxy:3128", "HTTP_PROXY": "http://egress-proxy:3128"}`.
- Keep the other isolation settings.

Both `urllib` and `pip` honor these variables.

## Problems we hit and how they were fixed

Squid restarted in a loop (`Restarting (1)`, exit code 1) until these four issues were fixed. Each one was visible in the log, and each was fixed in order.

**1. `FATAL: failed to open /run/squid.pid: (30) Read-only file system`**
Cause: the container's root filesystem is read-only, and `/run` was not a writable mount. Squid writes its PID file to `/run/squid.pid`.
Fix: added `/run` to the `tmpfs` list.

**2. `WARNING: HTTP requires the use of Via`**
Cause: the `via off` line in `squid.conf`. It isn't fatal, but it isn't needed. A `sed` removal step didn't persist, and `grep -n "via"` showed the line still there on line 23.
Fix: removed the line, and checked with `grep` afterward. Always confirm a config edit with `grep` before restarting.

**3. `FATAL: Cannot open '/dev/stdout' for writing`**
Cause: `access_log stdio:/dev/stdout`. Squid opens that path as the `proxy` user, and it isn't writable in this container.
Fix: changed to `access_log stdio:/var/log/squid/access.log`.

**4. `FATAL: Cannot open '/var/log/squid/access.log' for writing. The parent directory must be writeable by the user 'proxy'`**
Diagnosis: `id proxy` returned `uid=13(proxy)`. `ls -ld` and `mount` showed `/run`, `/var/log/squid`, and `/var/spool/squid` as root-owned with mode 755. Squid runs as root briefly, then switches to `proxy`, so the directories had to be writable by UID 13.
Fix: `tmpfs` entries with `uid=13,gid=13,mode=0755`. After that Squid started and stayed up.

**How to debug a restart loop in general:**
- `docker logs egress-proxy` shows only the last run and can be cut off.
- Run Squid in the foreground instead:
  `docker compose run --rm --no-deps --entrypoint /bin/sh egress-proxy -c 'squid -N -d 1 -f /etc/squid/squid.conf 2>&1 | tail -40'`
- The last lines of that output name the failing path or setting. Fix that one thing, then retest.

Note on the entrypoint: the image runs `entrypoint.sh`, which starts Squid with `-f /etc/squid/squid.conf -NYC`. The first lines of a log (`Creating missing swap directories`, `No cache_dir stores are configured`) are normal startup, not the failure. The real error comes after them.

## Adding a domain

1. Add a `.domain` entry to the `allowed_domains` ACL in `squid.conf`.
2. Record the reason and date in this file.
3. `docker compose restart egress-proxy`, then rerun the allowlist test.

## Known limits

- The allowlist checks the domain name, not package contents. A malicious package on PyPI can still run once installed. Pinned, hash-checked installs address that.
- An allowed domain can still receive data sent by sandbox code. Keep the list short.
- Squid tunnels HTTPS, so it sees the domain only, not paths or content.
