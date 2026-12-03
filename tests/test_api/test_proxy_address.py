"""Behind a reverse proxy each client gets its own rate-limit budget, and only the proxy may say who the client is.

The app is wrapped the way ``uvicorn --proxy-headers --forwarded-allow-ips=<proxy>`` wraps it.
"""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from vtt_server.app import app
from vtt_server.routes.auth import login_limiter

PROXY = "172.30.0.10"
OUTSIDER = "203.0.113.9"
BAD_LOGIN = {"username": "nobody@example.com", "password": "wrong-password"}


@pytest.fixture(autouse=True)
def two_attempts(monkeypatch: pytest.MonkeyPatch, three_users: async_sessionmaker[AsyncSession]) -> Iterator[None]:
    del three_users
    monkeypatch.setenv("VTT_LOGIN_RATE_LIMIT", "2")
    login_limiter.hits.clear()
    yield
    login_limiter.hits.clear()


def seen_by_server(peer: str) -> TestClient:
    """A client whose TCP peer is ``peer``, talking to the app through uvicorn's proxy-header handling."""
    return TestClient(ProxyHeadersMiddleware(app, trusted_hosts=PROXY), client=(peer, 50000))  # type: ignore[arg-type]


def attempt(client: TestClient, forwarded_for: str) -> int:
    return client.post("/auth/token", data=BAD_LOGIN, headers={"X-Forwarded-For": forwarded_for}).status_code


def test_two_clients_behind_the_proxy_get_separate_budgets() -> None:
    """Characterisation of uvicorn's proxy-header handling together with the per-address limiter."""
    proxy = seen_by_server(PROXY)
    assert [attempt(proxy, "198.51.100.1") for _ in range(3)] == [401, 401, 429]
    assert attempt(proxy, "198.51.100.2") == 401


def test_a_spoofed_forwarded_for_from_outside_the_proxy_is_ignored() -> None:
    """Characterisation: an outsider rotating X-Forwarded-For keeps one budget, its own address."""
    outsider = seen_by_server(OUTSIDER)
    assert [attempt(outsider, f"198.51.100.{n}") for n in range(1, 4)] == [401, 401, 429]
