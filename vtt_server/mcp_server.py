"""MCP server for the vtt API: lets an MCP client (for example Claude Desktop) use a user's vtt account.

It holds no accounts or data of its own. Every tool calls the vtt HTTP API with the user's personal API token
(``VTT_API_TOKEN``, made under /api/tokens), so authentication, the approval gate, ownership, quotas and rate limits
are the API's own: a refused request comes back to the client as the API's refusal. No tool takes a token, password
or OpenAI key as an argument.
"""

import os
import re
from typing import Any, Literal

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

DEFAULT_API_URL = "http://127.0.0.1:8000"
REQUEST_TIMEOUT_SECONDS = 600.0  # translation and re-diarization run inside the request

mcp = FastMCP("vtt", instructions="Transcribe recordings and read the results on a vtt server, as the signed-in user.")


def api_client(token: str) -> httpx.AsyncClient:
    """The HTTP client for the vtt API, signed in with ``token``."""
    return httpx.AsyncClient(
        base_url=os.getenv("VTT_API_URL", DEFAULT_API_URL),
        headers={"Authorization": f"Bearer {token}"},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )


def _token() -> str:
    token = os.getenv("VTT_API_TOKEN", "").strip()
    if not token:
        msg = "No API token: set VTT_API_TOKEN to a personal token made in the vtt web app (Profile) or with POST /api/tokens."
        raise ToolError(msg)
    return token


_JOB_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")


def _job_path(job_id: str, suffix: str = "") -> str:
    """The API path for one job. Job ids are UUIDs: anything with a slash, dot, query or space is not one, and must not
    be able to steer the request to a different route (an encoded slash is decoded again before routing)."""
    if not _JOB_ID.fullmatch(job_id):
        msg = "Job not found (404): job ids contain only letters, digits, - and _."
        raise ToolError(msg)
    return f"/api/jobs/{job_id}{suffix}"


def _refusal(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail")
    except ValueError:
        detail = None
    return f"The vtt API refused the request ({response.status_code}): {detail or response.text[:200]}"


async def _api(method: str, path: str, **kwargs: Any) -> httpx.Response:
    """One call to the vtt API as the token's owner; any non-2xx answer becomes a tool error carrying the API's reason."""
    async with api_client(_token()) as client:
        response = await client.request(method, path, **kwargs)
    if response.is_error:
        raise ToolError(_refusal(response))
    return response


async def _json(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    """Like ``_api``, for the many calls whose answer is a JSON object."""
    return dict((await _api(method, path, **kwargs)).json())


@mcp.tool
async def list_jobs() -> dict[str, Any]:
    """List your transcription jobs, newest first, with status, progress and queue position."""
    return await _json("GET", "/api/jobs")


@mcp.tool
async def job_status(job_id: str) -> dict[str, Any]:
    """Status of one job: queued, processing, completed, failed or cancelled, with its step and progress."""
    return await _json("GET", _job_path(job_id))


@mcp.tool
async def get_transcript(
    job_id: str,
    format: Literal["txt", "vtt", "srt", "json"] = "txt",  # noqa: A002
    language: str | None = None,
    diarization: str | None = None,
    bilingual: bool = False,  # noqa: FBT001, FBT002
) -> dict[str, Any]:
    """Get a finished job's transcript as txt, vtt, srt or json, with speaker names applied.

    ``language`` is "original" (default) or the language of a translation (see list_versions); ``diarization`` is a
    diarization version id (default: the active one); ``bilingual`` puts the original and the translation together.
    """
    params = {"format": format, "bilingual": bilingual, "language": language, "diarization": diarization}
    response = await _api("GET", _job_path(job_id, "/download"), params={k: v for k, v in params.items() if v is not None})
    return {"job_id": job_id, "format": format, "content": response.text}


@mcp.tool
async def list_versions(job_id: str) -> dict[str, Any]:
    """List what a job holds: the original transcript, each translation, and each diarization (and which is active)."""
    return await _json("GET", _job_path(job_id, "/versions"))


@mcp.tool
async def translate_job(job_id: str, target_language: str, replace: bool = False) -> dict[str, Any]:  # noqa: FBT001, FBT002
    """Translate a finished job into another language, as a new version (the original is kept).

    A language that already exists is returned as it is unless ``replace`` is true. Uses the OpenAI key saved in the
    user's vtt profile.
    """
    body = {"target_language": target_language, "replace": replace}
    return await _json("POST", _job_path(job_id, "/translate"), json=body)


@mcp.tool
async def diarize_job(job_id: str, num_speakers: int | None = None) -> dict[str, Any]:
    """Run speaker diarization again on a finished job, as a new version that becomes the active one.

    Give ``num_speakers`` when the number of speakers is known (1 to 8); otherwise it is detected.
    """
    return await _json("POST", _job_path(job_id, "/rediarize"), json={"num_speakers": num_speakers})


# Stub for the next test (replaced in the feat commit).
@mcp.tool
async def submit_recording(
    url: str | None = None,  # noqa: ARG001
    content_base64: str | None = None,  # noqa: ARG001
    filename: str | None = None,  # noqa: ARG001
    diarize: bool = False,  # noqa: ARG001, FBT001, FBT002
    num_speakers: int | None = None,  # noqa: ARG001
) -> dict[str, Any]:
    return {}
