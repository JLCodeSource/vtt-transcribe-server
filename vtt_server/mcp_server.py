"""MCP server for the vtt API: lets an MCP client (for example Claude Desktop) use a user's vtt account.

It holds no accounts or data of its own. Every tool calls the vtt HTTP API with the user's personal API token
(``VTT_API_TOKEN``, made under /api/tokens), so authentication, the approval gate, ownership, quotas and rate limits
are the API's own: a refused request comes back to the client as the API's refusal. No tool takes a token, password
or OpenAI key as an argument.
"""

import os
from typing import Any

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


@mcp.tool
async def list_jobs() -> dict[str, Any]:
    """List your transcription jobs, newest first, with status, progress and queue position."""
    return dict((await _api("GET", "/api/jobs")).json())


@mcp.tool
async def job_status(job_id: str) -> dict[str, Any]:
    """Status of one job: queued, processing, completed, failed or cancelled, with its step and progress."""
    return dict((await _api("GET", f"/api/jobs/{job_id}")).json())


# Stubs for the next tests (replaced in the feat commit).
@mcp.tool
async def get_transcript(job_id: str, format: str = "txt", language: str | None = None) -> dict[str, Any]:  # noqa: A002, ARG001
    return {}


@mcp.tool
async def list_versions(job_id: str) -> dict[str, Any]:  # noqa: ARG001
    return {}


@mcp.tool
async def translate_job(job_id: str, target_language: str) -> dict[str, Any]:  # noqa: ARG001
    return {}


@mcp.tool
async def diarize_job(job_id: str, num_speakers: int | None = None) -> dict[str, Any]:  # noqa: ARG001
    return {}
