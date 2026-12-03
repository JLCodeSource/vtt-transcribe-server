"""MCP server for the vtt API: lets an MCP client (for example Claude Desktop) use a user's vtt account.

It holds no accounts or data of its own. Every tool calls the vtt HTTP API with the user's personal API token
(``VTT_API_TOKEN``, made under /api/tokens), so authentication, the approval gate, ownership, quotas and rate limits
are the API's own: a refused request comes back to the client as the API's refusal. No tool takes a token, password
or OpenAI key as an argument.
"""

import argparse
import asyncio
import base64
import ipaddress
import os
import re
import socket
import tempfile
from pathlib import PurePosixPath
from typing import Any, BinaryIO, Literal, NoReturn
from urllib.parse import unquote, urljoin

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_request

DEFAULT_API_URL = "http://127.0.0.1:8000"
DEFAULT_HTTP_PORT = 8765
HTTP_PATH = "/mcp"
REQUEST_TIMEOUT_SECONDS = 600.0  # translation and re-diarization run inside the request

mcp = FastMCP("vtt", instructions="Transcribe recordings and read the results on a vtt server, as the signed-in user.")


def api_client(token: str) -> httpx.AsyncClient:
    """The HTTP client for the vtt API, signed in with ``token``."""
    return httpx.AsyncClient(
        base_url=os.getenv("VTT_API_URL", DEFAULT_API_URL),
        headers={"Authorization": f"Bearer {token}"},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )


def resolve_host(host: str) -> list[str]:
    """Every address ``host`` resolves to."""
    return sorted({str(info[4][0]) for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)})


def fetch_client() -> httpx.AsyncClient:
    """The client that downloads recordings from urls. It never follows redirects by itself: each hop is checked first."""
    return httpx.AsyncClient(timeout=60.0, follow_redirects=False)


def _http_authorization() -> str | None:
    """The Authorization header of the HTTP request being served, or None when not serving over HTTP (stdio)."""
    try:
        return get_http_request().headers.get("authorization", "")
    except RuntimeError:
        return None


def _token() -> str:
    """The token to act with. Over HTTP, the caller's own bearer token and nothing else: the server's environment token
    must never sign in a caller who sent none. Over stdio, the user's own ``VTT_API_TOKEN``."""
    if (authorization := _http_authorization()) is not None:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() != "bearer" or not value.strip():
            msg = "Send your vtt personal API token as 'Authorization: Bearer <token>'."
            raise ToolError(msg)
        return value.strip()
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


MAX_REDIRECTS = 3
SPOOL_IN_MEMORY_BYTES = 16 * 1024 * 1024


def _refuse(why: str, cause: Exception | None = None) -> NoReturn:
    msg = f"Refusing to fetch that url: {why}."
    raise ToolError(msg) from cause


async def _checked_target(url: str) -> tuple[httpx.URL, str]:
    """The parsed url and one address to connect to, or a refusal: only http(s) to public addresses, no credentials."""
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL as exc:
        _refuse("it is not a valid url", exc)
    if parsed.scheme not in {"http", "https"} or not parsed.host:
        _refuse("only http and https urls with a host are allowed")
    if parsed.userinfo:
        _refuse("it carries a user name or password")
    try:
        ipaddress.ip_address(parsed.host)
        addresses = [parsed.host]
    except ValueError:
        try:
            addresses = await asyncio.to_thread(resolve_host, parsed.host)
        except OSError as exc:
            _refuse("the host name does not resolve", exc)
    if not addresses:
        _refuse("the host name does not resolve")
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global:
            _refuse("it points to a private, loopback or otherwise non-public address")
    return parsed, addresses[0]


def _pinned_request(client: httpx.AsyncClient, target: httpx.URL, address: str) -> httpx.Request:
    """A GET for ``target`` that connects to ``address`` (the one that was checked) but still says who it is asking for."""
    is_name = target.host != address
    return client.build_request(
        "GET",
        target.copy_with(host=address),
        headers={"Host": target.netloc.decode()},
        extensions={"sni_hostname": target.host} if is_name else {},
    )


async def _download(url: str, limit: int) -> tuple[str, BinaryIO]:
    """Fetch ``url`` into a temporary file (at most ``limit`` bytes); returns the name its path ends in and the file."""
    spool = tempfile.SpooledTemporaryFile(max_size=SPOOL_IN_MEMORY_BYTES)  # noqa: SIM115 (closed by the caller)
    try:
        async with fetch_client() as client:
            for _ in range(MAX_REDIRECTS + 1):
                target, address = await _checked_target(url)
                request = _pinned_request(client, target, address)
                response = await client.send(request, stream=True)
                try:
                    if response.is_redirect and (location := response.headers.get("location")):
                        url = urljoin(url, location)
                        continue
                    if response.is_error:
                        msg = f"Fetching the url failed ({response.status_code})."
                        raise ToolError(msg)
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > limit:
                            msg = f"The file at the url is larger than the {limit} byte upload limit."
                            raise ToolError(msg)
                        spool.write(chunk)
                finally:
                    await response.aclose()
                spool.seek(0)
                return PurePosixPath(unquote(target.path)).name or "download", spool
        msg = "Fetching the url failed: too many redirects."
        raise ToolError(msg)
    except BaseException:
        spool.close()
        raise


async def _recording(url: str | None, content_base64: str | None, filename: str | None) -> tuple[str, bytes | BinaryIO]:
    """The (filename, content) to upload, from exactly one of ``url`` or ``content_base64``."""
    if bool(url) == (content_base64 is not None):
        msg = "Give either url or content_base64 (with filename), not both and not neither."
        raise ToolError(msg)
    if url:
        limit = int((await _json("GET", "/api/engines"))["max_upload_bytes"])
        name, spool = await _download(url, limit)
        return filename or name, spool
    if not filename:
        msg = "Give a filename (with its extension, for example talk.mp3) along with content_base64."
        raise ToolError(msg)
    try:
        return filename, base64.b64decode(content_base64 or "", validate=True)
    except ValueError as exc:
        msg = "content_base64 is not valid base64."
        raise ToolError(msg) from exc


@mcp.tool
async def submit_recording(
    url: str | None = None,
    content_base64: str | None = None,
    filename: str | None = None,
    diarize: bool = False,  # noqa: FBT001, FBT002
    num_speakers: int | None = None,
    translate_to: str | None = None,
    engine: Literal["openai", "local"] = "openai",
) -> dict[str, Any]:
    """Queue a recording for transcription: give a ``url`` or the file itself as ``content_base64`` plus ``filename``.

    Jobs run one at a time; follow one with job_status. Uses the OpenAI key saved in the user's vtt profile (or the
    server's local engine). ``diarize`` labels speakers, ``translate_to`` names a language to translate into.
    """
    name, content = await _recording(url, content_base64, filename)
    form = {"diarize": str(diarize).lower(), "engine": engine}
    if num_speakers is not None:
        form["num_speakers"] = str(num_speakers)
    if translate_to:
        form["translate_to"] = translate_to
    try:
        return await _json("POST", "/api/transcribe", data=form, files={"file": (name, content)})
    finally:
        if not isinstance(content, bytes):
            content.close()


def main(argv: list[str] | None = None) -> None:
    """``vtt-mcp``: serve over stdio (an MCP client starts it) or, with ``--transport http``, over streamable HTTP."""
    parser = argparse.ArgumentParser(prog="vtt-mcp", description="MCP server for a vtt-transcribe server.")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument(
        "--host", default="127.0.0.1", help="http only (default: loopback; put TLS in front before exposing it)"
    )
    parser.add_argument("--port", type=int, default=DEFAULT_HTTP_PORT, help="http only")
    args = parser.parse_args(argv)
    if args.transport == "http":
        mcp.run(transport="http", host=args.host, port=args.port, path=HTTP_PATH)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
