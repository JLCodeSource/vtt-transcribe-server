"""The MCP server: every tool goes through the real HTTP API (in-process) as the user whose personal token it holds."""

import asyncio
import base64
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.exceptions import ToolError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from vtt_transcribe import speakers

from tests.test_api.conftest import PASSWORD
from vtt_server import jobqueue, mcp_server, versions
from vtt_server.app import app
from vtt_server.models import User
from vtt_server.routes.transcription import jobs

ALICE, BOB = 2, 3


def make_token(email: str) -> str:
    client = TestClient(app)
    r = client.post("/auth/token", data={"username": email, "password": PASSWORD})
    made = client.post("/api/tokens", json={"name": "mcp"}, headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    assert made.status_code == 201, made.text
    return str(made.json()["token"])


@pytest.fixture
def api(three_users: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch) -> async_sessionmaker[AsyncSession]:
    """The MCP server's HTTP client is pointed at the app itself, so the app's own checks answer every tool call."""

    def in_process(token: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://vtt.test",
            headers={"Authorization": f"Bearer {token}"},
        )

    monkeypatch.setattr(mcp_server, "api_client", in_process)
    monkeypatch.delenv("VTT_API_TOKEN", raising=False)
    return three_users


@pytest.fixture
def alice(api: Any, monkeypatch: pytest.MonkeyPatch) -> str:  # noqa: ARG001
    token = make_token("alice@example.com")
    monkeypatch.setenv("VTT_API_TOKEN", token)
    return token


async def make_pending(maker: async_sessionmaker[AsyncSession], email: str) -> None:
    """Put the account back to waiting for an administrator's approval."""
    async with maker() as db:
        (await db.execute(select(User).where(User.email == email))).scalar_one().approval = "pending"
        await db.commit()


def add_job(job_id: str, user_id: int, **fields: Any) -> None:
    jobs[job_id] = {"job_id": job_id, "user_id": user_id, "status": "completed", "filename": f"{job_id}.mp3", **fields}


async def call(tool: str, **arguments: Any) -> Any:
    async with Client(mcp_server.mcp) as client:
        return (await client.call_tool(tool, arguments)).data


async def test_list_jobs_shows_only_the_token_owners_jobs(alice: str) -> None:  # noqa: ARG001
    add_job("mine", ALICE)
    add_job("bobs", BOB)
    listed = await call("list_jobs")
    assert [j["job_id"] for j in listed["jobs"]] == ["mine"]


async def test_job_status_of_someone_elses_job_is_not_found(alice: str) -> None:  # noqa: ARG001
    add_job("mine", ALICE, step="done", progress=1.0)
    add_job("bobs", BOB)
    status = await call("job_status", job_id="mine")
    assert (status["status"], status["step"]) == ("completed", "done")
    with pytest.raises(ToolError, match="404"):
        await call("job_status", job_id="bobs")


async def test_without_a_token_every_tool_is_refused(api: Any) -> None:  # noqa: ARG001
    with pytest.raises(ToolError, match="VTT_API_TOKEN"):
        await call("list_jobs")


async def test_a_bad_token_is_refused_by_the_api(api: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ARG001
    monkeypatch.setenv("VTT_API_TOKEN", "vtt_pat_" + "x" * 43)
    with pytest.raises(ToolError, match="401"):
        await call("list_jobs")


async def test_a_pending_users_token_is_refused_by_the_approval_gate(
    api: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VTT_API_TOKEN", make_token("alice@example.com"))
    await make_pending(api, "alice@example.com")
    with pytest.raises(ToolError, match="waiting for an administrator's approval"):
        await call("list_jobs")
    with pytest.raises(ToolError, match="waiting for an administrator's approval"):
        await call("job_status", job_id="anything")


async def test_no_tool_takes_a_token_or_password_argument() -> None:
    async with Client(mcp_server.mcp) as client:
        tools = await client.list_tools()
    assert {t.name for t in tools} >= {"list_jobs", "job_status"}
    for tool in tools:
        assert not {"token", "api_token", "password", "api_key"} & set(tool.input_schema.get("properties", {})), tool.name


TRANSCRIPT = "[00:00:00 - 00:00:05] SPEAKER_00: Hello there\n[00:00:05 - 00:00:12] SPEAKER_01: Hi, how are you"
SPANISH = "[00:00:00 - 00:00:05] Hola\n[00:00:05 - 00:00:12] Hola, como estas"
TWO = [(0, 5, "SPEAKER_00"), (5, 12, "SPEAKER_01")]


def add_transcribed_job(job_id: str, user_id: int) -> None:
    add_job(job_id, user_id, diarize=True, engine="openai")
    versions.set_original(jobs[job_id], speakers.parse_transcript(TRANSCRIPT))
    versions.add_diarization(jobs[job_id], [], None, labels=["SPEAKER_00", "SPEAKER_01"])


async def test_get_transcript_in_a_chosen_format(alice: str) -> None:  # noqa: ARG001
    add_transcribed_job("mine", ALICE)
    assert "Hello there" in (await call("get_transcript", job_id="mine"))["content"]
    srt = await call("get_transcript", job_id="mine", format="srt")
    assert srt["format"] == "srt"
    assert "-->" in srt["content"]


async def test_get_transcript_refuses_other_users_unfinished_and_unknown_formats(alice: str) -> None:  # noqa: ARG001
    add_transcribed_job("bobs", BOB)
    add_job("running", ALICE, status="processing")
    add_transcribed_job("mine", ALICE)
    with pytest.raises(ToolError, match="404"):
        await call("get_transcript", job_id="bobs")
    with pytest.raises(ToolError, match="Job not completed"):
        await call("get_transcript", job_id="running")
    with pytest.raises(ToolError):
        await call("get_transcript", job_id="mine", format="docx")


async def test_list_versions_shows_the_original_and_diarizations(alice: str) -> None:  # noqa: ARG001
    add_transcribed_job("mine", ALICE)
    listed = await call("list_versions", job_id="mine")
    assert listed["original"]["segments"] == 2
    assert len(listed["diarizations"]) == 1
    add_transcribed_job("bobs", BOB)
    with pytest.raises(ToolError, match="404"):
        await call("list_versions", job_id="bobs")


async def test_translate_job_adds_a_language_version(alice: str) -> None:  # noqa: ARG001
    add_transcribed_job("mine", ALICE)
    with (
        patch("vtt_server.routes.transcription.resolve_openai_key", AsyncMock(return_value="k")),
        patch("vtt_server.routes.transcription.AudioTranslator") as translator,
    ):
        translator.return_value.translate_transcript.return_value = SPANISH
        result = await call("translate_job", job_id="mine", target_language="Spanish")
    assert result["existing"] is False
    assert [t["language"] for t in (await call("list_versions", job_id="mine"))["translations"]] == ["Spanish"]
    assert "Hola" in (await call("get_transcript", job_id="mine", language="Spanish"))["content"]


async def test_diarize_job_adds_a_diarization(alice: str, tmp_path: Path) -> None:  # noqa: ARG001
    add_transcribed_job("mine", ALICE)
    (tmp_path / "in.mp3").write_bytes(b"x")
    jobs["mine"]["audio_path"] = str(tmp_path / "in.mp3")
    with patch("vtt_server.routes.transcription.run_diarizer", return_value=TWO):
        result = await call("diarize_job", job_id="mine", num_speakers=2)
    assert result["new_diarization"]
    assert len((await call("list_versions", job_id="mine"))["diarizations"]) == 2


async def test_translating_and_diarizing_someone_elses_job_is_refused(alice: str) -> None:  # noqa: ARG001
    add_transcribed_job("bobs", BOB)
    with pytest.raises(ToolError, match="404"):
        await call("translate_job", job_id="bobs", target_language="Spanish")
    with pytest.raises(ToolError, match="404"):
        await call("diarize_job", job_id="bobs")


@pytest.mark.parametrize("job_id", ["../../auth/me", "mine/speakers", "mine?all=true", "a b"])
async def test_a_job_id_cannot_steer_the_request_to_another_route(alice: str, job_id: str) -> None:  # noqa: ARG001
    add_transcribed_job("mine", ALICE)
    with pytest.raises(ToolError, match="404"):
        await call("job_status", job_id=job_id)


@pytest.fixture
def submissions(alice: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ARG001
    """Submitted jobs are stored under tmp_path and stay queued (nothing transcribes), with a saved OpenAI key."""
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(jobqueue.queue, "ensure_running", lambda: None)
    monkeypatch.setattr("vtt_server.routes.transcription.resolve_openai_key", AsyncMock(return_value="k"))


def audio(data: bytes = b"RIFF-not-really-audio") -> str:
    return base64.b64encode(data).decode()


@pytest.mark.usefixtures("submissions")
async def test_submit_recording_by_upload_queues_a_job_for_the_token_owner() -> None:
    queued = await call("submit_recording", content_base64=audio(), filename="standup.mp3", diarize=True, num_speakers=2)
    assert queued["status"] == "pending"
    job = jobs[queued["job_id"]]
    assert (job["user_id"], job["filename"], job["diarize"], job["num_speakers"]) == (ALICE, "standup.mp3", True, 2)
    assert await asyncio.to_thread(Path(job["audio_path"]).read_bytes) == b"RIFF-not-really-audio"
    assert [j["job_id"] for j in (await call("list_jobs"))["jobs"]] == [queued["job_id"]]


@pytest.mark.usefixtures("submissions")
@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({}, "Give either url or content_base64"),
        (
            {"url": "https://example.com/a.mp3", "content_base64": "AAAA", "filename": "a.mp3"},
            "Give either url or content_base64",
        ),
        ({"content_base64": "AAAA"}, "filename"),
        ({"content_base64": "not base64!!", "filename": "a.mp3"}, "base64"),
        ({"content_base64": "AAAA", "filename": "notes.txt"}, "Unsupported file type"),
        ({"content_base64": "", "filename": "a.mp3"}, "empty"),
    ],
)
async def test_submit_recording_rejects_bad_input(arguments: dict[str, Any], message: str) -> None:
    with pytest.raises(ToolError, match=message):
        await call("submit_recording", **arguments)
    assert not jobs


@pytest.mark.usefixtures("submissions")
async def test_submit_recording_is_held_to_the_storage_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_USER_STORAGE_QUOTA_BYTES", "10")
    with pytest.raises(ToolError, match="Storage limit reached"):
        await call("submit_recording", content_base64=audio(b"x" * 50), filename="a.mp3")
    assert not jobs


@pytest.mark.usefixtures("submissions")
async def test_submit_recording_is_held_to_the_job_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from vtt_server.access import job_user_limiter

    monkeypatch.setenv("VTT_JOB_RATE_LIMIT", "1")
    job_user_limiter.hits.clear()
    await call("submit_recording", content_base64=audio(), filename="a.mp3")
    with pytest.raises(ToolError, match="429"):
        await call("submit_recording", content_base64=audio(), filename="b.mp3")
    job_user_limiter.hits.clear()


@pytest.mark.usefixtures("submissions")
async def test_a_pending_user_cannot_submit(
    api: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VTT_API_TOKEN", make_token("bob@example.com"))
    await make_pending(api, "bob@example.com")
    with pytest.raises(ToolError, match="waiting for an administrator's approval"):
        await call("submit_recording", content_base64=audio(), filename="a.mp3")
    assert not jobs


PUBLIC_IP = "93.184.216.34"
HOSTS = {"localhost": ["127.0.0.1", "::1"], "internal.example": ["10.1.2.3"], "mixed.example": [PUBLIC_IP, "192.168.0.9"]}
MP3 = b"ID3-not-really-audio"


@pytest.fixture
def remote(submissions: None, monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:  # noqa: ARG001
    """A fake internet: names resolve through HOSTS (default: a public address), and every request is recorded."""
    seen: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == "/to-private":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/a.mp3"})
        if path == "/to-public":
            return httpx.Response(302, headers={"Location": "https://cdn.example/final.mp3"})
        if path == "/missing.mp3":
            return httpx.Response(404)
        return httpx.Response(200, content=MP3)

    monkeypatch.setattr(mcp_server, "resolve_host", lambda host: HOSTS.get(host, [PUBLIC_IP]))
    monkeypatch.setattr(mcp_server, "fetch_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    return seen


async def test_submit_recording_by_url_fetches_and_queues_it(remote: list[httpx.Request]) -> None:
    queued = await call("submit_recording", url="https://media.example/talks/standup.mp3")
    job = jobs[queued["job_id"]]
    assert (job["user_id"], job["filename"]) == (ALICE, "standup.mp3")
    assert await asyncio.to_thread(Path(job["audio_path"]).read_bytes) == MP3
    (request,) = remote
    assert request.url.host == PUBLIC_IP  # connected to the address that was checked, not looked up again
    assert request.headers["host"] == "media.example"
    assert request.extensions["sni_hostname"] == "media.example"


async def test_a_url_without_a_file_name_needs_one(remote: list[httpx.Request]) -> None:  # noqa: ARG001
    with pytest.raises(ToolError, match="Unsupported file type"):
        await call("submit_recording", url="https://media.example/download?id=7")
    queued = await call("submit_recording", url="https://media.example/download?id=7", filename="memo.m4a")
    assert jobs[queued["job_id"]]["filename"] == "memo.m4a"


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://media.example/a.mp3",
        "http://127.0.0.1/a.mp3",
        "http://localhost/a.mp3",
        "http://[::1]/a.mp3",
        "http://169.254.169.254/latest/a.mp3",
        "http://10.0.0.5/a.mp3",
        "http://internal.example/a.mp3",
        "http://mixed.example/a.mp3",
        "http://user:secret@media.example/a.mp3",
        "https:///a.mp3",
    ],
)
async def test_a_url_to_a_private_or_odd_place_is_never_fetched(remote: list[httpx.Request], url: str) -> None:
    with pytest.raises(ToolError, match="Refusing to fetch"):
        await call("submit_recording", url=url)
    assert remote == []
    assert not jobs


async def test_a_redirect_to_a_private_address_is_refused(remote: list[httpx.Request]) -> None:
    with pytest.raises(ToolError, match="Refusing to fetch"):
        await call("submit_recording", url="https://media.example/to-private")
    assert [r.url.path for r in remote] == ["/to-private"]
    assert not jobs


async def test_a_redirect_to_a_public_address_is_followed(remote: list[httpx.Request]) -> None:  # noqa: ARG001
    queued = await call("submit_recording", url="https://media.example/to-public")
    assert jobs[queued["job_id"]]["filename"] == "final.mp3"


@pytest.mark.usefixtures("remote")
async def test_a_download_over_the_upload_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("vtt_server.routes.transcription.MAX_FILE_SIZE", 5)
    with pytest.raises(ToolError, match="larger than the 5 byte"):
        await call("submit_recording", url="https://media.example/a.mp3")
    assert not jobs


async def test_a_failed_download_is_reported(remote: list[httpx.Request]) -> None:  # noqa: ARG001
    with pytest.raises(ToolError, match="404"):
        await call("submit_recording", url="https://media.example/missing.mp3")


# ---- how the token arrives, and how the server is started ----


def test_over_stdio_the_token_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_server, "_http_authorization", lambda: None)
    monkeypatch.setenv("VTT_API_TOKEN", "vtt_pat_from_env")
    assert mcp_server._token() == "vtt_pat_from_env"


def test_over_http_the_token_is_the_callers_own_bearer_header(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_server, "_http_authorization", lambda: "Bearer vtt_pat_from_header")
    monkeypatch.setenv("VTT_API_TOKEN", "vtt_pat_from_env")
    assert mcp_server._token() == "vtt_pat_from_header"


@pytest.mark.parametrize("header", ["", "Basic abc", "Bearer ", "vtt_pat_no_scheme"])
def test_over_http_a_missing_header_never_falls_back_to_the_servers_own_token(
    monkeypatch: pytest.MonkeyPatch, header: str
) -> None:
    monkeypatch.setattr(mcp_server, "_http_authorization", lambda: header)
    monkeypatch.setenv("VTT_API_TOKEN", "vtt_pat_servers_own")
    with pytest.raises(ToolError, match="Authorization: Bearer"):
        mcp_server._token()


def test_main_runs_over_stdio_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    monkeypatch.setattr(mcp_server.mcp, "run", lambda *a, **k: calls.append((a, k)))
    mcp_server.main([])
    assert calls == [((), {"transport": "stdio"})]


def test_main_serves_http_on_loopback_at_mcp_unless_told_otherwise(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    monkeypatch.setattr(mcp_server.mcp, "run", lambda *a, **k: calls.append((a, k)))
    mcp_server.main(["--transport", "http"])
    mcp_server.main(["--transport", "http", "--host", "0.0.0.0", "--port", "9000"])  # noqa: S104
    assert calls == [
        ((), {"transport": "http", "host": "127.0.0.1", "port": 8765, "path": "/mcp"}),
        ((), {"transport": "http", "host": "0.0.0.0", "port": 9000, "path": "/mcp"}),  # noqa: S104
    ]


def test_the_package_installs_a_vtt_mcp_command() -> None:
    import tomllib

    pyproject = Path(__file__).parents[2] / "pyproject.toml"
    scripts = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["scripts"]
    assert scripts["vtt-mcp"] == "vtt_server.mcp_server:main"
