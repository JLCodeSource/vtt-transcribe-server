# The edge stack on the AWS test box

This runbook covers the single AWS box that runs two stacks behind one Caddy:

- **Production** (`https://vtt-transcribe.co.uk`): a pinned release, its own PostgreSQL and generated secrets, open to
  users.
- **Edge** (`https://edge.vtt-transcribe.co.uk`): the latest `main` of the vtt repos, with **test data only**. Edge stays
  in maintenance permanently: Caddy answers with its maintenance page, which is the test environment's front page, and
  only `/health` reaches the server (see "Maintenance mode").

A push to `main` in `vtt-transcribe` (core, built into the server image) or `vtt-transcribe-server`
publishes a new `edge` image, and the box picks it up within about 10 minutes (build 2-3 min, plus a poll every 5 min),
with no manual step. Diagrams of the whole setup: [ARCHITECTURE.md](ARCHITECTURE.md).

**How this page is organised.** Overview and files, URLs, DNS and certificates; first-time setup ("First deploy / refresh",
then "Production" > "First-time production setup"); day-to-day operations ("Rolling back", "Image clean-up", "Upgrading and
rolling back" production, "Edge smoke test", "Security audit"); "Maintenance mode"; "Backups and restore"; "Monitoring and
alerts"; and the **one-off procedures**, each labelled with when it applies: the OpenTofu state migration (under "OpenTofu
state"), closing port 8000 (under "Debugging through an ssh tunnel") and moving production onto the storage layout (under
"Storage: no user data on the OS drive"), and "Moving to Lightsail".

**The web app is not on the box.** `vtt-transcribe-web` is a standalone static app served by GitHub Pages from its `main`:
<https://jlcodesource.github.io/vtt-transcribe-web/>.

Everything is in `deploy/aws-test/`:

| File | What it does |
| --- | --- |
| `compose.yml` | The stack (compose project `vtt-edge`): `server`, `mailpit` and `caddy`, the HTTPS front on the host's 80/443. |
| `Caddyfile` | Caddy's sites: edge and production each proxied to their server, `www` redirected (see "DNS and certificates"), and the maintenance switch (see "Maintenance mode"). |
| `smoke.sh`, `smoke-lib.sh` | The live edge smoke test, run from CI or any machine that can reach the public name, after an auto-deploy (see "Edge smoke test"). Not copied to the box. |
| `monitor.sh`, `vtt-monitor.service/.timer` | The on-box monitor: every 5 minutes it publishes disk use (root and the database volume), backup age, a failed-updater flag and a heartbeat to CloudWatch (see "Monitoring and alerts"). |
| `compose.prod.yml` | The production stack (compose project `vtt-prod`): the pinned release server and its own PostgreSQL (see "Production"). |
| `prod-release.env` | The ONE place production's release tag is written (`VTT_SERVER_TAG`). Upgrade = change it, rollback = revert it. |
| `update-prod.sh` | Brings production to the tag in `prod-release.env` on `main`; run by `update.sh` (see "Production"). |
| `make-env.sh` | Creates/tops up `.env` **on the box**: secrets (edge's and, as `PROD_*`, production's) are generated there and never leave it, empty `PROD_SMTP_*` and `PROD_GOOGLE_*` / `PROD_GITHUB_*` placeholders for the operator, and `ACME_EMAIL` (Let's Encrypt's contact address, default `admin@vtt-transcribe.co.uk`; pass `ACME_EMAIL=...` on first run or edit `.env` to change it). Idempotent. |
| `update.sh` | The poller: pull edge's `server`, recreate only what changed, print the running image digests, run `update-prod.sh`, then `prune-images.sh`. One run at a time: it holds a lock (`.update.lock`), so the timer, `deploy.sh` and a hand-run update wait for each other (up to 10 minutes, then fail). |
| `prune-images.sh` | Run last by `update.sh`, inside its lock: removes every Docker image nothing uses, keeping the pins and the previous production release (see "Image clean-up"). |
| `vtt-edge-update.service` / `.timer` | Run `update.sh` 2 min after boot and every 5 min after that. |
| `backup-prod.sh`, `vtt-edge-backup.service` / `.timer` | The nightly backup of production to S3 (03:30 UTC; see "Backups and restore"). |
| `recover-prod.sh` | The recovery: a named backup restored into the live production stack behind an explicit confirmation (see "Recovering production"). |
| `restore-prod-backup.sh`, `compose.restore.yml`, `table-counts.sql` | The restore drill: a backup restored into a scratch PostgreSQL (project `vtt-restore`) and checked against the row counts taken at backup time. |
| `backup-lib.sh` | Sourced by the drill and the recovery: lists the complete backups, downloads one and verifies its checksums (one copy of that logic). |
| `box-lib.sh` | Sourced by the host scripts: reads `.env`, signs in to AWS (instance role or keys), runs the pinned AWS CLI, and tells whether the box is on standby (see "Moving to Lightsail"). |
| `sshd-hardening.conf` | sshd drop-in installed by `harden-host.sh`: key-only logins, no root login. |
| `harden-host.sh` + `docker-daemon.json`, `20auto-upgrades`, `fail2ban-sshd.local` | Host hardening, run as root by `deploy.sh` and by the OpenTofu `user_data` (see "Host hardening" below). |
| `audit.sh`, `audit-box.sh`, `audit-lib.sh` | The exposure audit (see below). |
| `deploy.sh` | Installs or refreshes all of the above on the box (safe to re-run). |
| `memory-budget.yml` | The 2 GB memory budget: a cap per container, the measured peak and the swap it assumes (see "What fits in 2 GB"). Not copied to the box; `tests/test_memory_budget.py` keeps it in step with `compose.yml`. |
| `migrate-prod-storage.sh` | The one-off, re-runnable move of production onto the storage layout with no user data on the OS drive (see "Storage: no user data on the OS drive"). |
| `mount-data-volume.sh` | Formats (once, only a blank disk) and mounts PostgreSQL's EBS volume by label at `/srv/vtt-pgdata`; run by `harden-host.sh`. |
| `imds-guard.sh`, `vtt-imds-guard.service` | Only production's server container may reach the instance metadata service (the box role); installed by `harden-host.sh`, applied at every boot before Docker. |
| `tofu/` | The OpenTofu config for the box itself (instance, security group, elastic IP, budget alert, in `backups.tf` the backup bucket, the box's IAM role and the EBS snapshot policy, and in `media.tf` the media bucket, the role's media policy and PostgreSQL's data volume) the Lightsail server that can replace the box (`lightsail.tf`, off by default) and the domain's DNS records in Cloudflare, its S3 state backend (`backend.tf`) and `state-bootstrap/`, the one-time config that creates the state bucket (see "OpenTofu state"). |

The poller is a systemd timer rather than Watchtower: no Docker socket handed to a container, no third-party image, and
it is limited to the project's own `ghcr.io/jlcodesource/*` images by construction (it names `server` only; Mailpit is
pinned and never pulled).

## URLs

The box's address is `tofu output public_ip` (an Elastic IP, so it survives restarts).

| What | URL | Notes |
| --- | --- | --- |
| Edge (test data), HTTPS | `https://edge.vtt-transcribe.co.uk` | Once DNS and certificates are in (below). Always in maintenance: it shows the maintenance page and answers `/health`. |
| Production hostname | `https://vtt-transcribe.co.uk` | The production stack (see "Production"), open to users once configured; 502 until it is configured and running. `www` redirects to it. |
| Server health | `https://edge.vtt-transcribe.co.uk/health` | `GET /health` reports `version`, `core_version` and `build.server_sha` / `build.core_sha`. |
| Server, debug | `http://localhost:8000` through an ssh tunnel | See "Debugging through an ssh tunnel". |
| Mailpit (every email the server sends) | `http://127.0.0.1:8025` **on the box** | Loopback only: `ssh -L 8025:127.0.0.1:8025 ubuntu@<ip>`, then open `http://localhost:8025`. |

Edge is reachable only through Caddy. Ports 80 and 443 belong to Caddy, which fronts both edge and production.
Port 8000 (and 8080) is not open in the AWS security group, and the server's port is published on the box's loopback
only (`127.0.0.1:8000`), so it is not reachable from the internet at all. Caddy reaches the server on the compose
network. Nothing in `.env` can widen that binding.

## DNS and certificates

The domain `vtt-transcribe.co.uk` is registered at Cloudflare, which is also its DNS host. The records are code
(`tofu/main.tf`, the pinned `cloudflare/cloudflare` provider; the zone is looked up by name):

| Name | Type | Points at | Proxied |
| --- | --- | --- | --- |
| `vtt-transcribe.co.uk` | A | the Elastic IP (`aws_eip.vtt`) | no (DNS only) |
| `www.vtt-transcribe.co.uk` | A | the Elastic IP | no |
| `edge.vtt-transcribe.co.uk` | A | the Elastic IP | no |

With `dns_target = "lightsail"` all three point at the Lightsail server instead (see "Moving to Lightsail").

The API token (scope `Zone:DNS:Edit` on that one zone) is `CLOUDFLARE_API_TOKEN` in `~/.config/vtt/.env` on the machine that runs OpenTofu.
`tofu/tofu.sh` hands that file to the container (`--env-file`) when it exists; the token is never in the repo, the
config or the state. Don't print or copy that file.

**Order of operations.** Let's Encrypt must reach Caddy to prove the hostnames, so DNS comes first:

1. `./tofu.sh apply` (from the folder holding the state): creates the three records. They are DNS only, so the names
   resolve straight to the box. Check: `dig +short edge.vtt-transcribe.co.uk` shows the Elastic IP.
2. `deploy/aws-test/deploy.sh <ip>`: copies the `Caddyfile` and compose file, adds `ACME_EMAIL` to the box's `.env`, points
   `FRONTEND_URL` and `VTT_PUBLIC_URL` at `https://edge.vtt-transcribe.co.uk` (see "First deploy / refresh") and
   starts Caddy. It orders a certificate for each of the three names (the SG already lets 80/443 in from anywhere).
3. Check: `curl -sI http://edge.vtt-transcribe.co.uk` redirects (301/308) to HTTPS, `curl -sI https://edge.vtt-transcribe.co.uk/health`
   answers 200 with a `Strict-Transport-Security` header, `curl -sI https://vtt-transcribe.co.uk` answers 200 once production is up (502 before) and
   `https://www.vtt-transcribe.co.uk` redirects to the apex. `docker compose logs caddy` shows the issuance.
   Neither site sets `CORS_ORIGINS`: Caddy serves the UI and the API from one origin, so cross-origin browser access
   stays off. Add the setting to the box's `.env` only if a separate site must call the API (`*` is refused).
4. `deploy.sh` has already run `audit.sh` (it expects 80 and 443 to listen and nothing else beyond SSH); with DNS and
   certificates in, re-run it by hand if you deployed with `DEPLOY_SKIP_AUDIT=1`.
5. **Optional, later:** switch the records to proxied (orange cloud) and set Cloudflare's SSL mode to Full (strict).
   Caddy's certificates are real, so Full (strict) works. Set `proxied = true` in `main.tf` and apply. Beware that
   the server then sees Cloudflare's addresses, not the visitor's, unless Caddy is told to trust Cloudflare's ranges
   (`trusted_proxies` plus `client_ip_headers`): until that is done, per-address rate limits would key on Cloudflare.
   Renewal over HTTP-01 keeps working while proxied. The records are DNS only unless you make that change.

Certificates and their private keys live in the `caddy_data` volume (`vtt-edge_caddy_data`), which survives redeploys.
Don't delete it: Let's Encrypt rate-limits new orders.

## Debugging through an ssh tunnel

The server's port is bound to the box's loopback only, so reach it from your workstation with a tunnel (SSH is open to
`ssh_cidr`):

```bash
ssh -L 8000:127.0.0.1:8000 ubuntu@<ip>      # then open http://localhost:8000
ssh -L 8025:127.0.0.1:8025 ubuntu@<ip>      # Mailpit, http://localhost:8025
```

Requests through the tunnel reach the server directly, not through Caddy: they are seen at the Docker gateway's address,
not yours, and carry no `X-Forwarded-*` headers. That is right for debugging and wrong for anything about rate limits or
client addresses: test those through `https://edge.vtt-transcribe.co.uk`.

**One-off: closing port 8000 on an older box.** This applies only to a box built before the server was bound to loopback,
whose security group still has a rule for 8000 (`tofu plan` then shows that rule). A box created from the current
config never needs it. Two steps, in this order, each reviewed before it is applied:

1. `./tofu.sh apply` from the folder holding the state: removes the security-group rule for 8000 (read the plan first:
   it must be one in-place change to `aws_security_group.vtt`, one ingress rule fewer, and nothing replaced).
2. `deploy/aws-test/deploy.sh <ip>`: copies the new `compose.yml`, which recreates the server with the loopback-only
   binding. Then run `audit.sh <ip>`.

## First deploy / refresh

```bash
deploy/aws-test/deploy.sh <ip> [path-to-ssh-key]
```

The argument is only where to ssh to (an address is fine). The links the server puts in emails use the public hostname
instead: `PUBLIC_HOST` (default `edge.vtt-transcribe.co.uk`), so `.env` gets `https://edge.vtt-transcribe.co.uk` with no port
and no address. The values are rewritten on every run, so an older box that still has an `http://<ip>:8000` link is fixed by
the next deploy. Before DNS and the certificate work (see "DNS and certificates"), links point at a name that does not
answer yet: do the DNS step first.

The deploy takes no IP address: the AWS security group (`ssh_cidr` in the OpenTofu config) is the only IP allow-list.

Run it again whenever the config in this folder changes (it copies the files and restarts only what differs). To check:

```bash
curl -s https://edge.vtt-transcribe.co.uk/health
ssh ubuntu@<ip> 'cd vtt-edge && docker compose ps && journalctl -u vtt-edge-update.service -n 20 --no-pager'
```

## Maintenance mode

Each site has its own switch in the box's `~/vtt-edge/.env` (`on` or `off`):

| Key | Site |
|---|---|
| `VTT_MAINTENANCE_PROD` | production: `vtt-transcribe.co.uk` (and `www`, which redirects to it) |
| `VTT_MAINTENANCE_EDGE` | `edge.vtt-transcribe.co.uk` |

The intended steady state is production **open** (`VTT_MAINTENANCE_PROD=off`) and edge **in maintenance** (`VTT_MAINTENANCE_EDGE=on`),
but each is independent: production can also be put in maintenance for planned work. `make-env.sh` adds each key
only when it is missing and never changes it afterwards, so a deploy keeps whatever you chose. A box that still has the
older single `VTT_MAINTENANCE` keeps its state: the missing keys are given its value (both `on` if it said `on`), and
until the keys exist compose and the Caddyfile fall back to it. A deploy therefore never opens a site by itself. A new
box starts with both `off`.

With a site's switch `on`, Caddy answers every request on it (the API and the sign-up page included) with **503**,
`Retry-After: 3600`, `Cache-Control: no-store` and a self-contained page (inline CSS and logo, no external requests,
light and dark, readable on a phone). The page shows the vtt-transcribe logo and a short overview of what it is, with
links to the three GitHub repositories, PyPI and the in-browser web app, plus a notice for the site:

- **Edge:** titled "vtt-transcribe: test environment"; says this is the test environment and is not open to users, and
  links `https://vtt-transcribe.co.uk`. Edge is kept in maintenance, so this is its front page.
- **Production:** titled "vtt-transcribe: down for maintenance"; says it is down for maintenance, please come back later.

Both pages carry `data-vtt-maintenance` on `<body>`, which `smoke.sh` and `audit.sh` use to recognise them.

`www` still redirects to the apex, which shows the page. **`/health` is the exception:** it still reaches
the servers on both sites, so the Route 53 health checks and their alarms keep reporting the real servers (no need to
touch `monitor_production`). HSTS and the HTTP-to-HTTPS redirect are unchanged. With it `off`, the site is proxied as
before.

How it works: `compose.yml` hands `VTT_MAINTENANCE_PROD` and `VTT_MAINTENANCE_EDGE` (each falling back to
`VTT_MAINTENANCE`, then `off`) to the `caddy` container, and the `Caddyfile` passes each to the `maintenance` snippet
the site's name and the title's status text (`import maintenance {$VTT_MAINTENANCE_PROD:off} prod "down for maintenance"`;
edge passes `edge "test environment"`), which pick the page's notice and title, when
Caddy loads its config. Only the exact value `on` turns it on. A
change takes effect when Caddy is recreated, which `update.sh` does by itself: its `docker compose up -d server caddy`
recreates any container whose environment changed (a recreate takes a second or two; certificates are kept in
`caddy_data`).

**Open production to users** (edge stays in maintenance). On the box:

```bash
cd ~/vtt-edge
# Pin edge in maintenance first, so opening production never opens edge (a missing key would follow the old single VTT_MAINTENANCE):
grep -q '^VTT_MAINTENANCE_EDGE=' .env || echo 'VTT_MAINTENANCE_EDGE=on' >> .env
sed -i '/^VTT_MAINTENANCE_PROD=/d' .env && echo 'VTT_MAINTENANCE_PROD=off' >> .env
./update.sh                      # recreates caddy, as deploy.sh's update does; or wait up to 5 minutes for the timer
```

Check: `curl -sI https://vtt-transcribe.co.uk/` no longer answers 503 while `curl -sI https://edge.vtt-transcribe.co.uk/`
still does, and `/health` answers on both.

**Put production back in maintenance:**

```bash
cd ~/vtt-edge
sed -i '/^VTT_MAINTENANCE_PROD=/d' .env && echo 'VTT_MAINTENANCE_PROD=on' >> .env
./update.sh
```

**Edge** works the same with `VTT_MAINTENANCE_EDGE`; keep it `on`. To put **both** sites in or out of maintenance, set both keys.
`audit.sh` prints each site's state on its `maintenance-prod` and `maintenance-edge` lines.

## Rolling back

The poller always moves to the newest `edge`. To hold a known-good build, pin the image in the box's `.env`; the poller
then pulls that exact image (which never changes) and stays put.

1. Pick the image to hold:
   - **server:** every edge build also has an immutable tag naming its full commit: `sha-<full sha>` for the lean image and
     `edge-local-sha-<full sha>` for the `--extra local` one. The commit is in the run's `Edge images` workflow on GitHub, or
     in `/health` (`build.server_sha`) and the journal (`running server: <image> ...`). Then
     `SERVER_IMAGE=ghcr.io/jlcodesource/vtt-transcribe-server:sha-<full sha>`.
     (The core is built into the server image, so rolling the server back rolls the core back with it.)
2. On the box, add that line to `~/vtt-edge/.env`.
3. `cd ~/vtt-edge && ./update.sh`.

To go back to following `edge`, delete those lines and run `./update.sh`. Data lives in named volumes
(`vtt-edge_data`, `_models`, `_jobs`, `_uploads`) and survives all of this.

## Image clean-up

Every poller run ends with `prune-images.sh`, so old edge builds and old releases don't fill the box's disk (`docker image prune` only removes dangling images, never old
tagged ones). It runs inside `update.sh`'s lock, after edge and production are updated, so it never removes anything
while an update is pulling. It keeps:

- **every image a container uses**, running or stopped: edge's server (an `edge-local` tag or a `SERVER_IMAGE` pin), production's server and database, Mailpit and Caddy;
- **the pins** the compose files (`image:` lines) and scripts (`*IMAGE=` assignments) name: `amazon/aws-cli` and
  `alpine` for the backup and monitor timers, Mailpit, Caddy and `postgres`. They are read from those files on the box,
  so bumping a pin needs no second edit;
- **production's rollback image**: the release in `.release.env` and the two newest `<version>-local` tags of our server
  image, so the release before the current one is still on the box when a rollback is applied.

Everything else is removed (by tag, or by id when untagged). Removal is never forced: Docker refuses an image a container
started using in the meantime, and the run logs it as a warning. A failed clean-up prints `WARN: image clean-up failed`
in `journalctl -u vtt-edge-update.service` but does not fail the unit, so it does not raise the `UpdateFailed` alarm.
An older edge build is gone once nothing runs it: rolling edge back to a sha tag (above) pulls it again.

`prune-images.sh` reaches the box with `deploy.sh`, like the other scripts.

## Trusted proxy (forwarded headers)

Per-address rate limits key on the client address, so the server must believe `X-Forwarded-For` only from the reverse
proxy. `compose.yml` puts `server` and `caddy` on the `edge` network (`172.31.40.0/24`), fixes Caddy at `172.31.40.10`
and sets the server's `FORWARDED_ALLOW_IPS` to exactly that address (never `*`). A client on the loopback debug port (an ssh
tunnel) is seen at its own address, and a forged header from it is ignored. Caddy's `reverse_proxy` discards an incoming
`X-Forwarded-For` from an untrusted client and sets it to the client's address (it only keeps one from `trusted_proxies`,
which is left unset: never add it to the `Caddyfile`). Tests:
`tests/test_edge_compose.py` (the config) and `tests/test_api/test_proxy_address.py` (two clients, separate budgets; a
spoofed header from a non-proxy address is ignored).

## SSH and port allow-list

The security group `vtt-temp` (see `tofu/main.tf`) is the outer firewall, and `ufw` on the host (see "Host hardening")
is a second layer. Docker publishes ports around `ufw`, so the group stays the real gate for published ports, and
compose publishes only the intended ones (everything else, like Mailpit's UI, binds `127.0.0.1`).

- **SSH (22)** is limited to `ssh_cidr` in `tofu/terraform.tfvars` (the operator's own `x.x.x.x/32`). It has no default and
  `0.0.0.0/0` is refused. If that address changes, edit the value and run `./tofu.sh apply`.
- **80 and 443** are open to the world: Caddy listens on them (HTTP redirects to HTTPS; certificates are ordered over 80/443).
- **8000 and 8080 are closed.** The edge server is reached only through Caddy; for debugging use an ssh tunnel
  (see "Debugging through an ssh tunnel"). A rule for either port in `tofu/main.tf` is refused by
  `tests/test_tofu_hardening.py`, and an open or widely-bound 8000 fails the audit.
- Anything that changes the group, or the instance, is a `tofu apply`: read the plan first.
- **Why the instance has `ignore_changes = [ami, user_data]`:** the Ubuntu AMI is looked up as "latest", so whenever
  Canonical publishes a new image `tofu plan` wants to *replace* the running box, which would destroy its data. The
  lifecycle rule stops that; the OS is kept current by unattended-upgrades. Never apply a plan that shows
  `aws_instance.vtt must be replaced` unless you mean to rebuild (`./tofu.sh apply -replace=aws_instance.vtt`).

The OpenTofu state lives in a private S3 bucket (see "OpenTofu state" below). `terraform.tfvars` and `backend.hcl` stay in
`deploy/aws-test/tofu/`, untracked: keep a copy of them elsewhere (a password manager is fine).

## OpenTofu state

The state records the box, so losing it means OpenTofu would try to build a second one. It lives in a private S3 bucket
`vtt-tofu-state-<AWS account id>`, made once by `deploy/aws-test/tofu/state-bootstrap/`:

- Versioning on (every apply keeps the previous state; versions expire 90 days after they are replaced), SSE-S3 (AES256),
  all public access blocked, a policy that refuses non-TLS requests, ACLs off, and `prevent_destroy`.
- `backend.tf` points the main config at it, with OpenTofu's own S3 lock file (`<key>.tflock`, no DynamoDB) and
  `encrypt = true`. Bucket, key and region are **not** committed: they come from `backend.hcl` (git-ignored; copy
  `backend.hcl.example`).
- `tofu.sh` refuses `plan`/`apply`/`destroy` unless it finds a local `terraform.tfstate` **or** an S3 backend that
  `init` has configured (`.terraform/terraform.tfstate`). `NEW_BOX=1` still overrides it.
- The bootstrap has its own tiny local state (`state-bootstrap/terraform.tfstate`: one bucket and its settings,
  git-ignored). Back that file up once. If it is lost, nothing is: `tofu import` the bucket back (below).

All commands below run from the repo root (use the same terminal throughout: `BK` is a shell variable). `tofu.sh` wraps the pinned OpenTofu container for the main config; for the
bootstrap use the same container by hand (it needs AWS credentials, mounted read-only):

```bash
boot() { docker run --rm -t --user "$(id -u):$(id -g)" -v "$PWD/deploy/aws-test/tofu/state-bootstrap":/w -w /w -v "$HOME/.aws":/aws:ro \
  -e AWS_SHARED_CREDENTIALS_FILE=/aws/credentials -e AWS_CONFIG_FILE=/aws/config -e AWS_PROFILE -e AWS_REGION \
  -e TF_DATA_DIR=/w/.terraform ghcr.io/opentofu/opentofu:1.13.9 "$@"; }
```

### One-off migration: from local state to the S3 backend

Applies only to a box whose OpenTofu state is still a local `terraform.tfstate` file (it was created before the S3
backend existed). A new setup follows "On a new workstation" below instead: create the bucket (step 2), write
`backend.hcl` (step 3) and run `init -backend-config=backend.hcl`; there is no local state to migrate. Run the steps in
order. The bucket does not exist until step 2, and the live state does not move until step 5.

1. **Back up first.** Copy the live state, its backup and the variables out of the old state folder to a dated folder that is
   not in any repo (and ideally also off this machine):

   ```bash
   BK=~/vtt-state-backup-$(date +%F); mkdir -p "$BK"
   OLD=<old-state-folder>    # the folder that holds the live terraform.tfstate today
   cp -a "$OLD"/terraform.tfstate* "$OLD"/terraform.tfvars "$BK"/
   ```

2. **Create the bucket** (the bootstrap; creates one S3 bucket and its settings):

   ```bash
   boot init
   boot plan        # read it: one bucket, versioning, encryption, public-access block, lifecycle, policy, ownership
   boot apply
   boot output      # prints bucket and region
   ```

   Keep `deploy/aws-test/tofu/state-bootstrap/terraform.tfstate` safe (copy it into the backup folder from step 1).

3. **Say where the state goes.** `cd deploy/aws-test/tofu && cp backend.hcl.example backend.hcl`, then `cd ../../..` and put in the `bucket`
   and `region` from step 2 (the `key` can stay `aws-test/terraform.tfstate`).

4. **Bring the live files into this folder** (still untracked), so `init` can find the local state to migrate. Make
   sure the `main.tf` in `$OLD` matches the repo's (`diff` them): the repo copy is the one to keep.

   ```bash
   cp "$BK"/terraform.tfstate "$BK"/terraform.tfvars deploy/aws-test/tofu/
   ```

5. **Migrate.** Answer `yes` when OpenTofu asks to copy the existing state to the new backend:

   ```bash
   deploy/aws-test/tofu/tofu.sh init -backend-config=backend.hcl -migrate-state
   ```

6. **Verify.** The migration itself must change nothing on AWS: the plan must say "No changes" (it needs
   `~/.config/vtt/.env`, the Cloudflare token, present). If the DNS records were never applied from this config, the plan
   shows exactly the three Cloudflare A records to add (apex, `www`, `edge`) and nothing to change or destroy on AWS.
   If it shows anything else, stop and do not apply.

   ```bash
   deploy/aws-test/tofu/tofu.sh plan
   deploy/aws-test/tofu/tofu.sh state list     # the instance, security group, Elastic IP, budget...
   ```

7. **Retire the local copies.** The backup from step 1 is the old local state: keep it. Then remove the stale local files
   so nothing uses them by mistake (`rm deploy/aws-test/tofu/terraform.tfstate*`; leave `terraform.tfvars` and `backend.hcl`),
   and run `plan` once more. From here, `$OLD` is no longer used for state.

### On a new workstation (or after losing the old one)

1. Clone the repo, install Docker, and set up AWS credentials (`~/.aws`) for the same account.
2. Find the bucket name: `vtt-tofu-state-<account id>` (the account id is `aws sts get-caller-identity`, or `aws s3 ls`).
   Create `deploy/aws-test/tofu/backend.hcl` from `backend.hcl.example` with it.
3. Restore `terraform.tfvars` from your backup (or recreate it from `terraform.tfvars.example`; it holds `ssh_cidr` and similar, not state).
4. `deploy/aws-test/tofu/tofu.sh init -backend-config=backend.hcl`, then `tofu.sh plan` (expect no changes).

Other recoveries:

- **Bad apply, want the previous state back:** the bucket is versioned. `aws s3api list-object-versions --bucket <bucket>
  --prefix aws-test/terraform.tfstate`, then copy the wanted version over the current one with `aws s3api copy-object`
  (or download it and `tofu.sh state push`). Old versions are kept for 90 days.
- **Stuck lock** (a crashed run left `aws-test/terraform.tfstate.tflock`): `tofu.sh force-unlock <lock id>` (the id is in the
  error), only after checking no other run is active.
- **Bootstrap state lost:** in `state-bootstrap/`, `boot init`, `boot import aws_s3_bucket.state vtt-tofu-state-<account id>`,
  then `boot plan`/`boot apply` to re-attach the settings. The bucket itself is untouched.

## Host hardening

One script, `harden-host.sh` (no arguments), does all of this on the box, as root. It runs from two places: OpenTofu's
`user_data` on first boot (a fresh box, `NEW_BOX=1`, comes up hardened with no manual step; the script and its config
files are embedded in `user_data`) and `deploy.sh` (the existing box: `user_data` has `ignore_changes`, so it never
re-runs there). It is idempotent and the only way these are set (never by hand). AWS-side rules stay in OpenTofu.

| What | How |
| --- | --- |
| SSH | The `sshd-hardening.conf` drop-in: key-only logins, no root login. Validated with `sshd -t` before sshd is reloaded, and removed again if sshd rejects it. |
| Firewall | `ufw` deny incoming; `ufw limit 22/tcp` from anywhere (rate limited, fail2ban behind it); 80 and 443 open (Caddy). No address and no rule for any other port: the security group is the only IP allow-list (so a changed home IP is one `tofu apply`, never a ufw lock-out), and Docker-published ports bypass `ufw` anyway, so the group gates them. |
| Updates | `unattended-upgrades` installed, `20auto-upgrades` refreshes lists and installs security updates daily. |
| Brute force | `fail2ban` with an `sshd` jail (systemd backend; 5 failures in 10 min, 1 h ban). |
| Swap | A 2 GB `/swapfile` (`SWAP_SIZE` to change), created once, `swapon`ed and kept in `/etc/fstab`. |
| Docker logs | `/etc/docker/daemon.json`: `json-file`, 10 MB x 3 files per container. Docker restarts once, when the file changes; the setting reaches existing containers when they are recreated. |

## Production

The production stack runs **beside** edge on the same box, from `deploy/aws-test/`: its own compose project (`vtt-prod`,
`compose.prod.yml`), its own storage (PostgreSQL on its own EBS volume, uploads in the S3 media bucket, and Docker volumes
`vtt-prod_models` and `vtt-prod_jobs`, the processing cache; see "Storage: no user data on the OS drive"), its own generated secrets
and a pinned **release** image, not `edge`. `https://vtt-transcribe.co.uk` goes to it through the same Caddy; `www`
redirects there. Edge and its data are untouched.

- **PostgreSQL, not SQLite.** The server supports it (asyncpg is a dependency, and the main `docker-compose.yml` runs the
  same URL), its data lives on its own encrypted volume (not the root disk), and it is what the nightly backup dumps. It sits
  on the stack's default network (`172.31.42.0/24`), publishes no port, and is capped at 192m (`memory-budget.yml`).
- **Image:** `ghcr.io/jlcodesource/vtt-transcribe-server:<version>-local` (the `-local` variant carries the transcription
  model; model `base`, server capped at 1100m). The tag is `VTT_SERVER_TAG` in `prod-release.env`, the only place it is written.
- **Secrets and mail:** `make-env.sh` generates `PROD_SECRET_KEY`, `PROD_SESSION_SECRET`, `PROD_ENCRYPTION_KEY` and
  `PROD_POSTGRES_PASSWORD` in the box's `.env`, different from edge's (the session secret must be at least 32 characters and
  is required because production runs with `ENVIRONMENT=production`), and adds empty placeholders `PROD_SMTP_HOST`,
  `PROD_SMTP_USER`, `PROD_SMTP_PASSWORD`, `PROD_SMTP_FROM` (port 587 and STARTTLS preset). The container gets only these `PROD_*`
  values (no `env_file`), never edge's secrets or Mailpit.
  The optional `PROD_GOOGLE_*` and `PROD_GITHUB_*` sign-in settings are added empty the same way (see "Sign-in with Google and GitHub").
- **Network:** Caddy has a second fixed address (`172.31.41.10` on the `prod` network, subnet `172.31.41.0/24`); the
  production server is the only other member, under the alias `prod-server`, and its `FORWARDED_ALLOW_IPS` is exactly that
  address. Edge's server is not on this network, so it cannot reach production's. The server has fixed addresses
  (`172.31.41.20` there, `172.31.42.20` on the default network): the only containers the IMDS guard lets reach the role.
- **Not started until configured.** `update-prod.sh` prints `SKIP production: set in .env: ...` (and exits 0) while
  `PROD_SMTP_HOST` or `PROD_SMTP_FROM` is empty, so Caddy answers 502 for the apex and nothing runs on made-up mail settings.
  It also prints `SKIP production: storage not migrated yet` until `PROD_MEDIA_BUCKET` is set in `.env` (the running
  stack is left alone). On a new box the bucket comes from `tofu output media_bucket` (see "First-time production setup");
  on a box that started on Docker volumes, `migrate-prod-storage.sh` writes it (see "One-off: moving an existing
  production onto this layout").

### Sign-in with Google and GitHub

Optional. Production can offer "Sign in with Google" and "Sign in with GitHub" beside email and password. Each provider is
off until **both** its client ID and secret are set; the sign-in page (`GET /oauth/providers`) lists only the providers that
are on, so with none set it shows email and password only. Production starts either way: `update-prod.sh` does not require
these settings. A person who signs in with a provider for the first time gets an account **waiting for approval**, like any
registration; only an email the provider has verified is accepted. **Edge stays password-only:** it reads no `GOOGLE_*` or
`GITHUB_*` variable (the `PROD_*` ones in the shared `.env` are read by production alone) and the apps below are registered for
production's address alone.

**The URLs to register** (the server builds them from the public address Caddy forwards, plus the route
`/oauth/callback/<provider>`):

| Provider | Field | Value |
| --- | --- | --- |
| Google | Authorised redirect URI | `https://vtt-transcribe.co.uk/oauth/callback/google` |
| GitHub | Authorization callback URL | `https://vtt-transcribe.co.uk/oauth/callback/github` |

They must match character for character: `https`, no `www`, no trailing slash.

**1. Create the Google app** (Google Cloud console, <https://console.cloud.google.com/>):

1. Pick or create a project for vtt-transcribe.
2. Open "APIs & Services" > "OAuth consent screen" (or "Google Auth Platform"). Choose user type "External", name the app
   `vtt-transcribe`, set a support email and a developer contact email, and add `vtt-transcribe.co.uk` as an authorised
   domain. The scopes are the defaults (`openid`, `email`, `profile`): the server asks for nothing else.
3. Publish the app ("Publish app" / publishing status "In production"). While it is "Testing", only the test users you list
   can sign in.
4. Open "APIs & Services" > "Credentials" > "Create credentials" > "OAuth client ID". Application type "Web application",
   name `vtt-transcribe production`. Leave "Authorised JavaScript origins" empty. Under "Authorised redirect URIs" add
   `https://vtt-transcribe.co.uk/oauth/callback/google`, then "Create".
5. Copy the client ID and the client secret from the dialog (the ID also stays in the console; copy the secret now).

**2. Create the GitHub app** (an OAuth App, <https://github.com/settings/developers>; use an organisation's settings instead if
the organisation should own it):

1. "OAuth Apps" > "New OAuth App".
2. Application name `vtt-transcribe`, Homepage URL `https://vtt-transcribe.co.uk`, Authorization callback URL
   `https://vtt-transcribe.co.uk/oauth/callback/github` (GitHub accepts one URL per app). Leave "Enable Device Flow" off.
3. "Register application". Copy the Client ID, then "Generate a new client secret" and copy it at once (GitHub shows it once).

**3. Put the values on the box** (nothing goes in the repo, in chat or in shell history). It prompts for each
value on the box (`read -rsp` does not echo the secrets), appends the lines to `~/vtt-edge/.env`, and applies them. Run it
once per provider you want; leave a provider out to keep it off:

```bash
ssh -t ubuntu@<ip> 'cd ~/vtt-edge && read -rp "Google client ID: " id && read -rsp "Google client secret: " secret && echo \
  && printf "PROD_GOOGLE_CLIENT_ID=%s\nPROD_GOOGLE_CLIENT_SECRET=%s\n" "$id" "$secret" >> .env && unset id secret && ./update.sh'
ssh -t ubuntu@<ip> 'cd ~/vtt-edge && read -rp "GitHub client ID: " id && read -rsp "GitHub client secret: " secret && echo \
  && printf "PROD_GITHUB_CLIENT_ID=%s\nPROD_GITHUB_CLIENT_SECRET=%s\n" "$id" "$secret" >> .env && unset id secret && ./update.sh'
```

`make-env.sh` left empty `PROD_GOOGLE_*` and `PROD_GITHUB_*` lines; the appended line wins, as docker compose and the audit
both use the last value, and later runs of `make-env.sh` never overwrite it. `./update.sh` recreates the server with the new
settings. To turn a provider off again, append an empty `PROD_GOOGLE_CLIENT_ID=` (or the GitHub one) and run `./update.sh`.

**4. Check:** `curl -s https://vtt-transcribe.co.uk/oauth/providers` lists the providers that are on, then try each sign-in
in a private window: a new person arrives in the admin list as pending. `deploy/aws-test/audit.sh <ip>` runs `prod-oauth`,
which fails if a client ID is set without its secret (the server would leave that provider off without a word). It reads the
values but prints only whether each is set, and the two secrets are part of the check that none is baked into an image.

## Storage: no user data on the OS drive

Production keeps no user data on the box's root volume. The root disk holds the OS, Docker images, the model download
and a short-lived processing cache, nothing else.

| Data | Where | Kept |
| --- | --- | --- |
| Uploaded audio (the only file a job keeps) | S3 bucket `vtt-media-<account id>` (`tofu/media.tf`), `users/<user id>/jobs/<job id>/input.<ext>` | until the job is deleted, expires or its account is deleted (the app deletes it); the noncurrent copy then 7 more days |
| Transcripts, every version, accounts, keys | PostgreSQL on its own encrypted gp3 EBS volume (5 GB, `pg_volume_gb`), mounted at `/srv/vtt-pgdata` | as the app's retention says |
| Processing cache | Docker volume `vtt-prod_jobs` (root disk), `VTT_DATA_DIR` | a finished job drops its copy; the server's sweep trims the rest after an hour |

- **Media bucket:** private, SSE-S3, versioned, ACLs off, TLS-only, `prevent_destroy`. Noncurrent versions expire after 7 days,
  expired delete markers are removed and stray multipart uploads aborted after a day; current objects never expire by rule
  (the app's retention decides). The server (`VTT_MEDIA_STORE=s3`, `VTT_MEDIA_BUCKET`) reads, writes and deletes them with
  the box role: the inline policy `vtt-box-media` allows list, get, put and delete under `users/` and nothing else. Without
  `s3:DeleteObjectVersion` the box can never destroy the noncurrent copies, so a bug or a compromised box loses at most what
  7 days would.
- **Data volume:** `aws_ebs_volume.pgdata`, encrypted with the account's AWS-managed EBS key, tagged `vtt-backup = daily`
  (so the snapshot policy covers it too), `prevent_destroy`. `mount-data-volume.sh` finds it by its label `vtt-pgdata`,
  formats it only when it is the one blank disk (no partitions, no filesystem, no signature; two blank disks are refused),
  mounts it from `/etc/fstab` (`nofail`) and creates `/srv/vtt-pgdata/pgdata` only on the mounted volume.
  `compose.prod.yml` binds that folder with `create_host_path: false`, so an unmounted volume stops the database instead
  of starting an empty one on the root disk. To grow it: raise `pg_volume_gb`, apply, then `sudo resize2fs` on the box.
- **The role and containers (IMDS guard):** the box's metadata service answers up to 2 network hops (the Ubuntu AMI's
  default, pinned in `main.tf`), so every bridged container could otherwise fetch the role's credentials. `imds-guard.sh`
  (installed by `harden-host.sh` as `/usr/local/sbin/vtt-imds-guard`, reapplied at every boot by `vtt-imds-guard.service`
  before Docker starts) sends container traffic to `169.254.169.254` through a `VTT-IMDS` chain in `DOCKER-USER` that
  returns only for the production server's two fixed addresses and drops the rest: edge, Caddy, Mailpit and both databases
  cannot reach the role. The host's own AWS CLI runs (backup, monitor) use the host network and are untouched.
- **Backups** hold the database only (see "Backups and restore"): the audio is already off the box, versioned, and deleted
  with its job; copying it into 30-day backups would keep a deleted user's audio a month longer than the bucket does.
- **Audit:** `user-data-off-root` and `imds-guard` (see "Security audit").
- **Cost (London, list prices):** the 5 GB gp3 volume about USD 0.46 a month, its incremental snapshots cents; S3 Standard about
  USD 0.024 per GB-month (cents at today's size); requests, IAM and the AWS-managed key free. About **USD 0.5 a month** now.

### One-off: moving an existing production onto this layout

Applies only to a box whose production stack was set up earlier with its database and uploads in Docker volumes on the OS
drive (`vtt-prod_pgdata`, `vtt-prod_data`, `vtt-prod_uploads`). A box set up on the current layout (the media bucket and
data volume from the start) never runs this: skip to "First-time production setup". `audit.sh` shows which case a box is
in: `user-data-off-root` fails with `old volumes still hold data` until the migration and its `--cleanup` are done.

Run the steps in order. Each says what to check before the next.

1. **Back up first**, with the scripts the box runs today (they still archive the old volumes):
   `ssh ubuntu@<ip> 'sudo systemctl start vtt-edge-backup.service && cat ~/vtt-edge/backup-state/last-success'`.
   The daily EBS snapshot of the root volume is a second copy.
2. **Release the server code** with the S3 media store (server 0.4.0 or later): tag the release and wait for
   `ghcr.io/jlcodesource/vtt-transcribe-server:<version>-local`. Then merge a PR that sets `VTT_SERVER_TAG=<version>-local`
   in `prod-release.env`. Production does not move yet: the new `update-prod.sh` holds it back until step 5 (after step 4),
   and the box still runs the old `update-prod.sh`, which only upgrades the image on the old layout until then.
3. **OpenTofu** (it creates billable resources, so review first): `cd deploy/aws-test/tofu && ./tofu.sh init -backend-config=backend.hcl && ./tofu.sh plan`.
   Read it: exactly **10 to add, 0 to change, 0 to destroy** (the media bucket and its 6 settings, the role policy
   `vtt-box-media`, the data volume and its attachment). Anything else: stop. Then `./tofu.sh apply`, and
   `./tofu.sh output media_bucket`.
4. **`deploy/aws-test/deploy.sh <ip>`**: ships the new scripts; `harden-host.sh` installs the IMDS guard and formats and mounts
   the data volume. `update-prod.sh` now prints `SKIP production: storage not migrated yet` and leaves the running stack alone.
   Check: `ssh ubuntu@<ip> 'findmnt /srv/vtt-pgdata && sudo iptables -S VTT-IMDS'`, then `deploy/aws-test/audit.sh <ip>`:
   `imds-guard` passes, `user-data-off-root` fails (not migrated yet), everything else as before.
5. **Migrate** on the box: `ssh ubuntu@<ip>`, then `cd ~/vtt-edge && ./migrate-prod-storage.sh`. It holds the update lock,
   stops the server, records every table's row count, syncs each job folder to the bucket and verifies every file and size,
   copies PostgreSQL's data directory onto the volume, writes `PROD_MEDIA_BUCKET`, brings production up on the new layout
   with `update-prod.sh` and compares the row counts. It ends with `MIGRATED`. If it stops anywhere, read the message and
   run it again: every step is skipped or redone safely, and the old volumes are untouched.
6. **Check:** `curl -s https://vtt-transcribe.co.uk/health` (`version` is the new release; `/health` answers even in maintenance),
   `deploy/aws-test/audit.sh <ip>` (`user-data-off-root` now fails only on `old volumes still hold data`), and a backup
   plus the drill: `sudo systemctl start vtt-edge-backup.service && ./restore-prod-backup.sh` (`RESTORE OK`).
7. **Clean up** (permanently deletes the old `vtt-prod_pgdata`, `vtt-prod_data` and `vtt-prod_uploads` volumes; the root
   volume's snapshots keep them 7 more days): `./migrate-prod-storage.sh --cleanup`, then `audit.sh` again: all pass.

**Rolling back before step 7:** the old volumes are intact. Stop production (`docker compose -p vtt-prod down`), deploy the
`deploy/aws-test` folder from before the layout change (check out the commit before it and run its `deploy.sh`), revert the
`prod-release.env` PR, delete `PROD_MEDIA_BUCKET` from `.env` and run `./update.sh`: production comes back on the old
volumes as it was at step 5 (uploads made since then are only in the bucket).

### First-time production setup

For a new box, or one with no production yet. Run the steps in order.

1. Apply the OpenTofu config (`tofu.sh apply`: it creates the media bucket and the data volume), then
   `deploy/aws-test/deploy.sh <ip>` as for edge (see "First deploy / refresh"). It ships the production files, mounts the data
   volume and adds the `PROD_*` lines to the box's `.env`. Production is skipped, as above. Put the bucket name from
   `tofu output media_bucket` into `.env` as `PROD_MEDIA_BUCKET`.
2. On the box, fill in real SMTP in `~/vtt-edge/.env` (`PROD_SMTP_HOST`, `PROD_SMTP_FROM`, and `PROD_SMTP_USER` /
   `PROD_SMTP_PASSWORD` if the relay needs a login). Nothing in the repo holds them. The sign-up confirmation link, approvals and job
   notifications are all sent through this relay.
3. `cd ~/vtt-edge && ./update.sh` (or wait up to 5 minutes for the timer). It pulls the pinned release, creates the volumes
   (handing them to the server's user), and starts the database and server, waiting for their health checks.
4. Check: `docker compose -f compose.prod.yml --env-file .env --env-file .release.env ps`,
   `curl -s https://vtt-transcribe.co.uk/health` (`version` is the pinned release).
5. Create the first administrator. A new production has none, and without one every sign-up waits as pending and nobody is
   told (the server logs a warning, and `prod-admin` fails in the audit). Sign up at `https://vtt-transcribe.co.uk` with the
   address that will administer it (with email configured, the sign-up emails a link and the person sets the password when
   confirming it; or sign in with Google or GitHub, if enabled), then on the box:

   ```bash
   cd ~/vtt-edge
   docker compose -p vtt-prod exec -T server python -m vtt_server.manage approve EMAIL
   docker compose -p vtt-prod exec -T server python -m vtt_server.manage promote EMAIL
   ```

   `approve` accepts the waiting sign-up and `promote` grants administrator rights (promoting also approves, so `promote` alone is enough). Sign in again to see the admin page.
   From then on, new sign-ups appear there as pending and each active administrator gets an email about them.
6. Run `deploy/aws-test/audit.sh <ip>`: `prod-admin` passes once an active administrator exists.

### Upgrading and rolling back

**Upgrade** = a PR that changes the one line in `deploy/aws-test/prod-release.env` (for example to `0.5.0-local`), merged to
`main`. **Rollback** = revert that PR. Either way the box applies it with no manual step: every 5 minutes `update.sh`
runs `update-prod.sh`, which

1. fetches that one line from `main` (`raw.githubusercontent.com`) and accepts only `<version>-local`: a bad or hostile file
   can name nothing but a release of our own image, because the repository part is fixed in `compose.prod.yml`;
2. pulls the image **before** replacing anything, so a missing or broken tag leaves the running production untouched
   (the run fails, the unit shows it in `journalctl -u vtt-edge-update.service`);
3. records it in `.release.env` and runs `up -d --wait` for `db` and `server`.

If GitHub cannot be reached, the last applied tag keeps running. Why this mechanism: the box needs no git checkout, no
credentials and no new daemon, the trust is the same as for edge (what is merged to `main` is applied), and a PR on one
line is the review and the audit trail. A release tag is not strictly immutable on GHCR; for that, pin a digest by hand
(`@sha256:...` is accepted by the audit but not by the updater).

**Data and upgrades.** A release that migrates the database changes it forward; a rollback of the image does **not** roll
the data back. Take a backup first when an upgrade includes a schema change (`sudo systemctl start vtt-edge-backup.service`, see
"Backups and restore"); the data rolls back only by restoring one.

**Stop production** without touching edge: `docker compose -f compose.prod.yml --env-file .env --env-file .release.env down`
(add `-v` to delete its data). The poller starts it again within 5 minutes: to keep it down, also empty `PROD_SMTP_HOST`.

## Moving to Lightsail

A Lightsail server with the same 2 vCPU and 2 GB costs about half the EC2 box, because its price includes the disk, the
address and the traffic. `tofu/lightsail.tf` builds one **beside** the EC2 box; nothing exists until `lightsail_enabled = true`,
and DNS moves only with `dns_target = "lightsail"`. The memory limits are the same (see "What fits in 2 GB"). Not yet done on the
live box: expect to read each check, not to paste the whole page.

What differs on Lightsail:

- **AWS access.** An instance role cannot be attached, so the server uses two AWS users' keys, kept in its `.env` only:
  `vtt-lightsail-media` (`PROD_MEDIA_AWS_*`, the app: media and nothing else) and `vtt-lightsail-ops` (`OPS_AWS_*`, the host:
  backups and metrics). Each has exactly the box role's rights and works **only from the server's static address**, so a
  stolen key is useless elsewhere. `VTT_AWS_AUTH=keys` in `.env` turns this on; without its keys nothing falls back.
- **CPU.** Like a t3, the plan has a 20% baseline per vCPU and saves up burst capacity. When that runs out the server is held to
  the baseline, and a local job then takes several times longer.
- **Snapshots.** Lightsail's own daily snapshots (7 kept) replace the DLM policy.

**Standby.** `VTT_STANDBY=on` in `.env` says another box is the live one. It holds back production, the nightly backup, the metrics
and Caddy. **It protects users' audio:** both boxes use one media bucket, and the server's orphan sweep deletes the media of every
job its own database does not know, so production must never run on an empty or stale database. A keys box starts on
standby and no deploy changes it. **Exactly one box may have it `off`, and the old one goes `on` first.**

### 1. Build it (users notice nothing)

`<old>` is the EC2 box's address, `<new>` the Lightsail server's.

1. Ship the current scripts to the EC2 box, which must know about standby: `deploy/aws-test/deploy.sh <old>`. All audit checks pass.
2. In `terraform.tfvars` set `lightsail_enabled = true`, then `./tofu.sh plan`. Expect exactly **11 to add, 0 to change, 0 to
   destroy**. Anything else: stop. Then `./tofu.sh apply` (billing starts; both boxes are paid for until step 4) and
   `./tofu.sh output lightsail_ip`.
3. Turn on daily snapshots for the data disk (the console cannot):
   `aws lightsail enable-add-on --region eu-west-2 --resource-name vtt-pgdata --add-on-request 'addOnType=AutoSnapshot,autoSnapshotAddOnRequest={snapshotTimeOfDay=03:00}'`.
4. Wait for the first boot, then deploy. The audit is passed over because production is not configured yet:

   ```bash
   ssh ubuntu@<new> cloud-init status --wait
   VTT_AWS_AUTH=keys DEPLOY_SKIP_AUDIT=1 deploy/aws-test/deploy.sh <new>
   ssh ubuntu@<new> 'grep VTT_STANDBY vtt-edge/.env; findmnt /srv/vtt-pgdata'     # on, and mounted
   ```

5. Copy production's settings across. It must be the **same** `PROD_ENCRYPTION_KEY`, or users' stored API keys cannot be read.
   This sends them from box to box through your machine without writing them to it:

   ```bash
   ssh ubuntu@<old> "grep '^PROD_' vtt-edge/.env" | ssh ubuntu@<new> 'cd vtt-edge && umask 077 &&
     { grep -v "^PROD_" .env; grep "^PROD_MEDIA_AWS_" .env; cat; } > .env.next && mv .env.next .env'
   ```

6. Make an access key for each user (`aws iam create-access-key --user-name vtt-lightsail-media`, then `vtt-lightsail-ops`, or in the
   IAM console) and type them into `~/vtt-edge/.env` on the new server. The secret is shown once: keep it nowhere else.
   Set `VTT_MAINTENANCE_EDGE=on` there too, as on the old box.

### 2. Try it

On the new server, from `~/vtt-edge`:

1. **Backups can be read and restored** (the ops key): `./restore-prod-backup.sh` ends with `RESTORE OK`.
2. **Media can be read** (the media key): this lists up to three users' folders.

   ```bash
   ( . ./box-lib.sh
     AWS_ACCESS_KEY_ID=$(env_value .env PROD_MEDIA_AWS_ACCESS_KEY_ID)
     AWS_SECRET_ACCESS_KEY=$(env_value .env PROD_MEDIA_AWS_SECRET_ACCESS_KEY)
     export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY
     aws_cli "" s3 ls "s3://$(env_value .env PROD_MEDIA_BUCKET)/users/" | head -3 )
   ```

3. **A real job is fast enough.** Give edge production's memory while production is not there (undone when its container is next
   recreated): `docker update --memory 1100m --memory-swap 2200m vtt-edge-server-1`. Then open the tunnel (see "Debugging through an
   ssh tunnel") and run a 10-minute recording, `engine=local` with diarization, as the test account. The EC2 box took 598 s.
   Run it three times and watch the CPU graph in the Lightsail console: if it is much slower, or the burst capacity falls quickly,
   stop here. DNS never moved, so nothing needs undoing.

### 3. Cut over (some minutes of downtime)

Pick a quiet time: the maintenance page is up from the first step to the last. The `vtt-box-silent` alarm may fire in between.

1. **Old box:** put production in maintenance (see "Maintenance mode"). Then hand over: standby first, so the timer cannot start
   production again, and only then stop it and take the last backup.

   ```bash
   cd ~/vtt-edge
   sed -i '/^VTT_STANDBY=/d' .env && echo 'VTT_STANDBY=on' >> .env
   ./update.sh                                    # says: SKIP production: this box is on standby
   docker compose -p vtt-prod stop server
   ./backup-prod.sh --final && cat backup-state/last-success      # note the id after prod/
   ```

2. **New server:** restore that backup. Production starts at the end of it, on the restored database.

   ```bash
   cd ~/vtt-edge
   ./update-prod.sh --prepare                     # says: prepared: <release> (nothing started)
   ./recover-prod.sh <id>                         # ends with RECOVERY OK
   ```

3. **DNS:** set `dns_target = "lightsail"` in `terraform.tfvars` and `./tofu.sh plan`: **0 to add, 3 to change, 0 to destroy**. Apply.
   Wait until `dig +short vtt-transcribe.co.uk @1.1.1.1` shows `<new>` (the records live for 5 minutes).
4. **New server:** go live. This starts Caddy, which orders its certificates, and turns on backups and metrics.

   ```bash
   sed -i '/^VTT_STANDBY=/d' .env && echo 'VTT_STANDBY=off' >> .env
   ./update.sh
   sudo systemctl start vtt-edge-backup.service && cat backup-state/last-success
   ```

5. **Check:** sign in at `https://vtt-transcribe.co.uk`, play an old recording, run a short job, and have it send an email (a relay
   that allows senders by address needs `<new>`). `deploy/aws-test/audit.sh <new>` passes, and the alarms return to OK.

### Going back

- **Before step 3.4** nobody has used the new server. On it, `VTT_STANDBY=on` and `docker compose -p vtt-prod stop server`. Set
  `dns_target = "ec2"` and apply if you had moved it. On the old box, set `VTT_STANDBY=off` and `VTT_MAINTENANCE_PROD=off`, then
  `./update.sh`.
- **After it** the new server holds data the old one lacks. Do step 3 the other way round: standby, stop and `--final` on the new
  server, `recover-prod.sh` on the old one, `dns_target = "ec2"`, then the old box's `VTT_STANDBY=off`.

### 4. Retire the EC2 box

Keep it a week, on standby. Stopping the instance saves its compute, but its disks and Elastic IP are still charged. Removing it from
the config (instance, volume, Elastic IP, security group, DLM policy, instance role) is a separate change: take it only after a restore
drill has passed on a backup made by the new server.

## Monitoring and alerts

Everything emails the address in `alert_email` through Amazon SNS: no third-party account. The alerts, all defined in
`deploy/aws-test/tofu/monitoring.tf` (and the budget in `main.tf`):

| Alert | Fires when | Mechanism |
| --- | --- | --- |
| Budget | 50% of the month's budget spent, 100% spent, or 100% forecast (budget `monthly_budget_usd`, default USD 25) | AWS Budgets |
| `vtt-edge-down` | `https://edge.vtt-transcribe.co.uk/health` fails for ~2 minutes | Route 53 health check (every 30 s) + alarm in us-east-1 |
| `vtt-production-down` | `https://vtt-transcribe.co.uk/health` fails likewise | same; on by default (`monitor_production`, set false while production is deliberately down) |
| `vtt-box-disk-high` | the root filesystem is at 80% or more | `monitor.sh` metric `DiskUsedPercent` |
| `vtt-box-data-volume-high` | PostgreSQL's data volume (`/srv/vtt-pgdata`) is at 80% or more: a full volume stops the database | metric `DataVolumeUsedPercent`, published only while the volume is mounted |
| `vtt-box-backup-stale` | `backup-state/last-success` is older than 26 hours or missing, or `backup-state/last-failure` exists | metric `BackupAgeHours` |
| `vtt-box-update-failed` | `vtt-edge-update.service` (updates edge and production every 5 minutes) is in the failed state | metric `UpdateFailed` |
| `vtt-box-silent` | no heartbeat for 15 minutes: the box is down or `vtt-monitor.timer` stopped | metric `Heartbeat`, missing data counts as breaching |

Each alarm also emails when it returns to OK. There is no nightly edge smoke test on the box, so none is monitored: the
`edge` health check covers "edge is up", and a failed update shows as `vtt-box-update-failed`.

**How the on-box part works.** `monitor.sh` (run by `vtt-monitor.timer`, installed by `deploy.sh`) publishes up to five custom
metrics into the CloudWatch namespace `VTT/Box` in `eu-west-2`. It runs the AWS CLI from the pinned image
`amazon/aws-cli:2.22.35 (the image the backup uses)` with `--network host` (the host's own access to the instance
role). The box's role (`vtt-box`, made in `backups.tf`) gets one more permission, `cloudwatch:PutMetricData` limited to that
namespace, as the inline policy `vtt-box-monitor` in `monitoring.tf`: nothing to fill in. The backup state is read from
`~/vtt-edge/backup-state/` (next to the script), where `backup-prod.sh` writes `last-success` and, after a failed run,
`last-failure`. `DataVolumeUsedPercent` is the used percentage of `/srv/vtt-pgdata` (`df` on it, only when `mountpoint` says it is mounted).
On a box with no data volume mounted yet (before the storage migration or first deploy), `monitor.sh` leaves the metric out: no made-up 0 (it would
read as a healthy, empty volume), and the alarm treats missing data as fine, so it does not fire for good before the
volume exists. The trade-off: once the volume is mounted, a volume that later disappears also goes quiet instead of
alarming. That is caught elsewhere: PostgreSQL fails its health check (`vtt-production-down`) and the nightly dump fails
(`vtt-box-backup-stale`). To grow a volume that is filling up, see "Storage: no user data on the OS drive".

Until a first backup succeeds there is no `last-success`, so `vtt-box-backup-stale` fires: that is correct,
not a fault in the monitor.

**Production before it runs.** The apex answers 502 until production starts, so its health check would alarm at once.
`monitor_production` is `true` by default. On a new box, or while production is deliberately down, set it to `false` in
`terraform.tfvars` and apply, or the alarm fires. Production in maintenance does not need this: `/health` still answers.

**Cost** (`eu-west-2` and `us-east-1`, list prices): Route 53 health checks USD 0.50 a month each (2: USD 1.00; the
standard 30-second interval and no string matching are the base price), CloudWatch alarms USD 0.10 each (6: USD 0.60) and
custom metrics USD 0.30 each (4: USD 1.20). SNS email and AWS Budgets are free here. The CloudWatch free tier (10 alarms,
10 custom metrics) covers all of the alarms and metrics, so the real bill is about **USD 1 a month** (the health checks),
and at most about USD 3 if the free tier is already used.

### Applying the monitoring config

```bash
cd deploy/aws-test/tofu
./tofu.sh init -backend-config=backend.hcl    # downloads nothing new: the same providers, a second aws alias
./tofu.sh plan                                # read it: additions and any budget change, no replacement
./tofu.sh apply
```

1. **Confirm the subscriptions.** SNS sends **two** "AWS Notification - Subscription Confirmation" emails (one per
   region) to `alert_email`; click **Confirm subscription** in each. Alerts only reach you once this is done. AWS Budgets
   emails need no confirmation.
2. `deploy/aws-test/deploy.sh <ip>` to ship `monitor.sh` and enable the timer (idempotent). Check on the box:
   `systemctl list-timers vtt-monitor.timer` and `journalctl -u vtt-monitor.service -n 20`.
3. Production uptime is watched by default (`monitor_production = true`).

### Fire a test alert

Each command makes one alarm go to ALARM, send its email, and clear again (a second "OK" email). Run them on the box
(`ssh ubuntu@<ip>`, then `cd ~/vtt-edge`); give CloudWatch a few minutes.

| Alert | Command |
| --- | --- |
| Disk | `./monitor.sh --fire disk` (publishes 100%; the next 5-minute run restores the real value) |
| Data volume | `./monitor.sh --fire data` (publishes 100% even before the volume is mounted; the next run restores the real value, or none) |
| Backup | `./monitor.sh --fire backup` |
| Update | `./monitor.sh --fire update` |
| Heartbeat | `sudo systemctl stop vtt-monitor.timer`, wait 15 minutes for the alarm, then `sudo systemctl start vtt-monitor.timer` |
| Edge or production down | from your own machine: `aws cloudwatch set-alarm-state --region us-east-1 --alarm-name vtt-edge-down --state-value ALARM --state-reason test` (it returns to OK within a minute, because the check is healthy) |
| Budget | lower `monthly_budget_usd` to 1 and apply: the 50% actual alert arrives within a day (AWS bills lag); put it back to 25 after |

The tests behind this: `tests/test_monitor.py` (stubbed `aws`, `df`, `mountpoint` and `systemctl`: every metric and every `--fire`),
`tests/test_tofu_monitoring.py` (thresholds, health checks, topics, the policy) and `tests/test_tofu_budget.py`.

## Backups and restore

Production only (edge is test data). Set up by `deploy/aws-test/tofu/backups.tf` and `backup-prod.sh`:

| What | Where | Kept |
| --- | --- | --- |
| `pg_dump -Fc` of the `vtt` database (accounts, jobs, every transcript version), per-table row counts, checksums | S3 bucket `vtt-backups-<AWS account id>`, under `prod/<UTC timestamp>/` | **30 days** (lifecycle rule), matching the privacy notice in the README |
| EBS snapshots of the root volume (the OS, both stacks' Docker volumes, certificates) and of PostgreSQL's data volume | DLM policy, daily 03:00 UTC (every volume tagged `vtt-backup = daily`) | **7 days** |

**Job audio is not copied into backups.** It lives in the versioned media bucket (see "Storage: no user data on the OS
drive"), off the box already, and is deleted with its job; a copy in 30-day backups would keep a deleted user's audio a
month longer than the bucket does. Backups taken on the older layout (before uploads moved to the bucket) also hold `files.tar.gz`; they expire
with the rest, and the restore drill still verifies them.

- **Bucket:** private, versioned, SSE-S3, all public access blocked, TLS-only policy, ACLs off, `prevent_destroy`. The 30-day rule expires
  current objects, then removes the noncurrent versions and delete markers a day later, so a backup is gone about 32 days
  after it was written. A deleted job or account therefore leaves the backups within about 32 days (and the snapshots within 7).
- **Who writes:** the box's instance role `vtt-box` may put, list and get objects in that bucket and nothing else, so a compromised
  box cannot delete backups. Other AWS work from the box adds its own policy to this role (`vtt-box-media` for the media bucket,
  `vtt-box-monitor`). The AWS CLI is the pinned `amazon/aws-cli` image, run as the invoking user on the host network, so it reads the
  role as the host does (the IMDS guard only filters containers on Docker's bridges). No long-lived keys exist on the EC2
  box; a Lightsail server has two, tied to its address (see "Moving to Lightsail").
- **Schedule:** `vtt-edge-backup.timer` runs `backup-prod.sh` at 03:30 UTC (with up to 10 minutes of jitter; `Persistent` catches up a
  missed run). It prints `SKIP backup: production is not running` and exits 0 while production has not started. A backup is
  complete once `SHA256SUMS` is in its prefix (uploaded last).
- **Marker for monitoring:** `~/vtt-edge/backup-state/last-success` holds `<UTC time> <prefix>` and is rewritten by every success.
  A failure exits 1 (the unit shows `failed` in `journalctl -u vtt-edge-backup.service`), writes `backup-state/last-failure`
  (`<UTC time> <step that failed>`) and leaves `last-success` alone. Alert when `last-failure` exists or `last-success` is
  older than about 26 hours.
- **Cost (London, list prices):** S3 storage is cents a month for a database this size (30 days of nightly copies); requests are
  negligible. EBS snapshots are incremental and billed for changed blocks at about $0.05 per GB-month: roughly $1 a month for a
  30 GB volume that is part full. The DLM policy and IAM are free.

### Enabling backups

1. `cd deploy/aws-test/tofu && ./tofu.sh plan`, read it (new: bucket and its settings, the `vtt-box` and `vtt-dlm` roles, the
   instance profile, the snapshot policy and a tag on the root volume; changed in place: the instance gets the profile; nothing
   is replaced), then `./tofu.sh apply`.
2. `deploy/aws-test/deploy.sh <ip>` ships the scripts and enables the timer; `deploy/aws-test/audit.sh <ip>` shows `backup-timer`.
3. Once production is running: `sudo systemctl start vtt-edge-backup.service`, then
   `cat ~/vtt-edge/backup-state/last-success` and `docker run --rm --network host --user "$(id -u):$(id -g)" -e HOME=/tmp amazon/aws-cli:2.22.35 s3 ls s3://vtt-backups-<account id>/prod/ --recursive`.

### Restore drill

Run it after the first backup, then every few months, and before relying on a backup. On the box, from `~/vtt-edge`:

```bash
./restore-prod-backup.sh            # the latest complete backup; or ./restore-prod-backup.sh 20261202T030000Z
```

It lists the bucket, downloads the backup (the latest one that has `SHA256SUMS`), checks the checksums, starts a scratch
PostgreSQL (`compose.restore.yml`, project `vtt-restore`, its own volume, no published port, about 100 MB of RAM), runs
`pg_restore`, compares **every table's row count** with `tables.txt` taken from production at backup time (and requires
`users`, `transcription_jobs` and `api_keys`), then removes the scratch stack and its downloads. It reads `SHA256SUMS` first
and downloads exactly the files it lists (`db.dump`, `tables.txt`, and `files.tar.gz` in backups from the older layout,
which is verified but not unpacked). It prints `RESTORE OK prod/<id>`, or `RESTORE FAILED while <step>` and
exits 1. It never uses the `vtt-prod` project or its volumes. `KEEP=1 ./restore-prod-backup.sh` leaves the scratch database up to
look at (`docker compose -p vtt-restore -f compose.restore.yml exec db psql -U vtt vtt`); the next run removes it. Disk: the
downloads need as much space as the backup.

### Recovering production

The restore drill never touches production. `recover-prod.sh` does: it restores a named backup into the **live** production
stack. Use it when the live database is lost or wrong (a bad migration, a deleted account's data you must bring back, a
rebuilt box with an empty data volume). On the box, from `~/vtt-edge`:

```bash
./recover-prod.sh 20261202T030000Z          # asks you to type vtt-transcribe.co.uk before it does anything
./recover-prod.sh 20261202T030000Z --yes    # no prompt: the backup id is still required
```

- **It refuses without confirmation.** The backup id must be a full id (`latest` is not accepted: a recovery is always
  a choice; list them with the `s3 ls` command under "Backups and restore"). Without `--yes` you must type the
  production domain; anything else (or no terminal) exits 1 with nothing changed, not even a download.
- **Order:** it downloads the backup and verifies its checksums and that the core tables are in it, all while production
  keeps running; then makes sure PostgreSQL is up, **stops the server**, dumps the live database (see below), runs `pg_restore --clean --if-exists --no-owner
  --single-transaction` into the live `vtt` database, compares every table's row count with `tables.txt`, starts db and
  server (`up -d --wait`) and health-checks the server (`/health` from inside its container, retried). It prints
  `RECOVERY OK prod/<id>`, or `RECOVERY FAILED while <step>` and exits 1. Downtime is the length of the restore.
- **If it fails before the stop** (bad id, no such backup, checksum, missing tables) production was not touched. **If it
  fails after the stop** the server stays **stopped** and the message says so, with the command to start it. The restore
  is one transaction, so a failed `pg_restore` leaves the database unchanged and you can start the server again;
  after a failed row-count check or health check the database holds the backup's data, so fix the cause and re-run.
- **Safety dump:** after the stop and before the restore it runs `pg_dump -Fc` of the live database to
  `~/vtt-edge/recovery/pre-recovery-<UTC timestamp>.dump` (directory mode 700, file mode 600, on the host, outside any
  container) and prints the path. It holds the live users' data, so **delete it once the recovery is checked**: it is
  not covered by the backups' 30-day expiry. If the dump fails, `--yes` stops with `RECOVERY FAILED` and the server
  stopped; interactively you are asked to type the domain a second time to restore anyway. Restore it, if you must go
  back, with `pg_restore --clean --if-exists --no-owner --single-transaction -U vtt -d vtt` inside the db container.
- A table that exists live but not in the backup (a later release) is left alone, not dropped.
- **Lost box:** `tofu apply` and `deploy.sh` rebuild it and mount a data volume (restore that volume's latest EBS snapshot
  first if only the box was lost: it is usually newer than the nightly dump); once production has been applied once
  (`update-prod.sh` writes `.release.env`), run `recover-prod.sh` into the new, empty database.

**What a backup does not cover, and so a recovery does not restore:**

| Not in a backup | Where it lives instead |
| --- | --- |
| Uploaded audio and files (`VTT_MEDIA_STORE=s3`) | The versioned media bucket (`tofu/media.tf`), outside the backup on purpose: it is deleted with its job. A recovered database points at whatever the bucket holds now: a job deleted since the backup has no audio, an upload made since has audio but no row. |
| `files.tar.gz` in backups from the older layout | Verified, never unpacked: those paths are not where uploads live now. The script says so. |
| The models cache and the jobs cache volumes | Rebuilt by the server (`jobs` is only a processing cache). |
| Secrets (`.env`: the JWT, session and encryption keys, the database password) | Not backed up. Without the same `PROD_ENCRYPTION_KEY` anything encrypted with it cannot be read; keep `.env` safely elsewhere. |
| Caddy certificates, the host, Docker images, the OpenTofu state | Re-created by `deploy.sh` and `tofu apply`; the state has its own bucket. |

The script is covered by `tests/test_recover_prod.py` (stubbed docker and aws, like the drill).

## Edge smoke test

```bash
deploy/aws-test/smoke.sh [base-url]                       # default https://edge.vtt-transcribe.co.uk
SMOKE_EXPECT_SERVER_SHA=<commit> deploy/aws-test/smoke.sh # also require the server to run that build
SMOKE_AUDIT_HOST=<ip> [SMOKE_AUDIT_KEY=<key>] deploy/aws-test/smoke.sh   # also run audit.sh
```

Run it after each auto-deploy to see that the new build is serving. It is read-only (three `GET`s), needs only `curl`
and `sh`, and runs from anywhere that can reach the public name. It prints one `PASS`/`FAIL` line per probe and exits 1
if any fails:

| Probe | Passes when |
| --- | --- |
| `health` | `GET /health` answers 200 with `"status":"healthy"` and neither `build.server_sha` nor `build.core_sha` is empty or `unknown`. With `SMOKE_EXPECT_SERVER_SHA` set, the reported `server_sha` must be a prefix of it. |
| `signin` | `GET /` answers 200 with the web UI shell (`id="app"`), which draws the sign-in page in the browser. |
| `api-auth` | `GET /api/profile` without a token answers 401 or 403. A 200 (open), 404 or 5xx (nothing there to refuse) fails. |
| `audit` | Only with `SMOKE_AUDIT_HOST`: `audit.sh` is run against the box (it needs ssh from an allow-listed address) and its output shown; any audit `FAIL` fails the smoke test. The audit's checks are not repeated here. |

**Maintenance mode** is recognised from `GET /`: a 503 whose page carries the `data-vtt-maintenance` marker (Caddy's page, see
"Maintenance mode") prints `PASS maintenance`. While it is on, `/health` must still pass, and `signin` and `api-auth`
pass only on 503, so a route that still answers during maintenance fails. A 503 without that page is a crashed upstream
and fails.

`.github/workflows/edge.yml` runs it after every edge publish (job `smoke`): `scripts/edge-smoke-wait.sh` polls the public
`/health` every 5 minutes (up to 8 polls) until `build.server_sha` is the commit just built, then `smoke.sh` runs against
`https://edge.vtt-transcribe.co.uk` with `SMOKE_EXPECT_SERVER_SHA` set to that commit. Edge stays in maintenance, and that
is green as long as `/health` reports the new build. Only public HTTPS is used (no ssh, no `SMOKE_AUDIT_HOST`). A failure
opens one issue titled "Edge smoke test failing" (label `edge-smoke`), or comments on it while it is open
(`scripts/edge-smoke-issue.sh`, with the workflow's own token). Before that, the `edge` job starts each built image with a
dev environment and pushes nothing unless `/health` reports the built server and core commits
(`scripts/edge-image-smoke.sh`). `tests/test_smoke.py` covers the probes and the runner with a stubbed `curl` and `audit.sh`.

## Security audit

```bash
deploy/aws-test/audit.sh <ip> [path-to-ssh-key]
```

Read-only; prints `PASS`/`FAIL` per check and exits 1 if any fails. Run it from an address the security group allows to ssh (then the
port scan sees 22 as well as 80/443) and re-run it after every `tofu apply` or change of the stack. The parsing is in
`audit-lib.sh`, covered by `tests/test_aws_audit.py`.

**`deploy.sh` runs the audit itself**, against the same host and key, after `update.sh`. The
audit's output is printed as usual; if any check fails, `deploy.sh` exits 1 and its last lines repeat the `FAIL` lines. The
stack is already deployed by then: fix the cause and re-run `deploy.sh` or `audit.sh`. Run it from the allow-listed
address (from elsewhere `ssh` and the box checks cannot connect).

A box that is correct but not finished fails some checks on purpose, and the audit is not weakened for it:

- `prod-smtp` until `PROD_SMTP_HOST` is set in `.env`; `prod-admin` until the first administrator exists ("First-time production setup", step 5); `user-data-off-root` until production's database is on the data
  volume (and `--cleanup` is done); `prod-images` if the release tag is not a `<version>-local` yet.
- `banner` and `http-redirect` until DNS points at the box and Caddy has its certificate (they read the public name).

For those runs set `DEPLOY_SKIP_AUDIT=1 deploy/aws-test/deploy.sh <ip>`: the audit is **not run**, `deploy.sh` prints a
`WARNING` that the box is unchecked and the command to run it by hand, and exits 0. Only the exact value `1` skips (`0`,
empty and `yes` do not). Run `audit.sh` by hand as soon as the box is configured: `maintenance-prod` and `maintenance-edge`, on or off, pass
either way, so it never needs the opt-out.

The audit also fails when the box half cannot run to the end, so a deploy never passes on a box it did not check:
`FAIL box: could not run the box checks (ssh exit N)` when ssh fails (connection refused, authentication, or the remote
shell exits non-zero), and `FAIL box: the box checks stopped early (no 'END box' line)` when it exits 0 but
`audit-box.sh` never reached its final `END box` line. `tests/test_audit_ssh.py` covers both with a stubbed `ssh`.

The edge smoke test (`smoke.sh`, see "Edge smoke test") runs `audit.sh` when given a box address and fails when any check fails.

"(client)" checks run on the machine that runs `audit.sh`; "(box)" checks run on the box over ssh.

| Check | Passes when |
| --- | --- |
| `ports` (client) | Of ports 1-1024 and a list of common service ports, only 22, 80 and 443 answer (8000 and 8080 must not). Mailpit (8025, 1025) and Docker (2375) must not. |
| `banner` (client) | The page at `https://edge.vtt-transcribe.co.uk/` (through Caddy; `AUDIT_EDGE_URL` overrides) says "test data" (the banner in the server UI's initial HTML). Edge is normally in maintenance, so the page carrying `data-vtt-maintenance` (Caddy's test-environment page) passes instead. |
| `http-redirect` (client) | Plain `http://` to each of the edge host, the apex `vtt-transcribe.co.uk` and `www.vtt-transcribe.co.uk` (`AUDIT_REDIRECT_HOSTS` overrides) answers 301/308 to an `https://` location and serves no content. One line per host. |
| `repo-secrets` (client) | `deploy/aws-test/.env` is git-ignored and no tracked file assigns a long `SECRET_KEY`/`SESSION_SECRET`/`ENCRYPTION_KEY`. |
| `ssh` (box) | `sshd -T` shows password and keyboard-interactive logins off, root login off, public keys on. |
| `listeners` (box) | Beyond loopback, only the documented ports listen, so Mailpit's UI is on `127.0.0.1` only; and 80 and 443 **do** listen (a stopped Caddy fails). |
| `containers` (box) | No running container is privileged, on the host network or PID namespace, given extra capabilities, or mounts the Docker socket. |
| `images` (box) | Every image the stack runs, and any `SERVER_IMAGE` pin in `.env`, is `ghcr.io/jlcodesource/*` or the pinned Mailpit or Caddy. The poller (`update.sh`) pulls `server` only. |
| `modes` (box) | `.env`, `.release.env` and `authorized_keys` are 600, `~/.ssh` is 700, every certificate private key (`*.key`) in the `caddy_data` volume is 600, nothing in the stack, the `Caddyfile` or that volume is world-writable. |
| `secrets` (box) | No `.env` secret value (edge's or `PROD_*`) appears in a running image's config or history. |
| `ufw` (box) | `ufw` is active, denies incoming by default, SSH (22) is rate limited, and only 22, 80 and 443 have rules (`AUDIT_UFW_PORTS`; none for 8000: Docker bypasses ufw, so the security group and the `listeners` check are what close it). |
| `updates` (box) | `unattended-upgrades` is installed, the daily list refresh and upgrade are on, and `apt-daily-upgrade.timer` is active. |
| `fail2ban` (box) | `fail2ban` is running the `sshd` jail. |
| `swap` (box) | At least 2 GB of swap is active. |
| `docker-logs` (box) | `/etc/docker/daemon.json` sets `json-file` with `max-size` and `max-file`. |
| `prod-images` (box) | The images production would run: the server is `<version>-local` (or a digest), never `edge`, `latest` or the lean image; the database is the pinned `postgres:16.9-alpine`. |
| `maintenance-prod`, `maintenance-edge` (box) | Informational: each says whether that site's maintenance is `on` or `off`, and passes either way. Each fails only if its key in `.env` (`VTT_MAINTENANCE_PROD` or `_EDGE`, else the older `VTT_MAINTENANCE`) differs from what the running Caddy was created with (run `./update.sh`), or is neither `on` nor `off`. |
| `prod-smtp` (box) | `PROD_SMTP_HOST` in `.env` is set and is not Mailpit, MailHog or loopback. Until it is filled in this fails, and production stays down. |
| `prod-oauth` (box) | Optional sign-in ("Sign-in with Google and GitHub" under Production): passes with no provider set, and fails when `PROD_GOOGLE_CLIENT_ID` or `PROD_GITHUB_CLIENT_ID` is set without its secret. Prints only set or unset, never a value. |
| `prod-admin` (box) | Production has at least one active administrator (`manage list` in the production server, counting accounts flagged `admin` and not `inactive`). Fails while there is none, or production is not running: sign-ups would wait as pending with nobody to tell. Prints the count, never an address. Fix: "First-time production setup", step 5. |
| `timer` (box) | `vtt-edge-update.timer` is active. |
| `backup-timer` (box) | `vtt-edge-backup.timer` is active. (That a backup actually succeeded is `backup-state/last-success`, below.) |
| `user-data-off-root` (box) | No user data on the OS drive: `/srv/vtt-pgdata/pgdata` is on the mounted data volume (not `/`), the production database container binds exactly that folder (not a Docker volume), production's media store is `s3`, the old `vtt-prod_pgdata`, `_data` and `_uploads` volumes are gone, and `vtt-prod_jobs` holds no file older than a day. Fails until the migration and its `--cleanup` are done. |
| `imds-guard` (box) | `DOCKER-USER` sends traffic to the metadata service to `VTT-IMDS`, which returns only for production's server (`AUDIT_IMDS_ALLOWED`, `172.31.41.20 172.31.42.20`) and ends by dropping: no other container can get the box role. |
| `imds` (box) | A request to the metadata service without a token is refused (IMDSv2 only). |

**Notes on HTTPS and the closed port 8000:**

- Caddy listens on 80/443: the audit now requires both to be listening, and `images` allows the pinned Caddy image
  (`AUDIT_PINNED_IMAGES`, kept in step with `compose.yml` by a test). The `caddy_data` volume joins `modes`.
- Port 8000 is closed: the default `AUDIT_ALLOWED_PORTS` is `22 80 443` (also the ufw list), so an open
  port 8000 fails `ports` and a listener on 8000 beyond loopback fails `listeners`. The server's loopback-only
  `127.0.0.1:8000` is ignored by `listeners` on purpose. `banner` reads the public page and `http-redirect` checks that
  port 80 only redirects.
- Production is covered too: see "Production" for `prod-images` and `prod-smtp`.

## What fits in 2 GB

The box is a t3.small: 2 vCPU, 1905 MB usable RAM. The numbers below were measured on it; the budget is `deploy/aws-test/memory-budget.yml`.

**Measured** (edge only, test data): a synthesised 10-minute two-voice file, `engine=local`, diarization on, model `base`.

| | |
| --- | --- |
| Idle, edge only | host used ~620-700 MB; edge server ~100 MB; Mailpit ~7 MB, so the OS, Docker and the rest take ~550 MB |
| Wall time | 598 s, about 1x real time: transcribing took ~80 s, diarizing the other ~520 s |
| Peak, server container | **1067 MiB**, still creeping up at the end (693 MiB after 100 s, 844 at ~380 s). Memory grows with the audio's length while diarizing |
| Peak, whole host | 1518 MB used, 387 MB left available, swap untouched (~47 MB), no OOM kill |
| After the job | the container still held ~620 MiB (restarting the server gives it back) |
| Not measured | models other than `base`, files over 10 minutes, two jobs at once |

**The budget** (each `mem_limit` is a ceiling, not a reservation; limits total 2092 MB plus ~550 MB for the OS, so up to
~550 MB can sit in swap and nothing reaches the host's OOM killer):

| Container | `mem_limit` | Why |
| --- | --- | --- |
| production server | 1100m | holds the 1067 MiB peak of a 10-minute local job (model `base`) |
| production PostgreSQL | 192m | idles at a few tens of MB; the cap leaves room for queries |
| edge server | 600m | edge idles at ~100 MB; the model is `tiny` since edge is test data |
| Caddy (HTTPS front) | 100m | |
| Mailpit (edge only) | 100m | |

**Limits and rules that follow:**

- **One local job at a time, on the whole box.** Each server already runs jobs strictly one after another, so there is no
  worker count to set. But the two servers have separate queues: a local job on production plus one on edge together would
  need ~1.7 GB and push the box into swap. Don't run local jobs on edge while production is busy.
- **Production model: `base`** (what was measured). `small` and larger were not measured and are bigger: don't use them
  here. Diarization, not the model, is most of the memory.
- **About 10 minutes of audio is what 2 GB is known to handle** for a local+diarization job. Longer files need
  proportionally more, so past ~20 minutes they swap and may be OOM-killed at the container's cap. The server therefore
  **refuses a local job longer than `VTT_LOCAL_MAX_SECONDS`** (default **600**, ten minutes, the measured size) with a
  `413` that names the length, the limit and the OpenAI alternative, before the job is queued. It applies to
  `engine=local` and to diarization-only jobs (also on-box), not to `engine=openai`. The length is read with a bounded
  `ffmpeg -i` call (argument list, 10 s timeout; a hung probe is refused with `422`, an unreadable length is let through
  and the job reports the bad file itself). Set `0` to switch the limit off, or raise it on a bigger instance (about 1.1 GB
  per 10 minutes with diarization). For longer recordings use `engine=openai` or a bigger instance.
- **Every ffmpeg call is bounded, and production caps it at an hour.** Core scales its conversion timeout to the length a
  file claims (at least 60 s), so a crafted header could ask for days. Both compose files set `VTT_FFMPEG_TIMEOUT=3600`
  (seconds), which caps core's calls and the server's own probe and speaker clip. A conversion of a real file takes a
  small fraction of its length, so an hour never cuts off a legitimate job; a hung one is killed, the job fails with a
  plain "took too long" message and the worker takes the next job. Change it in `compose.prod.yml` and `compose.yml`
  together (`tests/test_prod_compose.py` and `tests/test_edge_compose.py` pin it).
- **Swap: 2 GB** (`harden-host.sh` creates a 2 GB file). It is what absorbs the ~550 MB overshoot above, plus bursts. Less than
  ~1 GB breaks the budget (`tests/test_memory_budget.py` checks that the caps fit RAM plus the swap in the file).
- **A killed server is restarted** (`restart: unless-stopped`) and re-queues the job that was running, but only
  `VTT_MAX_JOB_RESTARTS` times (default **2**). The count is stored with the job, so it survives restarts; the next
  time the server starts and finds the job still running, the job is marked `failed` with the reason (it probably needs
  more memory than the server has) and the owner is notified, instead of looping. A restart for any reason while a job
  runs (a deploy included) uses one of the tries. `0` never re-queues a running job.
- What the box can't do: serve several local jobs in parallel, transcribe long recordings locally, or keep both stacks
  fast while edge runs local jobs. What it can: production plus edge idle together, one 10-minute local job at a time, any
  number of `engine=openai` jobs.
- A bigger instance raises every limit above; choose its size knowing it costs more.

## Tear down

- **Edge only** (keeps the box and its data): `ssh ubuntu@<ip> 'cd vtt-edge && sudo systemctl disable --now vtt-edge-update.timer && docker compose down'`.
  Add `-v` to `docker compose down` to delete the edge volumes too. The timer also applies production's release, so disabling
  it stops production upgrades (production keeps running).
- **Everything** (box, Elastic IP, security group, budget): `deploy/aws-test/tofu/tofu.sh destroy`. This deletes all data on the box.
  The backup and media buckets and the PostgreSQL data volume have `prevent_destroy`: remove that first if you really mean
  to delete production's data too.
