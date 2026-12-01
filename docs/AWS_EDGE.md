# The edge stack on the AWS test box

"Edge" is the latest `main` of all three vtt repos, running on the AWS test box. **Test data only; not production.**
A push to `main` in `vtt-transcribe` (core, built into the server image) or `vtt-transcribe-server`
publishes a new `edge` image, and the box picks it up within about 10 minutes (build 2-3 min, plus a poll every 5 min),
with no manual step.

**The web app is not on the box.** `vtt-transcribe-web` is a standalone static app served by GitHub Pages from its `main`:
<https://jlcodesource.github.io/vtt-transcribe-web/>.

Everything is in `deploy/aws-test/`:

| File | What it does |
| --- | --- |
| `compose.yml` | The stack (compose project `vtt-edge`): `server`, `mailpit`, and a `caddy` address-holder stub (profile `proxy`, off by default). |
| `make-env.sh` | Creates/tops up `.env` **on the box**: secrets are generated there and never leave it. Idempotent. |
| `update.sh` | The poller: pull `server`, recreate only what changed, print the running image digests. |
| `vtt-edge-update.service` / `.timer` | Run `update.sh` 2 min after boot and every 5 min after that. |
| `sshd-hardening.conf` | sshd drop-in installed by `harden-host.sh`: key-only logins, no root login. |
| `harden-host.sh` + `docker-daemon.json`, `20auto-upgrades`, `fail2ban-sshd.local` | Host hardening, run as root by `deploy.sh` and by the OpenTofu `user_data` (see "Host hardening" below). |
| `audit.sh`, `audit-box.sh`, `audit-lib.sh` | The exposure audit (see below). |
| `deploy.sh` | Installs or refreshes all of the above on the box (safe to re-run). |
| `tofu/` | The OpenTofu config for the box itself (instance, security group, elastic IP, budget alert). |

The poller is a systemd timer rather than Watchtower: no Docker socket handed to a container, no third-party image, and
it is limited to our own `ghcr.io/jlcodesource/*` images by construction (it names `server` only; Mailpit is
pinned and never pulled).

## URLs

The box's address is `tofu output public_ip` (an Elastic IP, so it survives restarts).

| What | URL | Notes |
| --- | --- | --- |
| Server (API + UI) | `http://<ip>:8000` | `GET /health` reports `version`, `core_version` and `build.server_sha` / `build.core_sha`. |
| Mailpit (every email the server sends) | `http://127.0.0.1:8025` **on the box** | Loopback only: `ssh -L 8025:127.0.0.1:8025 ubuntu@<ip>`, then open `http://localhost:8025`. |

Port 8000 is only reachable from where the AWS security group lets them in (see the allow-list below). Edge
deliberately uses neither 80 nor 443: those are kept for the production stack and its HTTPS front (Caddy).

## First deploy / refresh

```bash
SSH_CIDR=x.x.x.x/32 deploy/aws-test/deploy.sh <ip> [path-to-ssh-key]
```

`SSH_CIDR` is your own address, the same as `ssh_cidr` in the OpenTofu config. It is required (the deploy refuses
without it) and is passed in the environment, so it is never written into the repo.

Run it again whenever the config in this folder changes (it copies the files and restarts only what differs). To check:

```bash
curl -s http://<ip>:8000/health
ssh ubuntu@<ip> 'cd vtt-edge && docker compose ps && journalctl -u vtt-edge-update.service -n 20 --no-pager'
```

## Rolling back

The poller always moves to the newest `edge`. To hold a known-good build, pin the image in the box's `.env`; the poller
then pulls that exact image (which never changes) and stays put.

1. Pick the image to hold:
   - **server:** no `sha-` tag is published yet (bead `vtt-edge-sha-tags`), so use a digest. Each poll prints
     `running server: <image> sha256:...` in the journal (`journalctl -u vtt-edge-update.service | grep running`), or see
     `docker image ls --digests`; then `SERVER_IMAGE=ghcr.io/jlcodesource/vtt-transcribe-server@sha256:<digest>`.
     (The core is built into the server image, so rolling the server back rolls the core back with it.)
2. On the box, add that line to `~/vtt-edge/.env`.
3. `cd ~/vtt-edge && ./update.sh`.

To go back to following `edge`, delete those lines and run `./update.sh`. Data lives in named volumes
(`vtt-edge_data`, `_models`, `_jobs`, `_uploads`) and survives all of this.

## Trusted proxy (forwarded headers)

Per-address rate limits key on the client address, so the server must believe `X-Forwarded-For` only from the reverse
proxy. `compose.yml` puts `server` and `caddy` on the `edge` network (`172.31.40.0/24`), fixes Caddy at `172.31.40.10`
and sets the server's `FORWARDED_ALLOW_IPS` to exactly that address (never `*`). Clients that reach `:8000` directly are
seen at their own address, and a forged header from them is ignored. Caddy's `reverse_proxy` discards an incoming
`X-Forwarded-For` from an untrusted client and sets it to the client's address (it only keeps one from `trusted_proxies`,
which we leave unset). The `caddy` service is a stub: the domain, certificates and ports come with bead vtt-c7f. Tests:
`tests/test_edge_compose.py` (the config) and `tests/test_api/test_proxy_address.py` (two clients, separate budgets; a
spoofed header from a non-proxy address is ignored).

## SSH and port allow-list

The security group `vtt-temp` (see `tofu/main.tf`) is the outer firewall, and `ufw` on the host (see "Host hardening")
is a second layer. Docker publishes ports around `ufw`, so the group stays the real gate for published ports, and
compose publishes only the intended ones (everything else, like Mailpit's UI, binds `127.0.0.1`).

- **SSH (22)** is limited to `ssh_cidr` in `tofu/terraform.tfvars` (your own `x.x.x.x/32`). It has no default and
  `0.0.0.0/0` is refused. If your IP changes, edit the value and run `./tofu.sh apply`.
- **80 and 443** are open to the world (reserved for production behind Caddy; nothing listens on them for edge).
- **8000** (edge server) must be allowed from the same CIDR, or reached through an ssh tunnel
  (`ssh -L 8000:localhost:8000 ubuntu@<ip>`).
- **8000 is temporary.** It stays open only until Caddy and HTTPS arrive (bead `vtt-c7f`); then edge moves behind
  Caddy and this rule is removed again.
- Anything that changes the group, or the instance, is a `tofu apply`: read the plan first.
- **Why the instance has `ignore_changes = [ami, user_data]`:** the Ubuntu AMI is looked up as "latest", so whenever
  Canonical publishes a new image `tofu plan` wants to *replace* the running box, which would destroy its data. The
  lifecycle rule stops that; the OS is kept current by unattended-upgrades. Never apply a plan that shows
  `aws_instance.vtt must be replaced` unless you mean to rebuild (`./tofu.sh apply -replace=aws_instance.vtt`).

The OpenTofu state and `terraform.tfvars` stay in `deploy/aws-test/tofu/`, untracked. Back them up yourself.

## Host hardening

One script, `harden-host.sh <SSH_CIDR>`, does all of this on the box, as root. It runs from two places: OpenTofu's
`user_data` on first boot (a fresh box, `NEW_BOX=1`, comes up hardened with no manual step; the script and its config
files are embedded in `user_data`) and `deploy.sh` (the existing box: `user_data` has `ignore_changes`, so it never
re-runs there). It is idempotent and the only way these are set (never by hand). AWS-side rules stay in OpenTofu.

| What | How |
| --- | --- |
| SSH | The `sshd-hardening.conf` drop-in: key-only logins, no root login. Validated with `sshd -t` before sshd is reloaded, and removed again if sshd rejects it. |
| Firewall | `ufw` deny incoming; 22 and 8000 from `SSH_CIDR` only; 80 and 443 open (Caddy, `vtt-c7f`). SSH is allowed in before `ufw` is enabled, and a malformed or `/0` CIDR is refused, so it cannot lock the box or open SSH to the world. The 8000 rule goes with the security-group rule (`vtt-edge-close-ports`). |
| Updates | `unattended-upgrades` installed, `20auto-upgrades` refreshes lists and installs security updates daily. |
| Brute force | `fail2ban` with an `sshd` jail (systemd backend; 5 failures in 10 min, 1 h ban). |
| Swap | A 2 GB `/swapfile` (`SWAP_SIZE` to change), created once, `swapon`ed and kept in `/etc/fstab`. |
| Docker logs | `/etc/docker/daemon.json`: `json-file`, 10 MB x 3 files per container. Docker restarts once, when the file changes; the setting reaches existing containers when they are recreated. |

## Security audit

```bash
deploy/aws-test/audit.sh <ip> [path-to-ssh-key]
```

Read-only; prints `PASS`/`FAIL` per check and exits 1 if any fails. Run it from your allow-listed address (then the
port scan sees 22 and 8000 as well as 80/443) and re-run it after every `deploy.sh`, `tofu apply` or change of
the stack. The parsing is in `audit-lib.sh`, covered by `tests/test_aws_audit.py`.

| Check | Passes when |
| --- | --- |
| `ports` (laptop) | Of ports 1-1024 and a list of common service ports, only 22, 80, 443 and 8000 answer. Mailpit (8025, 1025) and Docker (2375) must not. |
| `banner` (laptop) | The page at `:8000` says "test data". |
| `repo-secrets` (laptop) | `deploy/aws-test/.env` is git-ignored and no tracked file assigns a long `SECRET_KEY`/`SESSION_SECRET`/`ENCRYPTION_KEY`. |
| `ssh` (box) | `sshd -T` shows password and keyboard-interactive logins off, root login off, public keys on. |
| `listeners` (box) | Beyond loopback, only the documented ports listen, so Mailpit's UI is on `127.0.0.1` only. |
| `containers` (box) | No running container is privileged, on the host network or PID namespace, given extra capabilities, or mounts the Docker socket. |
| `images` (box) | Every image the stack runs, and any `SERVER_IMAGE` pin in `.env`, is `ghcr.io/jlcodesource/*` or the pinned Mailpit. The poller (`update.sh`) pulls `server` only. |
| `modes` (box) | `.env` and `authorized_keys` are 600, `~/.ssh` is 700, nothing in the stack is world-writable. |
| `secrets` (box) | No `.env` secret value appears in a running image's config or history. |
| `ufw` (box) | `ufw` is active, denies incoming by default, allows only documented ports, and 22 and 8000 only from an address range (never Anywhere). |
| `updates` (box) | `unattended-upgrades` is installed, the daily list refresh and upgrade are on, and `apt-daily-upgrade.timer` is active. |
| `fail2ban` (box) | `fail2ban` is running the `sshd` jail. |
| `swap` (box) | At least 2 GB of swap is active. |
| `docker-logs` (box) | `/etc/docker/daemon.json` sets `json-file` with `max-size` and `max-file`. |
| `timer` (box) | `vtt-edge-update.timer` is active. |
| `imds` (box) | A request to the metadata service without a token is refused (IMDSv2 only). |

**What changes when HTTPS lands (`vtt-c7f`, `vtt-edge-close-ports`):**

- Caddy listens on 80/443, so the scan will see them open: `AUDIT_ALLOWED_PORTS` already allows both. Once the `8000`
  rule is gone from the security group (and `EDGE_BIND=127.0.0.1`), set `AUDIT_ALLOWED_PORTS="22 80 443"` (or drop
  8000 from the default in `audit-lib.sh`) so a reopened 8000 fails the audit.
- `banner` and the other web probes should then use `https://<host>/`, and `audit.sh` should check that port 80 only
  redirects to HTTPS.
- Caddy's container image joins the `images` check (add it to `AUDIT_PINNED_IMAGES` or publish it under our GHCR),
  and its data volume (certificates, private keys) joins `modes`.
- Production runs real SMTP: its `.env` must not point `SMTP_HOST` at Mailpit (add a check once that stack exists).

## Tear down

- **Edge only** (keeps the box and its data): `ssh ubuntu@<ip> 'cd vtt-edge && sudo systemctl disable --now vtt-edge-update.timer && docker compose down'`.
  Add `-v` to `docker compose down` to delete the edge volumes too.
- **Everything** (box, Elastic IP, security group, budget): `deploy/aws-test/tofu/tofu.sh destroy`. This deletes all data on the box.
