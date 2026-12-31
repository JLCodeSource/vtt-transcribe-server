# Changelog

All notable changes to vtt-transcribe-server. Versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

- **Deployment:** the hosted box can move from EC2 to a Lightsail server (`lightsail_enabled`, `dns_target`; both off by default).
  Hosts without an instance role can sign in to AWS with keys (`VTT_AWS_AUTH=keys`), and a box that is not the live one stays
  on standby (`VTT_STANDBY=on`), so it can never sweep the live media bucket. Steps: docs/AWS_EDGE.md, "Moving to Lightsail".

## 0.5.0

Security fixes for a server open to the public, and the project moves to maintenance mode. Sign-up can no longer be
pre-hijacked, the login token never appears in a URL, cross-origin access is off by default, `SESSION_SECRET` is
validated, every ffmpeg call has a ceiling, and production warns and fails its audit when it has no administrator. Also:
a Tiers section on the Admin page, a new maintenance page, edge CI smoke tests, a commit check, and rewritten docs.
**API clients:** `/auth/verify-email` now needs a `password`, `/auth/register` answers `202` when email is configured,
and `?access_token=` is refused. **Upgrading:** set a `SESSION_SECRET` of 32 or more characters.

- **Security:** the server refuses to start with a `SESSION_SECRET` shorter than 32 characters, and with none when
  `ENVIRONMENT=production`. A random per-process secret made OAuth sign-in fail across restarts and workers. Outside
  production a missing one still falls back to a random one, with a warning. `docker-compose.yml` now requires and
  passes `SESSION_SECRET` (it used to leave it out, so each worker had its own), and `scripts/generate_secrets.py`
  prints one. **Upgrading:** add a `SESSION_SECRET` (32+ characters) to your `.env`.
- **Security:** the transcript line patterns used for export no longer contain an overlapping whitespace group (CodeQL
  `py/polynomial-redos`). Output is unchanged.
- **New:** the Admin page has a **Tiers** section: every tier with its storage, retention, buffer and user count, and forms to
  create, edit and delete tiers in GB, MB and days (the API keeps bytes). Input is checked before it is sent, and the API's
  refusal (for example deleting a tier that users are on) is shown.
- **Change:** a user's tier on the Admin page is a picker fed by the tier list, replacing the "Change tier" prompt.
- **New:** the maintenance page has the vtt-transcribe logo, a short overview with links to the core library, the web
  app and the three repositories, and a notice per site: edge (which stays in maintenance as the test environment) says
  so and links to production; production says it is down for maintenance. Smoke test and audit recognise the page by
  its `data-vtt-maintenance` marker rather than its wording.
- **CI:** edge images are smoke-tested before they are pushed (`/health` must report the built SHAs), also published
  as `sha-<commit>` and `edge-local-sha-<commit>` for rollback by tag, and the live edge is smoke-tested after each
  publish, with failures reported in one GitHub issue.
- **CI:** a commit check on pull requests: Conventional type, subject of at most 72 characters, a `Bead:` footer on
  feat, fix, test and refactor commits, no empty commits and no empty refactors.
- **Maintenance mode:** Dependabot opens security updates only; the README says the project takes security fixes only.
- **Docs:** documentation and comments are written for anyone running their own copy, one-off migrations are labelled
  as such, and statements that no longer matched the code are corrected.
- **Dependencies:** av 18.1.1 (18.1.0 is yanked).
- **Security:** cross-origin access is off unless `CORS_ORIGINS` lists origins. The server used to allow every origin with
  credentials; the web UI is served from the API's own origin, so it needs none. `*` is refused at start-up.
- **New:** a sign-up request that has no active administrator to tell logs a warning naming the fix
  (`python -m vtt_server.manage promote EMAIL`), and the box audit's new `prod-admin` check fails while production has no
  active administrator. docs/AWS_EDGE.md gives the first-administrator step.
- **Security:** closes a sign-up pre-hijack. With email verification on, someone could sign up with a victim's address and
  their own password; if the victim then used the confirmation link, the account whose password the attacker knew became
  verified. Now sign-up takes only an address and stores no password, and the confirmation link is where the person chooses
  the password (`POST /auth/verify-email` takes `{token, password}`; the web app opens a "Choose your password" form). Any
  password an existing unconfirmed account holds is replaced when its link is used. Sign-up answers `202` with the same text
  for every address, and a repeat sign-up for an unconfirmed address leaves the account alone and sends a new link. Without
  SMTP nothing changes. **API clients:** `/auth/verify-email` now requires `password`, and `/auth/register` answers `202`
  (no body fields) when email is configured.
- **Security:** the login token no longer goes in URLs. `?access_token=` is refused everywhere (401). Speaker clips,
  downloads and WebSockets use `?ticket=` from the new `POST /api/jobs/{id}/ticket`: a random ticket bound to the user, job
  and purpose, valid 60 seconds and once for downloads and WebSockets, 5 minutes and repeatedly for clips (seeking). The web
  app asks for a ticket on every play and every download click. Download links used to answer 401 (a router-wide header
  check ignored the query); they work again. Tickets are in memory, so a restart ends them.
- **New:** `VTT_FFMPEG_TIMEOUT` (seconds) is an optional ceiling on every ffmpeg call. Core already applies it to its own
  calls (0.7.0); the server's upload probe and speaker-clip cut now honour it too. Production and edge compose set `3600`.
- **Change:** a job whose ffmpeg call times out now fails with "Preparing the audio took too long and was stopped"
  instead of the misleading "file could not be read" message, and the queue carries on with the next job.
- **Change:** the `local` extra requires `vtt-transcribe` 0.7.0 or later, like the base dependency.
- **Internal:** every route has a row in the access-control audit table, and a test fails for a route without one.
- **Dependencies:** filelock 4.3.0 (security advisories in 4.2.10).

## 0.4.0

Accounts for a public server: email-only sign-in, email verification, admin approval of sign-ups, tiers with per-user
storage and retention, a 1 GB rolling upload buffer, Google and GitHub sign-in, personal API tokens with an MCP server,
and job audio in S3 with the database on its own volume. Pins core 0.7.0 (bounded ffmpeg calls, no moviepy).

- **Change:** requires `vtt-transcribe` 0.7.0 or later.

- **New:** personal API tokens expire. `POST /api/tokens` takes `expires_in_days` (1 to 3650, default 90, `null` for
  never); an expired token is refused with 401 and is not marked as used. The Profile page lists a user's tokens (name,
  prefix, created, last used, expires), makes one (shown once) and revokes one. Start-up adds `personal_access_tokens.expires_at`;
  tokens made before this have no expiry.
- **Change:** passwords are hashed with `bcrypt` directly; the unmaintained `passlib` is gone, so `bcrypt` is no longer
  capped below 5 and the test suite needs no warning filter. The hash format is unchanged (bcrypt `$2b$`, cost 12), so
  every existing password keeps working and nothing needs migrating. Hashing a password over 72 bytes now raises instead of
  truncating (sign-up, change-password and administrator reset already refuse them); checking one still compares the first
  72 bytes, so an old account is not locked out.
- **New:** email verification. With SMTP configured, a password sign-up gets a single-use, time-limited confirmation link
  (token stored hashed) and cannot sign in until it is used (`POST /auth/verify-email`; `POST /auth/resend-verification`,
  rate-limited). Unconfirmed sign-ups expire after `VTT_UNVERIFIED_ACCOUNT_DAYS` (7). An unverified account never blocks the
  real owner: a new sign-up, or an OAuth sign-in with a provider-verified email, replaces it. Administrators see who is
  verified and cannot approve (or promote) an unverified account. The "request received" emails now follow confirmation.
  Without SMTP nothing changes: sign-ups count as verified and approval is the only check.
- **Upgrade:** start-up adds `users.email_verified` and the token columns; every existing account counts as verified.
- **New:** tiers. Named plans (storage allowance, output retention, upload-buffer size) that administrators create and edit
  (`/admin/tiers`), assign per user and can override per user for retention; the Admin page shows each user's tier,
  usage and retention, and Profile shows the plan. `VTT_USER_STORAGE_QUOTA_BYTES` is now the default tier's allowance.
  Retention order: administrator override, the job's choice, the user's default, the tier, the platform default.
- **New:** a rolling upload buffer per user (`VTT_UPLOAD_BUFFER_BYTES`, default 1 GiB, 0 = off; a tier's `buffer_bytes`
  when smaller wins). Recordings that are queued or processing, plus retained results, count against it; an upload
  that would pass it gets `413` saying how much is free. Capacity refills as jobs finish and as results expire or are
  deleted. Profile shows used and free (`buffer` in `GET /api/profile`).
- **Fix:** storage usage (the cap check, Profile and the Admin list) now counts what the media store holds, including
  the S3 bucket, instead of summing the sizes recorded in memory, and is measured off the event loop. This replaces
  `transcription.stored_bytes`.
- **Upgrade:** start-up adds the `tiers` table with the default tier `basic` (all settings follow the platform) and puts
  every account on it; nothing changes until an administrator edits a tier.
- **New:** personal API tokens (`POST/GET/DELETE /api/tokens`): shown once, stored as a SHA-256 hash, revocable, and
  accepted as a bearer token on every route through the usual approval gate. A token cannot make tokens.
- **New:** `vtt-mcp`, an MCP server (FastMCP, pinned) that exposes the API to MCP clients: submit a recording (url or
  upload), list jobs, status, transcripts, versions, translation and diarization. See `docs/MCP.md`.
- **New:** `engine=local` (and diarization-only) uploads longer than `VTT_LOCAL_MAX_SECONDS` (default 600 s) are refused
  with `413` before queuing, because a local job needs about 1.1 GB per 10 minutes of audio. `0` disables the limit.
- **New:** a job that was running when the server died is re-queued at most `VTT_MAX_JOB_RESTARTS` times (default 2),
  then marked failed with a reason, instead of looping on an out-of-memory crash. The count is stored with the job.
- **Breaking:** the email is the only login name; usernames are gone from sign-up, sign-in, the API, the web app, the
  admin page, the `manage` CLI (`promote EMAIL`) and emails. The sign-in form's `username` field carries the email.
  Emails are stored trimmed and lower-cased and are unique in any letter case.
- **Upgrade:** start-up folds existing emails and keeps every account and its jobs. It refuses to start, naming the
  accounts, if two emails differ only in case; resolve them by hand. The `users.username` column stays, unused.
- Tokens now name the account id; tokens issued before the upgrade stop working, so everyone signs in again.
- **Security:** an OAuth sign-in creates a new account only from an email the provider verified (`email_unverified`
  otherwise, which covers Microsoft); accounts already bound to their provider subject sign in as before.
- **New:** uploaded audio can live in S3 instead of on the server's disk (`VTT_MEDIA_STORE=s3`, `VTT_MEDIA_BUCKET`;
  credentials from the instance role, none in config). `VTT_DATA_DIR` then holds only a processing cache that is safe to
  lose: a job finishing drops its copy, the worker and the speaker tools fetch the audio back when needed, and the
  sweeper trims what is left. Deleting a job, retention expiry, the orphan sweep and account deletion delete the S3
  objects. Local storage stays
  the default.

## 0.3.0

A security and deployment release: the findings of a full security audit are fixed, and the server can now run in
production behind an HTTPS reverse proxy.

- **Security:** OAuth accounts are now keyed on the provider's stable user id, not the email. Microsoft does not verify the
  email claim (nOAuth), so a user in another tenant could set a victim's address and sign in to the victim's account. The
  database gains `users.oauth_subject` (Google `sub`, GitHub user id, Microsoft `tid:oid`; added automatically on start-up).
- Existing OAuth accounts link themselves on their next sign-in when the provider verifies the email (Google, GitHub).
  **Existing Microsoft accounts cannot link that way** and are refused with "already registered with a different login
  method" until an administrator removes the old account or binds its subject.
- A provider token with no stable subject, or a GitHub API failure, now ends in a failed sign-in (`oauth_failed`).
- **Security:** per-address rate limits see the real client behind a reverse proxy: trust forwarded headers only from
  the proxy's address (`FORWARDED_ALLOW_IPS`), never `*`. Sign-in, registration and other open routes are rate limited.
- **Security:** uploads are capped before they are parsed (`/api/transcribe`, `/api/diarize`, `/api/detect-language`),
  and every job route checks that the job belongs to the caller. Account and auth fixes from the audit (password and
  session handling).
- **New:** optional per-user storage cap (`VTT_USER_STORAGE_QUOTA_BYTES`; uploads past it get `413`, usage shows on
  Profile), and the retention sweep also removes job folders left by a crash. It checks the database first and skips a
  round if the database cannot be read.
- **New:** a privacy notice (linked from sign-in and the footer) with the real retention figures. Deleting an account
  now also removes the folders of jobs that were not loaded in memory.
- **New:** when `ENVIRONMENT=staging`, every page shows a "test data only" banner in the HTML itself.
- **Deployment:** `deploy/aws-test` runs an edge stack (latest main) and a production stack (a pinned release with
  PostgreSQL) side by side behind Caddy with Let's Encrypt, on a hardened host (ufw, fail2ban, unattended upgrades, swap,
  log rotation), with DNS and OpenTofu state as code, a memory budget for a 2 GB host and an exposure audit. See
  `docs/AWS_EDGE.md`.
- Engineering: strict checks (ruff format, `pytest -W error`, svelte-check, ESLint flat config, Prettier) and security
  scans in CI; dependency updates (including minimatch for an npm advisory).

## 0.2.2

- **Fixed:** sign-up on a fresh PostgreSQL database. The Docker Compose setup shipped an SQL init script whose tables did not
  match the app, so the first registration failed. The script is gone and the app creates its own schema (SQLite is unaffected).
- Dependency updates: Python and frontend packages (including jsdom 31, dnspython 2.9.2), the Node 26 base image for the
  frontend build, and the GitHub Actions used by CI. The Dependabot config no longer proposes bcrypt 5, TypeScript 7 or newer
  Python base images, which break the build.
- Tests: the queue tests no longer depend on timing, and the browser end-to-end specs were repaired and gained a versions spec.

## 0.2.1

- A speaker-identification version now says what was asked for and what was found: re-running with 3 speakers on a recording
  with 2 voices reads "3 requested, 2 found" instead of "3 speakers" ("Auto (N found)" and "N speakers" when they match are
  unchanged). The wording is derived when shown, so versions stored by earlier releases are corrected too; names you gave a
  version yourself are kept. `GET /api/jobs/{id}/versions` also reports `found` for each version.

## 0.2.0

Every version of a job's output is kept.

- The original-language text is stored once, never changes, and is always exportable.
- Translating adds a language version; choosing another language no longer replaces the current output. Each language can
  be selected, exported (including a bilingual file with original and translation together) and deleted on its own.
- Each speaker-identification run is its own version: re-running with a different number of speakers adds one; merge, split
  and rename edit only the active version; switch the active version, rename it, or delete it (never the last).
- API: `GET /api/jobs/{id}/versions`; `language=` and `diarization=` on `segments`, `speakers`, speaker clips and `download`;
  `bilingual=true`; `PUT /diarizations/active`, `PUT|DELETE /diarizations/{id}`, `DELETE /translations/{language}`;
  `translate` and `rediarize` add versions. Existing fields (`translated=true`, `translated_to`) still work.
- Web UI: language switcher, speaker-version selector with re-run, side-by-side view, export of the chosen combination.
- Migration: jobs saved by 0.1.0 are converted at startup and written back (their translation becomes a language entry, their
  speaker state diarization `d1`; the result reads in the original language again). Retention and deletion cover all versions.
- Uploads: streamed to disk, `MAX_UPLOAD_SIZE` honoured (default 4 GiB); translation languages come from the server.

## 0.1.0

First public release.

- FastAPI server with accounts (username/password and OAuth), per-user encrypted OpenAI keys, administration page.
- Persistent first-in-first-out job queue (one worker): queue position, per-step progress, cancel, survives restarts;
  SQLite or PostgreSQL.
- Results kept until a per-item, per-user or platform retention policy deletes them (`VTT_DEFAULT_RETENTION_DAYS`).
- Speaker diarization (sherpa-onnx, CPU only), speaker review (rename, merge, split, listen to samples), translation.
- Optional key-free local engine (`pip install "vtt-transcribe-server[local]"`): faster-whisper and local translation.
- Svelte web UI served by the same process (bundled in the wheel and in the Docker image): upload several files,
  Jobs page, Profile page with defaults, retention and key management; light and dark themes.
- Email notifications over SMTP (welcome message, job finished or failed); docker compose runs a local Postfix relay.
- `vtt-server` command (`vtt-server init` writes a `.env` with fresh secrets), PyPI package and GHCR Docker images
  (lean and `local` variants).
