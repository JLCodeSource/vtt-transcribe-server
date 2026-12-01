# The edge stack on the AWS test box

"Edge" is the latest `main` of all three vtt repos, running on the AWS test box. **Test data only; not production.**
A push to `main` in `vtt-transcribe` (core, built into the server image), `vtt-transcribe-server` or `vtt-transcribe-web`
publishes a new `edge` image, and the box picks it up within about 10 minutes (build 2-3 min, plus a poll every 5 min),
with no manual step.

Everything is in `deploy/aws-test/`:

| File | What it does |
| --- | --- |
| `compose.yml` | The stack (compose project `vtt-edge`): `server`, `web`, `mailpit`. |
| `make-env.sh` | Creates/tops up `.env` **on the box**: secrets are generated there and never leave it. Idempotent. |
| `update.sh` | The poller: pull `server` and `web`, recreate only what changed, print the running image digests. |
| `vtt-edge-update.service` / `.timer` | Run `update.sh` 2 min after boot and every 5 min after that. |
| `deploy.sh` | Installs or refreshes all of the above on the box (safe to re-run). |
| `tofu/` | The OpenTofu config for the box itself (instance, security group, elastic IP, budget alert). |

The poller is a systemd timer rather than Watchtower: no Docker socket handed to a container, no third-party image, and
it is limited to our own `ghcr.io/jlcodesource/*` images by construction (it names `server` and `web` only; Mailpit is
pinned and never pulled).

## URLs

The box's address is `tofu output public_ip` (an Elastic IP, so it survives restarts).

| What | URL | Notes |
| --- | --- | --- |
| Server (API + UI) | `http://<ip>:8000` | `GET /health` reports `version`, `core_version` and `build.server_sha` / `build.core_sha`. |
| Web app | `http://<ip>:8080` | `GET /version.json` reports its SHA. |
| Mailpit (every email the server sends) | `http://127.0.0.1:8025` **on the box** | Loopback only: `ssh -L 8025:127.0.0.1:8025 ubuntu@<ip>`, then open `http://localhost:8025`. |

Ports 8000 and 8080 are only reachable from where the AWS security group lets them in (see the allow-list below). Edge
deliberately uses neither 80 nor 443: those are kept for the production stack and its HTTPS front (Caddy).

## First deploy / refresh

```bash
deploy/aws-test/deploy.sh <ip> [path-to-ssh-key]
```

Run it again whenever the config in this folder changes (it copies the files and restarts only what differs). To check:

```bash
curl -s http://<ip>:8000/health
ssh ubuntu@<ip> 'cd vtt-edge && docker compose ps && journalctl -u vtt-edge-update.service -n 20 --no-pager'
```

## Rolling back

The poller always moves to the newest `edge`. To hold a known-good build, pin the image in the box's `.env`; the poller
then pulls that exact image (which never changes) and stays put.

1. Pick the image to hold:
   - **web:** every edge build is also tagged `sha-<full commit sha>`; use
     `WEB_IMAGE=ghcr.io/jlcodesource/vtt-transcribe-web:sha-<sha>`.
   - **server:** no `sha-` tag is published yet (bead `vtt-edge-sha-tags`), so use a digest. Each poll prints
     `running server: <image> sha256:...` in the journal (`journalctl -u vtt-edge-update.service | grep running`), or see
     `docker image ls --digests`; then `SERVER_IMAGE=ghcr.io/jlcodesource/vtt-transcribe-server@sha256:<digest>`.
     (The core is built into the server image, so rolling the server back rolls the core back with it.)
2. On the box, add that line to `~/vtt-edge/.env`.
3. `cd ~/vtt-edge && ./update.sh`.

To go back to following `edge`, delete those lines and run `./update.sh`. Data lives in named volumes
(`vtt-edge_data`, `_models`, `_jobs`, `_uploads`) and survives all of this.

## SSH and port allow-list

The security group `vtt-temp` (see `tofu/main.tf`) is the only firewall: Docker publishes ports around the host's `ufw`.

- **SSH (22)** is limited to `ssh_cidr` in `tofu/terraform.tfvars` (your own `x.x.x.x/32`). The default in the config is
  `0.0.0.0/0`: always set it. If your IP changes, edit the value and run `./tofu.sh apply`.
- **80 and 443** are open to the world (reserved for production behind Caddy; nothing listens on them for edge).
- **8000 and 8080** (edge) must be allowed from the same CIDR, or reached through an ssh tunnel
  (`ssh -L 8000:localhost:8000 -L 8080:localhost:8080 ubuntu@<ip>`).
- **8000 and 8080 are temporary.** They exist only until Caddy and HTTPS arrive (bead `vtt-c7f`); then edge moves behind
  Caddy and these two rules are removed again.
- Anything that changes the group, or the instance, is a `tofu apply`: read the plan first.
- **Why the instance has `ignore_changes = [ami, user_data]`:** the Ubuntu AMI is looked up as "latest", so whenever
  Canonical publishes a new image `tofu plan` wants to *replace* the running box, which would destroy its data. The
  lifecycle rule stops that; the OS is kept current by unattended-upgrades. Never apply a plan that shows
  `aws_instance.vtt must be replaced` unless you mean to rebuild (`./tofu.sh apply -replace=aws_instance.vtt`).

The OpenTofu state and `terraform.tfvars` stay in `deploy/aws-test/tofu/`, untracked. Back them up yourself.

## Tear down

- **Edge only** (keeps the box and its data): `ssh ubuntu@<ip> 'cd vtt-edge && sudo systemctl disable --now vtt-edge-update.timer && docker compose down'`.
  Add `-v` to `docker compose down` to delete the edge volumes too.
- **Everything** (box, Elastic IP, security group, budget): `deploy/aws-test/tofu/tofu.sh destroy`. This deletes all data on the box.
