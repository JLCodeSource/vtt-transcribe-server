"""MCP server for the vtt API (stub: tools are added test by test)."""

from typing import Any

import httpx
from fastmcp import FastMCP

mcp = FastMCP("vtt")


def api_client(token: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url="http://127.0.0.1:8000", headers={"Authorization": f"Bearer {token}"})


@mcp.tool
async def list_jobs() -> dict[str, Any]:
    return {"jobs": []}


@mcp.tool
async def job_status(job_id: str) -> dict[str, Any]:
    return {"job_id": job_id}
