# 01 — Host firewall for sandbox egress

Goal: sandbox traffic can reach only the egress proxy. The proxy can reach only web ports (80/443) on the public internet, plus DNS. Nothing from the egress path can reach your LAN, Tailscale addresses, or the host itself.

This is the outer layer. The proxy (doc 02) enforces the domain allowlist. gVisor (doc 03) isolates the kernel.

## Status

| Item | Status |
|---|---|
| `SANDBOX_EGRESS` chain installed and hooked into `DOCKER-USER` | Done |
| Chain order (established, sandbox drop, private-range drops, web accept, logged drop) | Done, confirmed by `iptables -S` |
| Outbound interface set to `enp5s0` | Set in script and unit. Reapply and retest pending |
| Egress-path test (PyPI reachable, private ranges blocked) | Pending. Private ranges time out as expected; PyPI failed before the interface fix |
| Systemd unit for boot persistence | Pending |

## Host facts (this server)

- Outbound interface: `enp5s0` (from `ip route show default`: `default via 192.168.0.1 dev enp5s0`).
- Bridges: `br-sandbox` (sandbox network) and `br-egress` (proxy network). Both exist and are `UP`.
- `egress_net` default gateway: `172.30.20.1`.

## Step 1 — The script

`/usr/local/sbin/sandbox-egress.sh` (mode `750`). It rebuilds its own chain each run, so it is safe to repeat.

```bash
#!/usr/bin/env bash
# Sandbox egress rules. Idempotent: rebuilds the SANDBOX_EGRESS chain each run.
set -euo pipefail

OUT_IF="${OUT_IF:-enp5s0}"        # outbound interface on this server
EGRESS_BR="br-egress"
SANDBOX_BR="br-sandbox"
CHAIN="SANDBOX_EGRESS"

iptables -N "$CHAIN" 2>/dev/null || true
iptables -F "$CHAIN"
iptables -C DOCKER-USER -j "$CHAIN" 2>/dev/null || iptables -I DOCKER-USER 1 -j "$CHAIN"

# 1. Replies to connections already allowed
iptables -A "$CHAIN" -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT

# 2. Sandbox bridge: never forwarded out of the host
iptables -A "$CHAIN" -i "$SANDBOX_BR" -j DROP

# 3. Egress bridge: block private and Tailscale destinations
for net in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 169.254.0.0/16 127.0.0.0/8; do
  iptables -A "$CHAIN" -i "$EGRESS_BR" -d "$net" -j DROP
done

# 4. Egress bridge to internet: web ports only
iptables -A "$CHAIN" -i "$EGRESS_BR" -o "$OUT_IF" -p tcp -m multiport --dports 80,443 -j ACCEPT

# 5. Everything else from the egress bridge: log (rate-limited), then drop
iptables -A "$CHAIN" -i "$EGRESS_BR" -m limit --limit 10/min -j LOG --log-prefix "SBX-EGRESS-DROP: "
iptables -A "$CHAIN" -i "$EGRESS_BR" -j DROP

echo "sandbox egress rules applied (OUT_IF=$OUT_IF)"
```

Apply and check:

```bash
sudo /usr/local/sbin/sandbox-egress.sh
sudo iptables -S SANDBOX_EGRESS | grep dports    # must show -o enp5s0
sudo iptables -S DOCKER-USER                     # must show -j SANDBOX_EGRESS
```

## Step 2 — Boot persistence (systemd)

`/etc/systemd/system/sandbox-egress.service`:

```ini
[Unit]
Description=Sandbox egress rules
After=docker.service network-online.target
Wants=docker.service
BindsTo=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
Environment=OUT_IF=enp5s0
ExecStart=/usr/local/sbin/sandbox-egress.sh

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now sandbox-egress.service
```

This service has no CSF dependency because CSF is not installed on this host. If CSF is added later, add `csf.service` to `After=` and rerun the verification steps.

## Step 3 — Verify

Run these after the proxy is up (doc 02). Each test runs in a throwaway Python container, because the Squid image has no `wget`.

Egress path (the same bridge the proxy uses). PyPI must be `OK`; the private addresses must `FAIL` (timeout means the packets are dropped):

```bash
docker run --rm --network egress_net python:3.12-slim python -c "
import urllib.request as u
for url in ['https://pypi.org/simple/', 'http://192.168.1.1/', 'http://100.64.0.1/']:
    try:
        print('OK  ', url, u.urlopen(url, timeout=5).status)
    except Exception as e:
        print('FAIL', url, type(e).__name__, e)
"
```

Sandbox with no proxy (must fail; this is the check that matters most):

```bash
docker run --rm --network sandbox_net python:3.12-slim \
  python -c "import urllib.request as u; u.urlopen('https://pypi.org', timeout=5)"
```

If the sandbox test succeeds, stop and investigate before doing anything else.

Drop log:

```bash
sudo journalctl -k | grep SBX-EGRESS-DROP | tail
```

## Troubleshooting

- `Network is unreachable` from the egress path means a routing problem, not a firewall decision. Check that the wrong interface name isn't in the script (`OUT_IF`).
- A timeout to PyPI usually means the web-port accept rule doesn't match the outbound interface.
- Docker and CSF can rewrite chains. After any Docker restart or upgrade, rerun Step 1's checks.

## Problems we hit and how they were fixed

**1. Proxy tests failed with `No such container: egress-proxy` and `network sandbox_net not found`.**
Cause: the tests were run before the proxy stack existed. The bridges and networks are created by the proxy's Compose file, so nothing could attach. Fix: bring up the proxy first (doc 02), then run the tests.

**2. `ping google.com` from the host succeeded, which looked like a problem.**
Cause: none. Host traffic goes through `OUTPUT`, not `FORWARD`, so the sandbox rules never see it. This test proves nothing about the chain.

**3. `docker exec egress-proxy ... wget` failed with `wget: not found`.**
Cause: the Squid image has no `wget`. Fix: run the tests from a throwaway Python container on the same network. The firewall rules are bridge-based, so the results are the same.

**4. PyPI test from `egress_net` failed with `Network is unreachable`, while the private ranges timed out.**
Diagnosis, in order:
- `docker network inspect egress_net` showed `internal=false` and gateway `172.30.20.1`, so the network wasn't the problem.
- `/proc/net/route` inside a container on `egress_net` showed a default route through `172.30.20.1`, so routing inside the container was fine.
- `ip -br link` and `ip route show default` showed the host's outbound interface is `enp5s0`, not `eth0`.
- The script's web-port accept rule matched `-o eth0`, so PyPI traffic fell through to the final drop.
- The private-range timeouts were the expected behavior: packets dropped silently.

Fix: reapply with `OUT_IF=enp5s0`, update the systemd unit, and rerun the egress-path test.

**5. `systemd` unit listed `csf.service` as a dependency.**
Cause: the unit was copied from a CSF-based plan. CSF isn't installed. Fix: removed from `After=`. systemd would have tolerated the missing unit, but the line was misleading.

Rule of thumb from these: a timeout means the packets were dropped; `Network is unreachable` means routing or the interface name is wrong.

## Rollback

```bash
sudo systemctl disable --now sandbox-egress.service
sudo iptables -D DOCKER-USER -j SANDBOX_EGRESS
sudo iptables -F SANDBOX_EGRESS && sudo iptables -X SANDBOX_EGRESS
```

## Notes

- Rules are not saved to disk by themselves. Do not install `iptables-persistent` on top of this setup, or it may restore stale rules.
- DNS: if name resolution breaks for the proxy after these rules, add an accept for UDP and TCP port 53 to the egress gateway (`172.30.20.1`) above the drops. Test before adding it.
