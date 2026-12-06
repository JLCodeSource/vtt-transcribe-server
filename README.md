# vtt-transcribe-server

Server side of **vtt-transcribe**: FastAPI API (`vtt_server/`), users / OAuth / DB, the Svelte 5 web
app (`frontend/`), and Docker / docker-compose deployment.

## Status

**Maintenance mode.** Security fixes only; no new features are planned. Issues and pull requests are welcome but may be answered slowly.

- Latest release: [0.4.0](https://github.com/JLCodeSource/vtt-transcribe-server/releases/tag/v0.4.0) (PyPI and GHCR).
- Dependency updates: Dependabot opens security updates only; routine version bumps are made by hand.
- The hosted service is at https://vtt-transcribe.co.uk. The test environment at https://edge.vtt-transcribe.co.uk is not open to users.

## Install and run

Pick one. All three serve the web app and the API from one address. Sign up in the browser to create the first account,
then make it the administrator on the server (`python -m vtt_server.manage promote you@example.com`), which also approves
it: every new sign-up waits for an administrator's approval (see [Account approval](#account-approval)).

### With pip (Python 3.11+)

```bash
pip install vtt-transcribe-server              # OpenAI Whisper (needs an API key) + key-free speaker identification
pip install "vtt-transcribe-server[local]"     # adds key-free on-box Whisper and translation (large: faster-whisper)

vtt-server init                                # writes ./.env with freshly generated SECRET_KEY, ENCRYPTION_KEY and SESSION_SECRET
vtt-server                                     # http://127.0.0.1:8000
```

`vtt-server` keeps its database, uploads and models under `~/.local/share/vtt-transcribe-server` (`--data-dir` changes it).
Options: `--host` (use `0.0.0.0` to expose it), `--port`, `--database-url` (SQLite by default; `postgresql://user:pass@host/db`
works too), `--env-file`. Settings come from the environment and from `./.env`; see the environment table below. The server
will not start without `SECRET_KEY` and `ENCRYPTION_KEY`; it never falls back to built-in secrets. You also need `ffmpeg` on
the `PATH` for real transcription (`apt install ffmpeg`, `brew install ffmpeg`). Run **one** server process.

### With Docker

```bash
docker run -d --name vtt -p 8000:8000 --env-file .env -v vtt-data:/app/jobs -v vtt-models:/app/models \
  -e DATABASE_URL=sqlite+aiosqlite:////app/jobs/vtt.db \
  ghcr.io/jlcodesource/vtt-transcribe-server:latest
```

`.env` needs `SECRET_KEY` and `ENCRYPTION_KEY`; create it with `pip install vtt-transcribe-server && vtt-server init`, or with
`python scripts/generate_secrets.py` from a checkout. Tags: `latest` / `<version>` (lean, OpenAI engine) and `local` /
`<version>-local` (adds the key-free engine, about twice the size). The images are `linux/amd64` only; on arm64 (Apple silicon,
Raspberry Pi) build your own: `docker build --target api-ui -t vtt-server .`.

### With docker compose (PostgreSQL + the app + a local mail relay)

```bash
git clone https://github.com/JLCodeSource/vtt-transcribe-server && cd vtt-transcribe-server
cp .env.example .env && python3 scripts/generate_secrets.py   # then fill in POSTGRES_PASSWORD and the secrets
docker compose --profile frontend up -d --build
```

Details: [docs/DOCKER_COMPOSE.md](docs/DOCKER_COMPOSE.md).

### Upgrade

```bash
pip install --upgrade vtt-transcribe-server                    # then restart vtt-server
docker pull ghcr.io/jlcodesource/vtt-transcribe-server:latest  # then recreate the container
git pull && docker compose --profile frontend up -d --build    # compose
```

New database columns are added automatically at startup; keep the same `ENCRYPTION_KEY` (it protects stored API keys).
Release notes: [docs/CHANGELOG.md](docs/CHANGELOG.md).

## Three-repo layout

How the three repos build, publish and deploy, with diagrams: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

| Repo | Visibility | Contents |
|------|-----------|----------|
| `vtt-transcribe` | public | Python CLI/library: Whisper transcription, chunking, diarization, translator. Published to PyPI, Docker Hub and GHCR. |
| `vtt-transcribe-server` (this repo) | public | FastAPI API, users/OAuth/DB, Svelte web app, Docker/compose. **Depends on** `vtt-transcribe`. |
| `vtt-transcribe-web` | public | Separate static (BYOK/WASM) web app. |

The dependency is one-way: the server imports `VideoTranscriber`, `AudioTranslator`, `get_logger` and
`__version__` from `vtt_transcribe`; the core never imports the server.

The server package is named **`vtt_server`**, because a regular package named `vtt_transcribe` cannot share its
namespace with the installed core.

## How the core is consumed

`vtt-transcribe[sherpa]>=0.7.0` from PyPI (transcription, translation, shared speaker logic, and the key-free sherpa-onnx
diarizer: CPU, no torch, no token). Optional extra `local` adds key-free on-box Whisper and translation
(`uv sync --extra local`). There is no pyannote/torch, which keeps the install and image small.
See [docs/DESIGN.md](docs/DESIGN.md) for the job model, the API and the deployment.

## Develop

Requirements: Python >=3.11, [uv](https://docs.astral.sh/uv/), ffmpeg (for real transcription).

```bash
uv sync                         # server + dev deps + key-free speaker diarization
cp .env.example .env
uv run python scripts/generate_secrets.py   # fill SECRET_KEY / ENCRYPTION_KEY / SESSION_SECRET in .env
uv run vtt-server               # server on 127.0.0.1:8000 (docs at /docs); the API only, unless the UI is built:
sh scripts/build_ui.sh          # (Node 22+) builds the web app into vtt_server/static, which the server then serves
cd frontend && npm run dev      # or: live-reloading frontend on :5173, proxying /api to :8000
```

Full stack (Postgres + API, `--profile frontend` adds the web app): see
[docs/DOCKER_COMPOSE.md](docs/DOCKER_COMPOSE.md).

```bash
docker compose up -d --build
docker compose --profile frontend up -d --build
```

The `Dockerfile` has two targets (~530 MB each, or ~930 MB with `--build-arg SYNC_ARGS="--extra local"`; ffmpeg is the static binary from the venv, not the apt package):

```bash
docker build --target api    -t vtt-server .      # API only; the frontend ships as its own nginx image (frontend/Dockerfile)
docker build --target api-ui -t vtt-server-ui .   # API + built frontend served at / (single container)
```

The frontend always calls relative `/api/...`, so it works unchanged behind nginx, behind the API, or via the Vite dev proxy.

## Tests and lint

```bash
uv run pytest                   # backend (tests/test_api, docker-compose, generate_secrets)
uv run ruff check .
cd frontend && npm ci && npm run test        # frontend unit tests (Vitest)
cd frontend && npm run test:e2e              # Playwright E2E (needs the backend running)
```

No make/uv/node on the host? One command runs every check (format, lint, pytest with warnings as errors, svelte-check, ESLint,
Prettier, Vitest) in containers, as your user, and names any step that failed:

```bash
scripts/check.sh
```

## CI

Seven workflows. The first three are path-filtered, with superseded runs cancelled and a timeout on every job:

| Workflow | Runs when | Does |
|---|---|---|
| `ci.yml` | backend files change | `ruff check` and `pytest` (one job) |
| `docker-build-test.yml` | anything in the image changes | builds the lean image, checks it runs as non-root, starts and answers `/health`, serves the UI, protects `/api` |
| `frontend-ci.yml` | frontend or backend files change | Vitest unit tests; the browser end-to-end job is manual (`workflow_dispatch`) |
| `edge.yml` | every push to `main` | publishes the `edge` images and smoke-tests the live test environment (see [Edge builds](#edge-builds)) |
| `security.yml` | every pull request, pushes to `main` and weekly | dependency audits and secret scanning |
| `commit-check.yml` | every pull request | checks the pull request's commits against the commit rules (`scripts/check_commits.py`) |
| `release.yml` | a `v*` tag is pushed, or by hand (dry run by default) | builds the UI and the package, tests the wheel in a clean venv, publishes to TestPyPI then PyPI (trusted publishing, reviewer-gated environments), pushes the GHCR images, creates the GitHub release |

The repo is public, so standard-runner minutes are free, but run the checks above locally first: CI is a safety net, not the
first line of testing. Only `release.yml` and `edge.yml` publish anything.

### Releasing

Bump `version` in `pyproject.toml`, add a section for it to `docs/CHANGELOG.md`, merge, then `git tag vX.Y.Z && git push origin vX.Y.Z`.
The workflow stops at the `testpypi` and `pypi` environments until a reviewer approves them. One-time setup: create those two
environments, and register a PyPI and a TestPyPI *pending publisher* for `vtt-transcribe-server` (owner `JLCodeSource`,
repository `vtt-transcribe-server`, workflow `release.yml`, environment `testpypi` / `pypi`). To rehearse without publishing,
run the workflow manually from the Actions tab and leave `dry_run` ticked. Building the package locally:

```bash
docker run --rm -v "$PWD":/w -w /w node:22-slim sh scripts/build_ui.sh      # web UI into vtt_server/static
docker run --rm -v "$PWD":/w -w /w python:3.12-slim bash -c 'pip install -q uv && uv build'   # dist/*.whl and *.tar.gz
```

### Edge builds

Every push to `main` also publishes `ghcr.io/jlcodesource/vtt-transcribe-server:edge` (lean) and `:edge-local` (`--extra local`) via
`edge.yml`, with the core (`vtt-transcribe`) built from its `main` branch instead of PyPI (Docker build arg `CORE_REF`; empty, the
default, keeps the locked PyPI core). `GET /health` reports `build.server_sha` and `build.core_sha` (from the `BUILD_SHA` and
`CORE_SHA` build args, `unknown` otherwise) so you can see exactly what runs. These are moving, untested-by-release snapshots for
the test environment: **not for production**; use the versioned tags. Edge never publishes to PyPI or creates tags or releases.

## MCP server

`vtt-mcp` lets an MCP client such as Claude Desktop use your account through a personal API token: see [docs/MCP.md](docs/MCP.md).

## Versions: nothing is thrown away

The original-language text of every job is stored and always exportable, whether or not it is translated. On top of it the
server keeps **every translation** (one per language: choosing another language adds a version instead of replacing the
current one) and **every speaker-identification run** (re-running with a different number of speakers adds a version; merging,
splitting and renaming edit only the version you are looking at; you can switch between versions at any time). In the web app
the transcript view has a language switcher (Original, each stored translation, "Add language"), a speaker-version selector with
"Re-run speaker identification" (automatic or 1 to 8 speakers), a side-by-side original/translation view, and downloads of the
exact combination you are looking at, including a bilingual file with both languages. Deleting a version asks first and never
touches the others; the original text cannot be deleted, and the last speaker version stays. Retention covers all versions of a
job together. API: `GET /api/jobs/{id}/versions`, and `language=` / `diarization=` on the segments, speakers and download
endpoints (see [docs/DESIGN.md](docs/DESIGN.md)). Jobs created by earlier releases are upgraded automatically at startup.

## Job queue

Every upload joins a queue; one worker runs jobs strictly one at a time, in order. After submitting, the UI opens the **Jobs**
page, which shows each job's queue position and, while it runs, its step (detecting language, transcribing, identifying
speakers, translating) and a progress percentage. Waiting jobs can be cancelled; a running job stops at its next checkpoint.
Jobs, results and uploaded audio are stored (database + `VTT_DATA_DIR`), so the queue and finished transcripts survive a
restart; anything that was waiting or running is re-queued on startup. Run **one** API process: the queue lives inside it.

Results stay downloadable and reviewable until their retention runs out (see the table below). Each user sets a default
under **Profile**, can override it per file and later per job; the Jobs page shows the expiry date. The Profile page also holds
your OpenAI key (stored encrypted, shown only as its last four characters, used when a request has none), the email opt-out,
password change and account deletion. Email is optional (compose runs a local Postfix relay for it): with `SMTP_HOST` set, people
who sign up get a link to confirm their address (see [Email verification](#email-verification)), then are told their request is
waiting and the administrators are told about it; approvals and refusals are emailed, and job owners get a "ready / failed"
email linking to the job unless they opt out.

## Retention, deletion and backups

What is stored: accounts (hashed passwords; an OpenAI key only if the user saves one, encrypted), uploaded audio under
`VTT_DATA_DIR` (or in an S3 bucket with `VTT_MEDIA_STORE=s3`), and each job's transcript with every version (translations, speaker runs) in the database. The web app
carries a short privacy notice (linked from the sign-in page and the footer) that says the same to users.

- **Retention** applies to a finished (completed, failed or cancelled) job with its audio and all its versions together.
  Policies are `keep` (until the user deletes it), `hold` (N days after finishing, 1 to 3650) and `delete` (15 minutes
  after the first download, or 24 hours after finishing if never downloaded). Precedence: the choice on the upload or job,
  then the user's profile default, then the platform default, which is `hold` for **7 days** (`VTT_DEFAULT_RETENTION_DAYS`;
  `VTT_DELETE_GRACE_MINUTES` and `VTT_DELETE_UNDOWNLOADED_HOURS` tune `delete`). A background sweep (every
  `VTT_SWEEP_INTERVAL_SECONDS`, 300 by default) removes expired jobs. Queued and running jobs never expire.
- **Deletion**: a user can delete a job from the Jobs page, or their whole account from Profile (jobs, audio, versions,
  saved key). An administrator can delete a user the same way. Account deletion removes the database rows and every job
  directory the user owned, whether or not the job is held in memory.
- **Audio leaves the server only for the OpenAI engine**, and only when the user chooses it. The local engine and speaker
  identification run on the server.
- **Backups** are not made by this application: the operator makes them (`deploy/aws-test/`, `docs/AWS_EDGE.md` "Backups and
  restore"). Production is dumped nightly to a private, encrypted S3 bucket, and its disk is snapshotted daily. Deleting a job
  or an account does not reach into backups already taken: its data stays in them until they expire, **30 days** after the
  backup was written for the dumps (a lifecycle rule; gone within about 32 days) and 7 days for the disk snapshots. That
  retention period is the longest a deleted item can persist. The privacy notice says backups expire on a schedule, without a number.

## Security

Every `/api` endpoint and the job WebSocket require a signed-in, active user, and each job belongs to the user who
created it (others get `404`; administrators can see all). A user whose password an administrator has reset must change it
before the API will serve them. Administrators manage users on the **Admin** page or under `/admin`
([docs/USER_MANAGEMENT.md](docs/USER_MANAGEMENT.md)).

### Tiers

A **tier** is a named plan with a storage allowance, an output retention (days, keep or delete) and an upload-buffer size.
Every user is on one; new accounts and every account from before tiers are on `basic`, the default tier, which cannot be
deleted. A setting a tier leaves empty follows the platform: `basic` therefore keeps using `VTT_USER_STORAGE_QUOTA_BYTES`
and `VTT_DEFAULT_RETENTION_DAYS` until an administrator edits it. A storage allowance of `0` means no limit.

Administrators manage tiers under `/admin/tiers` (list, `POST` to create, `PATCH /{name}` to edit, `DELETE /{name}`; a tier
with users cannot be deleted, and names never change), move a user with `PUT /admin/users/{id}/tier`, and force a user's
retention with `PUT /admin/users/{id}/retention` (`{"mode": "default"}` clears it). The Admin page shows each user's tier,
storage used against the allowance and retention in force, and offers a tier picker and **Override retention**. Profile
shows the user's tier and what it keeps. The Admin page's **Tiers** section lists every tier with its user count and lets an
administrator create, edit and delete tiers (see [docs/USER_MANAGEMENT.md](docs/USER_MANAGEMENT.md#tiers-on-the-admin-page)).

Retention is resolved highest first: the administrator's **override**, the job's own choice, the user's profile default, the
**tier's** retention, the platform default. Changes reach existing jobs at once: a job whose retention the user did not
choose follows a tier change or edit; a chosen one keeps its choice until an override (which beats it) is set, and comes back
when the override is cleared. While an override is set a user cannot change a job's retention (`409`).

### Email verification

A password sign-up must prove it can read mail sent to its address before the account can be used. With `SMTP_HOST` set, sign-up
takes only an address and emails a single-use link (`<VTT_PUBLIC_URL>/#verify-email=<token>`); only the token's SHA-256 is
stored. **The link is also where the password is chosen**: it opens a form, and `POST /auth/verify-email` takes the token and
the new password together. Sign-up stores no password, so nobody who types someone else's address can pick the password its
owner then confirms. Sign-in answers `403 Check your email: ...` for an account that is still unconfirmed. A link works
for `VTT_EMAIL_VERIFY_HOURS` (default 24); an expired or lost one is replaced from the sign-in page ("Send the link again",
`POST /auth/resend-verification`, always `202`, limited per address by `VTT_VERIFY_RESEND_LIMIT`, default 3 an hour). A sign-up
nobody confirms is deleted after `VTT_UNVERIFIED_ACCOUNT_DAYS` days (default 7; `0` keeps them).

- **Squatting and pre-hijacking:** an unverified account never blocks the real owner, and nobody else's password survives
  confirmation. Signing up again for an address that is waiting on its link changes nothing about the account and sends a new link
  (the old link dies; counted against `VTT_VERIFY_RESEND_LIMIT`), and an OAuth sign-in whose provider vouches for the email takes
  the account over. A verified account is never touched. Sign-up answers `202` with the same text for a new, an unconfirmed
  and a confirmed address, so it does not reveal which addresses have accounts (a blocked address still gets `403`). Whatever
  password an unconfirmed account holds is replaced when its link is used.
- **OAuth:** the email is trusted only when the provider says it is verified (Google `email_verified`; GitHub's primary verified
  address from `/user/emails`; never Microsoft's, which is the nOAuth problem). Such accounts count as verified.
- **With approval:** the two gates are separate and verification comes first. The Admin page shows whether each request and user
  is verified, and approving an unverified account (or promoting it) is refused with `409`; rejecting or blocking is allowed.
  The administrators are emailed about a request once its address is confirmed.
- **Without SMTP** no link can be delivered, so sign-up asks for a password as before (`201`; `400` for a taken address),
  sign-ups are recorded as verified and administrator approval is the only check.
- **Existing accounts** from before verification existed count as verified, so an upgrade locks nobody out.

### Account approval

Every new account, by password or through an OAuth provider, starts **pending**. A pending account can sign in, and the web
app shows it a "waiting for approval" screen, but every `/api` route, `/user/jobs`, `/api-keys` and the job WebSocket answer
`403 {"detail": "Your account is waiting for an administrator's approval."}` until an administrator approves it. Accounts from
before approvals existed count as approved, and administrators are always approved (promoting a pending account approves it).

The **Admin** page lists pending requests (email, how they signed up, when) with their count. For each one:

- **Approve** activates the account and emails the user.
- **Reject** deletes the request and sends a short notice; the person may sign up again.
- **Block** does the same, and also records the email (trimmed and lower-cased) and the OAuth provider and subject, so a
  new sign-up with either is refused: `403 This email cannot register here.` for a password sign-up,
  `#error=registration_blocked` for OAuth.

Each new request also emails every active administrator. All of these emails need `SMTP_HOST`; without it, check the
Admin page for new requests. The registration rate limits (`VTT_REGISTER_RATE_LIMIT`, `VTT_OAUTH_RATE_LIMIT`) and the mail
caps apply as before. Endpoints: [docs/USER_MANAGEMENT.md](docs/USER_MANAGEMENT.md#registration-requests).

### Login names

The email is the login name; there are no usernames. Emails are trimmed and lower-cased, so they are unique in any letter
case. Start-up folds the stored emails and refuses to start if two accounts' emails differ only in
case, naming them so an administrator can resolve them (see [docs/USER_MANAGEMENT.md](docs/USER_MANAGEMENT.md)).

### Settings

Uploads are limited by `MAX_UPLOAD_SIZE` and every other request body by `VTT_MAX_BODY_SIZE` (see below). Environment settings (all optional):

| Variable | Default | Effect |
|---|---|---|
| `VTT_ALLOW_REGISTRATION` | `true` | `false` closes self-service sign-up; create users another way and promote with `python -m vtt_server.manage` |
| `VTT_LOGIN_RATE_LIMIT` / `VTT_REGISTER_RATE_LIMIT` | `10` / `5` | attempts per client address per 5 minutes before `429` (`0` disables) |
| `VTT_LOGIN_ACCOUNT_RATE_LIMIT` | `5` | failed sign-ins (and wrong "current password" entries in change-password and account deletion) per account email (in any letter case) per 15 minutes before `429`, from any address; a good one clears the count (`0` disables). Someone who knows an email can lock it out for up to 15 minutes by failing on purpose |
| `VTT_JOB_ADDRESS_RATE_LIMIT` / `VTT_JOB_RATE_LIMIT` | `60` / `30` | submissions per client address / per account per hour before `429`, shared by transcribe, diarize, detect-language and translate; every attempt counts, accepted or not (`0` disables) |
| `VTT_OAUTH_RATE_LIMIT` | `30` | OAuth sign-in and callback requests per client address per 5 minutes (`0` disables) |
| `VTT_MAIL_RECIPIENT_RATE_LIMIT` / `VTT_MAIL_RATE_LIMIT` | `5` / `200` | emails per recipient address / per server per hour; sign-up accepts any address, so this stops the server being used to flood a stranger. Over the cap a message is dropped and logged (`0` disables) |
| `VTT_MAX_ACTIVE_JOBS_PER_USER` | `10` | queued + running jobs per user before `429` (`0` disables) |
| `VTT_MAX_ACTIVE_JOBS` | `50` | queued + running jobs on the whole server before `503` (`0` disables) |
| `VTT_LOCAL_MAX_SECONDS` | `600` (10 minutes) | longest audio accepted for `engine=local` and diarization-only jobs, in seconds; over it the upload is refused with `413` before queuing. A local job with diarization needs about 1.1 GB per 10 minutes of audio and memory grows with length, so 10 minutes is what a 2 GB server holds. Not applied to `engine=openai`; `0` disables the limit (see `docs/AWS_EDGE.md`, "What fits in 2 GB") |
| `VTT_FFMPEG_TIMEOUT` | unset | ceiling, in seconds, on every ffmpeg call: core's conversions (normally scaled to the audio length, at least 60 s) and the server's own upload probe (10 s) and speaker-clip cut (30 s), which it can only shorten. A call that runs past it is killed; the job then fails with "Preparing the audio took too long and was stopped" (an upload probe is refused with `422`, a clip with `504`) and the queue moves on. Must be a positive number; the bundled production and edge compose files set `3600` (see `docs/AWS_EDGE.md`) |
| `VTT_MAX_JOB_RESTARTS` | `2` | how many times a job that was running when the server died is re-queued at start-up; the next time it is found running it is marked failed instead of looping (typically a job that runs the server out of memory). The count is stored with the job. `0` never re-queues a running job |
| `VTT_DATA_DIR` | system temp | where uploaded audio is stored; **use a persistent volume** so queued jobs survive a restart. With `VTT_MEDIA_STORE=s3` it is only a cache that is safe to lose |
| `VTT_MEDIA_STORE` | `local` | where uploaded audio lives: `local` (in `VTT_DATA_DIR`) or `s3` (a private bucket; `VTT_DATA_DIR` becomes a short-lived processing cache, emptied when a job finishes and trimmed by the sweeper). Anything else is refused |
| `VTT_MEDIA_BUCKET` | _(empty)_ | the bucket for `VTT_MEDIA_STORE=s3` (required then). Objects are `users/<user id>/jobs/<job id>/input.<ext>`; deleting a job, its expiry, the orphan sweep and account deletion delete them. Credentials are never configured: boto3 finds them (an instance role on AWS; `AWS_REGION` sets the region) |
| `VTT_MEDIA_ENDPOINT_URL` | _(empty)_ | another S3-compatible service for `VTT_MEDIA_STORE=s3` (for example a local MinIO while developing) |
| `CORS_ORIGINS` | _(empty)_ | comma-separated browser origins allowed to call the API, with credentials. Empty allows none, which is right whenever the web UI is served from the API's own origin or proxied to it (the bundled nginx and the Vite dev server do this; production and edge sit behind one Caddy). `*` is refused at start-up. The OAuth callback is a redirect, not a cross-origin call, so it needs no entry |
| `VTT_STATIC_DIR` | unset | folder with the built web app to serve at `/`. Unset: the copy packaged in the wheel (if present); empty: no web UI, API only |
| `MAX_UPLOAD_SIZE` | `4294967296` (4 GiB) | largest accepted upload in bytes. Uploads are streamed to disk and refused as soon as they pass the limit; the web app reads the limit from the server. Behind your own reverse proxy, raise its body limit too (nginx: `client_max_body_size`; the bundled frontend nginx has none) |
| `VTT_MAX_BODY_SIZE` | `1048576` (1 MiB) | largest accepted body, in bytes, for every `POST`, `PUT` and `PATCH` that is not a file upload (JSON and form routes, including a pasted transcript to translate). Over it the request is refused with `413` before it is parsed, chunked bodies with no `Content-Length` included. Upload routes (any route with a file field) use `MAX_UPLOAD_SIZE` instead and are found automatically |
| `VTT_SERVER_DATA_DIR` | `~/.local/share/vtt-transcribe-server` | `vtt-server` only: parent of the SQLite database, `jobs/` and `models/` (same as `--data-dir`) |
| `DATABASE_URL` | SQLite file (`vtt-server`: in the data dir) | `postgresql://user:pass@host/db` for PostgreSQL |
| `API_HOST` / `API_PORT` | `127.0.0.1` / `8000` | `vtt-server` listen address (`--host` / `--port`) |
| `VTT_DEFAULT_RETENTION_DAYS` | `7` | platform default: finished jobs are kept this many days (users can choose keep / delete / hold N days in their profile, per upload, or later on the job) |
| `VTT_DELETE_GRACE_MINUTES` / `VTT_DELETE_UNDOWNLOADED_HOURS` | `15` / `24` | policy "delete": removed 15 minutes after the first download, or 24 h after finishing if never downloaded |
| `VTT_SWEEP_INTERVAL_SECONDS` | `300` | how often expired jobs and their files are deleted |
| `VTT_UPLOAD_BUFFER_BYTES` | `1073741824` (1 GiB) | each user's rolling upload buffer, in bytes: recordings that are queued or processing plus retained results count against it (see [DESIGN](docs/DESIGN.md#upload-buffer)). A tier's `buffer_bytes` applies when smaller. An upload that would pass it is refused with `413`; space refills as jobs finish and results expire or are deleted. `0` turns the platform size off |
| `VTT_USER_STORAGE_QUOTA_BYTES` | _(unset = no cap)_ | the **default tier's** storage allowance: most audio one user may keep stored, in bytes (all their jobs, until deleted or expired). Other tiers set their own (see [Tiers](#tiers)). An upload that would pass it is refused with `413` and a clear message; the Profile page shows usage and the cap |
| `VTT_ORPHAN_GRACE_MINUTES` | `60` | the sweeper also deletes stored audio that no job points at (left by a crash between saving the upload and the job: folders in `VTT_DATA_DIR`, or objects in the S3 bucket), once older than this; in S3 mode it also clears cached audio of jobs not queued or running after this long |
| `VTT_PUBLIC_URL` | _(empty)_ | base URL used for links in emails (`<url>/?job=<id>`, `<url>/#verify-email=<token>`) |
| `VTT_EMAIL_VERIFY_HOURS` `VTT_VERIFY_RESEND_LIMIT` `VTT_UNVERIFIED_ACCOUNT_DAYS` | `24` / `3` an hour per address / `7` | how long a confirmation link works; how often one may be re-sent to an address (`0` disables the limit); how long an unconfirmed sign-up is kept (`0` keeps it) |
| `SMTP_HOST` `SMTP_PORT` `SMTP_USER` `SMTP_PASSWORD` `SMTP_FROM` `SMTP_STARTTLS` | `mail` / `25` / … / `noreply@$VTT_MAIL_DOMAIN` / `false` (compose); empty outside compose | outgoing email (sign-up and approval notices, new-request alerts to administrators, "your job is ready"). Compose points these at the bundled `mail` relay; set `SMTP_HOST` to your own server instead, or empty to switch email off. Without `SMTP_HOST` nothing is sent and nothing fails. Port 465 uses implicit TLS |
| `VTT_MAIL_DOMAIN` `VTT_MAIL_HOSTNAME` `RELAYHOST` `RELAYHOST_USERNAME` `RELAYHOST_PASSWORD` | `localhost` / `mail.$VTT_MAIL_DOMAIN` / _(empty)_ | the bundled Postfix `mail` service (compose only, not published on the host): sender domain, its HELO name, and an optional smarthost to send through. With no `RELAYHOST` it delivers directly; without SPF/DKIM/reverse DNS for your domain such mail is often filtered as spam |
| `ENVIRONMENT` | `development` | set `production` only when served over HTTPS (it makes session cookies HTTPS-only) and requires `SESSION_SECRET` |
| `SESSION_SECRET` | _(required with `ENVIRONMENT=production` and in compose)_ | signs the OAuth state cookie. At least 32 characters, or the server refuses to start; use the same value for every worker and replica, and keep it across restarts. Without it (outside production) each process invents its own, so Google/GitHub sign-in fails across restarts and workers. `scripts/generate_secrets.py` makes one |

Before exposing an instance to the internet:

- **Serve it over HTTPS** (for example Caddy in front). Passwords and tokens are otherwise sent in clear text.
- The login token is only ever sent in the `Authorization` header, never in a URL (`?access_token=` is refused). Speaker
  clips, downloads from the Jobs page and WebSockets, which cannot send a header, use a ticket instead: `POST /api/jobs/{id}/ticket`
  `{"purpose": "clip"|"download"|"ws"}` returns a random ticket for `?ticket=`, bound to that user, job and purpose. Download and
  WebSocket tickets last 60 seconds and work once; a clip ticket lasts 5 minutes and works repeatedly (an audio element
  asks for the same URL again on every seek). Tickets live in server memory, so they do not survive a restart. Still keep
  HTTPS on; the bundled Caddy keeps no access log.
- Generate real `SECRET_KEY`, `ENCRYPTION_KEY` and `SESSION_SECRET` values (`scripts/generate_secrets.py`) and never reuse the examples.
  The server refuses a `SECRET_KEY` shorter than 32 bytes, the built-in development key outside development mode, and any
  `JWT_ALGORITHM` other than `HS256`, `HS384` or `HS512`. `SESSION_SECRET` must be at least 32 characters, and must be set when
  `ENVIRONMENT=production` (the plain compose file requires it too); in development a missing one falls back to a random
  per-process secret with a warning, which breaks Google and GitHub sign-in across restarts.
- Changing a password (yourself, or an administrator's reset) signs that account out everywhere: older tokens stop working.
- The rate limits use the client's address. Behind a reverse proxy the server only sees the proxy, so uvicorn must read
  `X-Forwarded-For` from it: the image runs uvicorn with `--proxy-headers` and trusts the addresses in `FORWARDED_ALLOW_IPS`
  (default `127.0.0.1`). Set it to your proxy's address only, never `*`: a trusted address can name any client, so anything
  wider lets users pick their own address and dodge the limits. The proxy must also overwrite or append to `X-Forwarded-For`
  (Caddy and the bundled nginx do). `docker-compose.yml` fixes the frontend proxy at `172.30.0.10` and trusts only that;
  if the API port is also published to the internet, those direct clients are seen at their own address and are not trusted.
- Jobs and uploads are held on the server's disk (or in the S3 bucket) and in memory until their retention runs out (see
  [Retention, deletion and backups](#retention-deletion-and-backups)). Size the host for the local engines (`engine=local`
  wants 2 GB or more).
- Rate limits are per process and in memory, so they reset on restart and are not shared between replicas.

Report vulnerabilities privately through GitHub's "Report a vulnerability" (Security tab) rather than a public issue.

## Notes

- The Python base image is 3.12-slim; `.python-version` is 3.12.
- All dependencies are normal ones; the `dev` and `build` tooling sits in the `dev` dependency group (the package is
  published to PyPI by `release.yml`; `hatchling` is a dev dependency only for the packaging test).
- `/health` reports this package's `version` and, separately, the core's `core_version`.
- The PostgreSQL database and user names in the compose file (`vtt_transcribe`, `vtt_user`) and the `vtt-transcribe-*`
  container names are fixed, so existing deployments and volumes keep working across upgrades.
- Playwright end-to-end tests need browsers and the backend running; the backend and frontend unit tests do not.
