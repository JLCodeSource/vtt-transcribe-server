# MCP server: use your vtt account from an MCP client

`vtt-mcp` lets an MCP client (Claude Desktop, Claude Code, and others) use a vtt server as you: submit a recording, list
your jobs, follow one, read a transcript, list its versions, and ask for a translation or a new diarization.

It holds no accounts or data of its own. Every tool calls the vtt HTTP API with your personal API token, so sign-in,
account approval, ownership, the storage quota and the rate limits are the API's own. A refused request (an
account still waiting for approval, a full quota, too many jobs) comes back to the client as the API's reason. No tool
takes a password, token or OpenAI key as an argument. Transcription with `engine=openai` uses the OpenAI key saved in
your vtt profile.

## 1. Make a personal API token

A personal API token acts as you, so treat it like a password. It goes only in the `Authorization: Bearer` header, never in a URL or query string (the server refuses it there, because URLs are logged). It is shown once, stored only as a hash on the server,
and can be revoked at any time. It expires after 90 days unless you ask for another lifetime (`expires_in_days`, 1 to 3650)
or for none (`null`); an expired token is refused with 401 like a revoked one. You can also make, list and revoke tokens on
the web app's Profile page. Anyone can make one for their own account once they are approved; a token cannot make
other tokens, and it stops working when the account is deleted or no longer approved.

```bash
# sign in (the email is the login name), then make a token named after the program that will use it
JWT=$(curl -s -d "username=you@example.com" -d "password=YOUR_PASSWORD" https://vtt.example.com/auth/token | jq -r .access_token)
curl -s -X POST https://vtt.example.com/api/tokens -H "Authorization: Bearer $JWT" \
     -H "Content-Type: application/json" -d '{"name": "claude desktop", "expires_in_days": 365}'   # or null: never expires
# -> {"id": 1, "name": "claude desktop", "prefix": "vtt_pat_AbCd", "expires_at": "...", ..., "token": "vtt_pat_..."}   copy the token now

curl -s https://vtt.example.com/api/tokens -H "Authorization: Bearer $JWT"           # list (never shows the token)
curl -s -X DELETE https://vtt.example.com/api/tokens/1 -H "Authorization: Bearer $JWT"   # revoke
```

## 2. Configure the client (stdio, the usual way)

The client starts `vtt-mcp` itself. Install the package (`pip install vtt-transcribe-server`) and add this to the Claude
Desktop config (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "vtt": {
      "command": "vtt-mcp",
      "env": {
        "VTT_API_URL": "https://vtt.example.com",
        "VTT_API_TOKEN": "vtt_pat_REPLACE_WITH_YOUR_TOKEN"
      }
    }
  }
}
```

`VTT_API_URL` defaults to `http://127.0.0.1:8000` (a server on the same machine).

## 3. Optional: serve it over HTTP

`vtt-mcp --transport http [--host 127.0.0.1] [--port 8765]` serves streamable HTTP at `/mcp`. Here the server holds no
token: each caller sends their own `Authorization: Bearer vtt_pat_...` header, and a request without one is refused (the
server's `VTT_API_TOKEN` is never used for HTTP callers). It listens on loopback by default; put TLS in front before
exposing it. Behind the existing Caddy, add to the site block, before the catch-all `reverse_proxy`:

```
handle /mcp* {
	reverse_proxy mcp:8765
}
```

(and run a `vtt-mcp --transport http --host 0.0.0.0` service named `mcp` on the same network, with `VTT_API_URL` pointing
at the server). This is not wired into the shipped Caddyfile or compose files. The server's per-address submission
limit (`VTT_JOB_ADDRESS_RATE_LIMIT`) sees the MCP server as one address, so the per-account limit is the one that matters.

## Tools

| Tool | What it does |
|---|---|
| `submit_recording` | Queue a recording: a `url`, or `content_base64` plus `filename`. Options: `diarize`, `num_speakers`, `translate_to`, `engine` (`openai` or `local`). |
| `list_jobs` | Your jobs, newest first, with status, progress and queue position. |
| `job_status` | One job's status, step and progress. |
| `get_transcript` | A finished job as `txt`, `vtt`, `srt` or `json`; choose `language`, `diarization`, `bilingual`. |
| `list_versions` | The original, each translation and each diarization of a job. |
| `translate_job` | Add a translation (the original is kept). |
| `diarize_job` | Run diarization again; the result is a new version. |

Fetching a `url` happens on the machine running `vtt-mcp`: only `http` and `https`, no credentials in the URL, and every
address the name resolves to must be public (loopback, private, link-local and cloud-metadata addresses are refused, also
after each redirect). The download stops at the server's upload limit. Uploading large files as `content_base64` is
possible but wasteful: prefer a URL.
