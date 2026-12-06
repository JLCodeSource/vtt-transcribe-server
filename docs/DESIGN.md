# Design: vtt-transcribe-server

One implementation (the `vtt-transcribe` core, from PyPI) behind one HTTP API and one frontend, deployed as a single
Docker image. The browser-only app [vtt-transcribe-web](https://github.com/JLCodeSource/vtt-transcribe-web) is the
functional reference for the UI; the server exists for what a browser cannot do well (long files, server-side models,
accounts, history).

## 1. Core dependency

`vtt-transcribe[sherpa]>=0.7.0` from PyPI (sherpa-onnx, CPU, ~46 MB models, no token, no torch). One optional extra,
`local` (`vtt-transcribe[local]`: faster-whisper + sentencepiece, still no torch). pyannote/torch (core's `diarization`
extra) is deliberately not used: one diarizer, no HF token and a small image. The server never re-implements
transcription, translation, diarization or speaker logic; it orchestrates core classes (`VideoTranscriber`,
`LocalTranscriber`, `AudioTranslator`, `LocalTextTranslator`, `SherpaDiarizer`, and `vtt_transcribe.speakers` for
rename/merge/split/export/translate_segments) and owns only jobs, storage, the HTTP API and the sample-clip endpoint.

## 2. Job model

A job is one uploaded file moving `pending (queued) -> processing -> completed | failed | cancelled`.
`routes/transcription.py: jobs` is the in-memory working set; every change is written through to the `transcription_jobs`
table (`vtt_server/jobstore.py`) and reloaded at startup (`jobqueue.recover`), so queued work and finished results survive a
restart. Per job:

| Field | Meaning |
|-------|---------|
| `engine`, `diarize`, `diarizer`, `num_speakers`, `translate_to` | options chosen at creation |
| `raw_transcript` | engine output before speaker labels |
| `segments` | the **immutable original**: `[{start, end, text}]` in the spoken language. Never edited, always exportable |
| `translations` | `{language: {texts: [...], engine, source, created_at}}`: one entry per language, added by translating; the original is untouched |
| `diarizations`, `active_diarization` | `[{id, label, num_speakers, method, created_at, turns, labels, names}]`: one entry per diarization run. `turns` are the raw diarizer output, `labels` the speaker id per segment (what merge/split edit), `names` the display names |
| `result` | derived: the original text with the active diarization's names (`[HH:MM:SS - HH:MM:SS] Name: text`); used by the websocket and listings, never a translation |
| `audio_path` | stored upload under `VTT_DATA_DIR/<job_id>/`, kept for sample clips + re-diarization, removed by `DELETE` or retention. With `VTT_MEDIA_STORE=s3` that path is a cache: the upload lives in the bucket (`users/<user>/jobs/<job>/`) and is fetched back when needed (`vtt_server/media.py`) |
| `status`, `step`, `progress`, `message`, `queue_position` | queue state: `step` is queued/detecting/transcribing/diarizing/translating/done; `progress` is 0..1 overall |
| `retention_mode`, `retention_days`, `expires_at`, `downloaded_at` | retention policy and the computed deletion time |
| `secret` | request-supplied API key, encrypted with `ENCRYPTION_KEY`, kept only until the job ends (never returned) |

### Versions: nothing is dropped

Re-rendering costs far more than storage, so every rendering is kept (`vtt_server/versions.py`):

- **Original text** is stored once and never changes. Every export can ask for it.
- **Translations** are per language. Translating to a new language *adds* an entry; a language that exists is returned as it
  is unless `replace` is set. Any one can be deleted; the original and the others stay.
- **Diarizations** are per run. `POST rediarize` (any speaker count, or automatic) *adds* a version and makes it active; the
  old ones remain. Rename, merge and split edit only the **active** version's `labels` / `names`; switching the active version
  is free; versions can be renamed and deleted (never the last one). Speaker sample clips and default exports follow the
  active version, and `turns` are kept so a version never needs the model again.
- **Exports and views** pick the pair explicitly: `language` (`original` or a stored translation) and `diarization` (an id;
  default the active one). `bilingual=true` puts the original and the translation in one file (two lines per segment; two lines
  per cue in srt/vtt; both fields in json).
- **Retention and deletion** act on the job, so every version goes together. Everything lives in the one job row (JSON), so
  persistence, expiry and `DELETE` need no special cases.

Speaker ids are stable within a version (`SPEAKER_NN` from the diarizer). Names are a presentation layer: every export renders
through `speakers.display_name`, so a rename shows up everywhere as `Name: text`. Translation never sends speaker names to the
model (only `[ts] text` lines, zipped back by index), so rename/merge/re-run before or after translating cost nothing.

**Older jobs.** A job stored in the legacy layout (speaker, translation and names inside each segment, a translation replacing the
result) is converted in place on startup, and on first use of a job already in memory, and written back: its single
translation becomes one `translations` entry, its speaker state becomes diarization `d1` (raw turns were not kept, so `turns`
is empty; the labels are the record), and `result` is rebuilt from the original text. The conversion is idempotent and loses
nothing.

### Queue

`vtt_server/jobqueue.py`: one asyncio task (started on first submit and at startup) takes the pending job with the lowest
`queue_seq` and runs it to the end before looking at the next one, so jobs never overlap and order is strictly FIFO, even
when the server is idle. Every submission is persisted first (row + audio on disk). On startup `recover` loads all rows;
`pending`/`processing` ones become `pending` again, in creation order. Cancel: a waiting job is cancelled at once; a running
job gets `cancel_requested` and stops at the next checkpoint (step boundary, or the next `progress_callback` report, which
raises `JobCancelled`). The in-flight engine call itself is not killed. Because the queue is in-process, run one API process.

Progress: `plan_for(job)` lists the steps a job needs and weights them (detecting 5, transcribing 60, diarizing 20, translating
15) into one overall fraction. Engines that report fractions move the bar inside a step: `with_progress` passes
`progress_callback(fraction, message)` to core's `transcribe` when its signature declares that parameter (core >= the release
that adds it); older cores just advance step by step. Live events still flow over `WS /ws/jobs/{id}`; the Jobs page polls
`GET /api/jobs` (2 s while anything is active).

### Retention

`vtt_server/retention.py`. A policy is `keep` (until the user deletes), `delete`, or `hold N days`.
`hold`: expires N days after the job finished. `delete`: expires `VTT_DELETE_GRACE_MINUTES` (15) after the first download
(`GET .../download` stamps `downloaded_at`); if never downloaded, `VTT_DELETE_UNDOWNLOADED_HOURS` (24) after finishing.
Failed and cancelled jobs follow the same policy from their end time. Resolution order (`retention.resolve`): the administrator's per-user override, the item's choice, the user's profile
default, the user's tier, the platform default `hold VTT_DEFAULT_RETENTION_DAYS` (7). Tiers (`tiers` table, `users.tier_name`,
default `basic`) and the override (`users.override_retention_*`) are managed through `routes/admin_tiers.py` and `routes/admin.py`;
after a change, `transcription.reapply_retention(user)` re-resolves the user's jobs, using `chosen_retention` (what the
submitter picked, or null) stored with each job. A tier's `buffer_bytes` sizes the rolling upload buffer (see Upload buffer).

`users.tier_name` has a foreign key to `tiers.name` on databases created with tiers, but not on databases that existed
before tiers: the start-up schema upgrade (`_add_missing_columns`) only adds columns, never constraints. That is safe because the
default tier is seeded in the same start-up, before any request; the only writers of `tier_name` are the column default
(`basic`) and `PUT /admin/users/{id}/tier`, which looks the tier up first (404 if absent); and `DELETE /admin/tiers/{name}`
refuses a tier that has users and the default tier. So no path can leave a user pointing at a missing tier; the constraint
is a backstop on new databases, not something the application relies on. `expires_at` is recomputed whenever the policy or
`downloaded_at` changes. The sweeper (`app._sweep_loop`, every `VTT_SWEEP_INTERVAL_SECONDS`) calls
`retention.sweep(jobs, delete, now)`, which removes expired finished jobs (memory, audio directory, DB row); `now` is a
parameter, so tests inject the clock. Running or queued jobs are never swept.

### Email verification

`vtt_server/email_verification.py`. A password sign-up (only while `mailer.email_configured()`, because a link needs SMTP)
takes only an address: `routes/auth.register` creates the user with `email_verified = false`, a throwaway password hash nobody
knows, and a random token whose SHA-256 and expiry sit in `verification_token_hash` and `verification_expires_at`.
`POST /auth/verify-email` takes `{token, password}`, finds the user by hash, checks expiry, stores the password hash, marks them
verified and clears the token, so a link works once. The password therefore comes only from whoever holds the link, which
closes pre-hijacking: an attacker who signs up with a victim's address (and any password) cannot make the victim confirm an
account whose password the attacker knows. Storing the sign-up password and verifying it in place would allow exactly that.
Letting the link-holder choose the password is stronger than "a repeat sign-up changes nothing", which
would not help: the first sign-up alone, with the attacker's password, is the attack. The web app learns which mode
applies from `email_verification` in `GET /oauth/providers`, hides the sign-up password field, and `#verify-email=<token>` opens
the `ConfirmEmail` form instead of confirming at once. Without SMTP, sign-up takes a password and `201` as before. `/auth/token` refuses an unverified account with 403 after the password checks out. The column's
server default is true, so the start-up schema upgrade (`_add_missing_columns`) marks every account that predates the column verified. Combining
with approval: verification is first and approval second, independent flags. The admin API exposes `email_verified`, and
`approve` and `make-admin` return 409 for an unverified account (the `manage` CLI does not: an operator with the database is
already trusted). The "request received" and new-request mails go out after verification, so an unconfirmed address is only
ever sent the link. Squatting: `is_unclaimed(user)` (unverified, password) accounts hold nothing. A repeat sign-up for one
(`routes/auth._sign_up_by_link`) leaves it as it is and sends a fresh link (replacing the old token; per-address limit shared
with resend), a trusted OAuth identity (`routes/oauth.get_or_create_oauth_user`) deletes and replaces it, and a confirmed
account is never touched. Sign-up answers `202` with the same body for a new, an unconfirmed and a confirmed address, so it
does not reveal which have accounts (blocked emails still get `403`). An unverified account can never have been used because
sign-in needs verification. Unconfirmed accounts are purged by the sweep
loop (`purge_unverified`). OAuth identities set `email_trusted` only for Google `email_verified` and GitHub's primary verified
address; accounts created that way are verified.

### Upload buffer

`vtt_server/usage.py` is the one accounting of what a user has stored; the storage cap and the buffer both read it, and it
is measured in a worker thread because S3 mode lists the bucket. `Usage.audio` is what the media store holds for the
user's jobs (local folders, or the bucket's objects), not the `file_size` recorded on the job; `in_flight` is the part
of that belonging to queued or processing jobs; `outputs` is the retained texts.

The buffer (`access.buffer_cap`: `VTT_UPLOAD_BUFFER_BYTES`, default 1 GiB, or the tier's `buffer_bytes`, the smaller
winning) counts `in_flight + outputs`. `_store_upload` takes the tighter of the room under the storage cap and under the
buffer and refuses the copy (413) as soon as the stream passes it, so an over-limit file is never stored whole; exactly
filling it passes. Nothing is stored as a running total, so capacity refills by itself: a finished job's recording
leaves `in_flight`, and deleting a job or the sweeper expiring it drops its outputs.

Design decisions:

- **Outputs count at their stored size**: the UTF-8 JSON length of `result`, `raw_transcript`, `segments`,
  `translations` and `diarizations`, which is what the database holds, not a nominal size.
- **A finished job's recording leaves the buffer** the moment the job ends, because the buffer is the window for work
  waiting to be processed. The server still keeps that audio (speaker clips, re-diarization), so it keeps counting
  towards the storage cap until the job is deleted or expires. There is no separate "kept audio" setting; one
  would count in the buffer.
- **The tier's `buffer_bytes` of 0 means "no tier limit"** (the platform size still applies); `VTT_UPLOAD_BUFFER_BYTES=0`
  turns the platform size off, so a user with neither has no buffer.
- **The check is made once, before the copy.** Two uploads started at the same instant can both see the same free
  space, as with the storage cap; the next submit sees the truth.

### Email and profile

`vtt_server/mailer.py` (SMTP via env, plain text + HTML, sent from a worker thread, failures logged) sends the sign-up confirmation link and a ready/failed mail when a job ends (not on cancel), to owners who have not opted out
(`users.notify_job_ready`). Without `SMTP_HOST` it logs "skipped"; docker compose ships a Postfix `mail` service and points `SMTP_HOST` at it. Tests swap `mailer.transport_factory` for a fake. `routes/profile.py` (`/api/profile`): retention default, opt-out, default options,
OpenAI key (the existing encrypted `api_keys` table; only a `****abcd` hint is returned), and self-service account deletion
(password required; removes jobs, audio and keys). When an openai job or translation has no key it falls back to the stored one.

## 3. API

All under `/api`, JSON unless noted, signed-in users only; jobs are scoped to their owner (administrators see all).

| Endpoint | Purpose |
|----------|---------|
| `GET /engines` | engines (`openai`, `local`) with `available`, `max_speakers`; drives the UI picker |
| `POST /transcribe` (multipart) | `file`, `engine`=openai\|local, `api_key` (openai; optional if a key is saved in the profile), `diarize`, `num_speakers`, `translate_to`, `retention_mode`, `retention_days`; the job is queued (`status: pending`) |
| `POST /diarize` (multipart) | diarization only: `file`, `num_speakers`; result is text-less segments |
| `GET /jobs[?all=true]` | the caller's jobs newest first with `step`, `progress`, `queue_position`, `expires_at` (`all` = administrators) |
| `POST /jobs/{id}/cancel` / `PUT /jobs/{id}/retention` `{mode, days}` | cancel a queued/running job; change keep/delete/hold |
| `GET /jobs/{id}` | status + options (no bulky fields); `WS /ws/jobs/{id}` pushes progress/result |
| `GET /jobs/{id}/versions` | what exists: the original (language, segment count), every translation, every diarization (`id`, `label`, `speakers`, `created_at`, `active`) |
| `GET /jobs/{id}/segments[?language=&diarization=]` | structured transcript for one pair: segments (`text` original, `translation` for `language`, `speaker_id`, display `speaker`) + speaker summaries. `language` omitted = latest translation, `original` = none; `diarization` omitted = active |
| `POST /jobs/{id}/translate` `{target_language, api_key, engine, replace}` | **adds** a language version (core's `AudioTranslator` or the local model); an existing language is returned (`existing: true`) unless `replace`; 502 if the model returns a different line count |
| `DELETE /jobs/{id}/translations/{language}` | delete one translation (never the original) |
| `PUT /jobs/{id}/diarizations/active` `{id}` / `PUT /jobs/{id}/diarizations/{id}` `{label}` / `DELETE /jobs/{id}/diarizations/{id}` | switch the active version / name a version / delete one (not the last) |
| `GET /jobs/{id}/speakers` | per speaker: `id`, `name`, `display_name`, `seconds`, `segment_count`, `sample_text`, up to 3 `samples` (longest turns, capped 8 s) |
| `GET /jobs/{id}/speakers/{sid}/clip[?start&end]` | WAV excerpt cut from the stored audio with ffmpeg (<= 15 s); plain `<audio src>` target, authorised by `?ticket=` (clip ticket) |
| `POST /jobs/{id}/ticket` `{purpose: clip\|download\|ws}` | a short-lived ticket for `?ticket=` (see "The login token never goes in a URL" below); owner or administrator, `Authorization` header only |
| `PUT /jobs/{id}/speakers/{sid}` `{name}` / `PUT .../speakers/names` `{names}` | rename one / many; blank clears |
| `POST /jobs/{id}/speakers/merge` `{source_ids, target_id}` | fold voices that are one person; target keeps its name |
| `POST /jobs/{id}/speakers/{sid}/split` `{segment_indices}` | move the picked lines to a new speaker (`new_speaker_id`) |
| `POST /jobs/{id}/rediarize` `{num_speakers}` | run diarization on the stored audio again: **adds** a version (`new_diarization`) and activates it; the others are kept |
| `GET /jobs/{id}/download?format=txt\|vtt\|srt\|json&language=&diarization=&bilingual=` | export one chosen pair with `Name: text` (VTT uses `<v Name>`); `bilingual=true` = original and translation together; `translated=true` is the legacy "latest translation" flag; a plain link authorises with `?ticket=` (download ticket) |
| `DELETE /jobs/{id}` | forget job + delete audio |

`/api/detect-language` and `/api/translate` take raw text. The `/user/jobs/*` routes are the per-user job history.

Decisions worth knowing:

- **The login token never goes in a URL; tickets do.** An `<audio src>`, a download link and a WebSocket cannot send
  `Authorization`, and query strings end up in proxy logs, browser history and `Referer`. So a signed-in client calls
  `POST /api/jobs/{id}/ticket` (header only) and puts the returned random string in `?ticket=`.
  - A ticket is bound to one user, one job and one purpose (`clip`, `download` or `ws`), is kept in server memory
    (`vtt_server/tickets.py`; one process, like the job table) and is useless as a bearer token or on any other route.
  - `download` and `ws` tickets last 60 seconds and are used once. A `clip` ticket lasts 5 minutes and can be used
    repeatedly, because an audio element repeats its request on every seek; the web app asks for a new one on every play.
  - Why a ticket on the WebSocket URL and not a first message: the same dependency, ownership check and refusal path
    serve all three URL kinds, and a connection that fails to authenticate is refused before it is accepted.
  - A ticket is checked against the user's current state when it is used: a deactivated or not-yet-approved account is
    refused. Changing a password does not cancel live tickets (they are gone within 5 minutes).
  - `?access_token=` is not read anywhere; a link that still carries one gets 401. Personal API tokens are header-only too.
- **Split is line-based, not embedding-based.** The web app re-clusters voice embeddings in the browser; core does not
  expose embeddings, so the server lets the reviewer pick the lines that belong to someone else, and offers `rediarize`
  with a corrected `num_speakers` for the automatic route. If core later exposes embeddings (or a `split` helper) the
  endpoint can grow an `auto: true` mode without changing its shape.
- **Defaults follow the web app**: unnamed speakers are `Speaker N`; clips are the 3 longest turns capped at 8 s.
- **No API key or token for diarization**: sherpa needs nothing (legacy
  `hf_token`/`device`/`diarizer` form fields are ignored). `api_key` is required only for `engine=openai`.
- **Models** download on first use into `VTT_MODEL_DIR` (`/app/models`; mount a volume or bake them into the image
  at deploy time).

## 4. Engines

The pipeline asks `vtt_server/engines.py` for the engine; everything else is engine-agnostic.

- `openai`: core `VideoTranscriber` with the caller's key.
- `local` (key-free): core's `LocalTranscriber` (faster-whisper, model `VTT_LOCAL_MODEL`, default `small`, cached under
  `VTT_MODEL_DIR/whisper`) and `LocalTextTranslator` (M2M100 418M). It needs the `local` extra
  (`uv sync --extra local`, or `docker build --build-arg SYNC_ARGS="--extra local"`, ~930 MB vs ~530 MB lean). Availability is
  detected at runtime (`engines.local_engine_available()`): in the lean image `POST /transcribe` answers 501 and
  `GET /engines` reports `available: false`, so the UI disables the option (" — not installed"). A job remembers its engine;
  `POST /jobs/{id}/translate` uses it (local = no key) unless the body overrides `engine`. Translation with `engine=openai`
  still needs the caller's key.

## 5. Frontend alignment with vtt-transcribe-web

Same flow and vocabulary, different backend: engine picker -> options (diarize, number of speakers, translate) ->
progress -> transcript -> **speaker review** -> exports. Components (`frontend/src`):

| Web app | Server frontend |
|---------|-----------------|
| `EnginePicker` (engine, diarize, speaker count) | `FileUpload` options, engines from `GET /engines` |
| `SpeakerReview` (name, play samples, merge, split) | `SpeakerReview.svelte` (same affordances; samples are server clips; split = pick lines) |
| `TranscriptViewer` (translated toggle, `Name: text` exports) | `TranscriptViewer.svelte` + Translate box, JSON export |
| `lib/speakers.ts` logic in-browser | core `vtt_transcribe.speakers` (same operations, same defaults), used by the server |
| Review step before translation | translation runs after (or at) upload; review can happen before or after because names are not sent to the model (a deliberate difference) |

Parity is kept by (a) mirroring the operation set (name/merge/split/rediarize-by-count, `Name: text`, `Speaker N`),
(b) a short checklist in PRs touching either UI, and (c) the shared vocabulary above. A shared Svelte package is not extracted: it would only pay off with a third surface.

## 6. Deployment

One Dockerfile, two interchangeable shapes: `api` (API only; the frontend is a separate nginx image, `compose --profile frontend`)
and `api-ui` (same API with the built frontend bundled and served at `/` via `VTT_STATIC_DIR`; single container, recommended for
prod). The frontend only uses relative `/api` and `/ws` URLs, so both work unchanged. Both images are ~530 MB (ffmpeg
is the static binary shipped by `imageio-ffmpeg`, not the ~450 MB apt package). There is no separate worker
image: jobs run inside the API process. Defaults: SQLite for a single small host,
Postgres via compose when needed; `SECRET_KEY`, `ENCRYPTION_KEY`, `SESSION_SECRET` from the host's secret store.

- **Host**: any machine that runs Docker, behind an HTTPS reverse proxy (Caddy, Traefik, nginx). Sherpa is CPU-only and
  small, so no GPU is needed; the `local` Whisper engine sets the real memory floor (see `AWS_EDGE.md`, "What fits in 2 GB").
  The repository's own production and test environment run on one small AWS box: [AWS_EDGE.md](AWS_EDGE.md).
- **Registry**: `ghcr.io/jlcodesource/vtt-transcribe-server`: `<version>` and `<version>-local` per release, `latest` and `local`
  for the newest release, and `edge` / `edge-local` plus `sha-<commit>` for builds of `main` (see the README, "Edge builds").
- **CI/CD**: `ci.yml`, `docker-build-test.yml`, `frontend-ci.yml`, `security.yml` and `commit-check.yml` check every change;
  `release.yml` publishes a tagged release; `edge.yml` publishes `edge` images from `main`. Deployment is separate: the
  box pulls images itself (`deploy/aws-test/update.sh`), so no workflow holds credentials for it.
- **Health and rollback**: `/health` for the platform check; rollback = run the previous version tag. Persistent state lives only in the
  database, the media store and the volumes, so images are disposable.
- **First-boot model prefetch** (optional): `python -c "from vtt_transcribe.sherpa_diarization import ensure_models; ensure_models()"`
  downloads the diarization models ahead of the first job instead of on first use.

## 7. Known limits and options

1. The local Whisper model is one per deployment (`VTT_LOCAL_MODEL`), not chosen per request.
2. Auto-split by voice embedding needs core to expose embeddings; until then split is line-based.
3. If pyannote quality is ever needed, add it as a separate image variant (core's `diarization` extra), not a default.
