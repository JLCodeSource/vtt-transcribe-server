"""The MCP server: every tool goes through the real HTTP API (in-process) as the user whose personal token it holds."""

from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.exceptions import ToolError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD
from vtt_server import mcp_server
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
    async with api() as db:
        (await db.execute(select(User).where(User.email == "alice@example.com"))).scalar_one().approval = "pending"
        await db.commit()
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
