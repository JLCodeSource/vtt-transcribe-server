"""Accounts and authentication audit: pins what already holds (admin gating, token checks, OAuth state, login errors).

Gaps the audit found have their own test modules next to this one.
"""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from fastapi.routing import APIRoute, APIWebSocketRoute
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.routing import BaseRoute, Mount, Route

from tests import TEST_SECRET_KEY
from tests.test_api.conftest import PASSWORD
from tests.test_api.test_access_control import JOB_ROUTES
from vtt_server import auth
from vtt_server.app import app
from vtt_server.models import User

ADMIN, ALICE = 1, 2
OTHER = 3  # bob: the user the requests act on

# Every route under /admin: (method, path, json body). The test below fails when a new one is added without a row here.
ADMIN_ROUTES: list[tuple[str, str, dict[str, Any] | None]] = [
    ("GET", "/admin/users", None),
    ("GET", f"/admin/users/{OTHER}", None),
    ("POST", f"/admin/users/{OTHER}/deactivate", None),
    ("POST", f"/admin/users/{OTHER}/activate", None),
    ("POST", f"/admin/users/{OTHER}/reset-password", {"temporary_password": "temporary-password"}),
    ("POST", f"/admin/users/{OTHER}/make-admin", None),
    ("POST", f"/admin/users/{OTHER}/remove-admin", None),
    ("DELETE", f"/admin/users/{OTHER}", None),
    ("GET", "/admin/requests", None),
    ("POST", f"/admin/requests/{OTHER}/approve", None),
    ("POST", f"/admin/requests/{OTHER}/reject", None),
    ("POST", f"/admin/requests/{OTHER}/block", None),
    ("PUT", f"/admin/users/{OTHER}/tier", {"tier": "basic"}),
    ("PUT", f"/admin/users/{OTHER}/retention", {"mode": "default"}),
    ("GET", "/admin/tiers", None),
    ("POST", "/admin/tiers", {"name": "extra"}),
    ("PATCH", "/admin/tiers/basic", {"storage_bytes": 1}),
    ("DELETE", "/admin/tiers/basic", None),
]


def _admin_pattern(path: str) -> str:
    """The route pattern an ADMIN_ROUTES path stands for (the concrete ids put back as path parameters)."""
    return path.replace(str(OTHER), "{user_id}").replace("/tiers/basic", "/tiers/{name}")


# The access-control audit table: every route in the app, what guards it, and where that guard is tested.
# Kinds: "public" (no sign-in needed, with the reason), "user" (any signed-in user, acting only as themselves),
# "admin" (administrators only), "owner" (takes an id of something a user owns: the caller gets 404 for anyone else's).
# Owner rows say where the cross-user test lives: "JOB_ROUTES" (tests/test_api/test_access_control.py) or "<module>::<test>".
# test_route_table_covers_every_route fails when a route is added or removed without a row here.
AUDIT: dict[tuple[str, str], tuple[str, str]] = {
    ("GET", "/api/jobs/{job_id}"): ("owner", "JOB_ROUTES"),
    ("DELETE", "/api/jobs/{job_id}"): ("owner", "JOB_ROUTES"),
    ("POST", "/api/jobs/{job_id}/cancel"): ("owner", "JOB_ROUTES"),
    ("PUT", "/api/jobs/{job_id}/retention"): ("owner", "JOB_ROUTES"),
    ("GET", "/api/jobs/{job_id}/download"): ("owner", "JOB_ROUTES"),
    ("GET", "/api/jobs/{job_id}/versions"): ("owner", "JOB_ROUTES"),
    ("GET", "/api/jobs/{job_id}/segments"): ("owner", "JOB_ROUTES"),
    ("GET", "/api/jobs/{job_id}/speakers"): ("owner", "JOB_ROUTES"),
    ("GET", "/api/jobs/{job_id}/speakers/{speaker_id}/clip"): ("owner", "JOB_ROUTES"),
    ("PUT", "/api/jobs/{job_id}/speakers/names"): ("owner", "JOB_ROUTES"),
    ("PUT", "/api/jobs/{job_id}/speakers/{speaker_id}"): ("owner", "JOB_ROUTES"),
    ("POST", "/api/jobs/{job_id}/speakers/merge"): ("owner", "JOB_ROUTES"),
    ("POST", "/api/jobs/{job_id}/speakers/{speaker_id}/split"): ("owner", "JOB_ROUTES"),
    ("POST", "/api/jobs/{job_id}/rediarize"): ("owner", "JOB_ROUTES"),
    ("PUT", "/api/jobs/{job_id}/diarizations/active"): ("owner", "JOB_ROUTES"),
    ("PUT", "/api/jobs/{job_id}/diarizations/{dia_id}"): ("owner", "JOB_ROUTES"),
    ("DELETE", "/api/jobs/{job_id}/diarizations/{dia_id}"): ("owner", "JOB_ROUTES"),
    ("DELETE", "/api/jobs/{job_id}/translations/{language}"): ("owner", "JOB_ROUTES"),
    ("POST", "/api/jobs/{job_id}/translate"): ("owner", "JOB_ROUTES"),
    ("GET", "/user/jobs/{job_id}"): ("owner", "test_access_control::test_history_routes_are_per_user"),
    ("DELETE", "/user/jobs/{job_id}"): ("owner", "test_access_control::test_history_routes_are_per_user"),
    ("GET", "/api-keys/{key_id}"): ("owner", "test_access_control::test_api_keys_are_per_user"),
    ("DELETE", "/api-keys/{key_id}"): ("owner", "test_access_control::test_api_keys_are_per_user"),
    ("DELETE", "/api/tokens/{token_id}"): ("owner", "test_personal_tokens::test_users_only_see_and_revoke_their_own_tokens"),
    ("WS", "/ws/jobs/{job_id}"): ("owner", "test_access_control::test_websocket_refuses_another_users_job"),
    # Administrators only: each has a row in ADMIN_ROUTES below, which is refused to anonymous and ordinary users.
    # Any signed-in user, acting only as themselves: the id comes from the token, so there is nothing to guess.
    ("GET", "/api/engines"): ("user", "test_access::test_api_requires_login"),
    ("POST", "/api/transcribe"): ("user", "test_access::test_api_requires_login"),
    ("POST", "/api/detect-language"): ("user", "test_access::test_api_requires_login"),
    ("POST", "/api/translate"): ("user", "test_access::test_api_requires_login"),
    ("POST", "/api/diarize"): ("user", "test_access::test_api_requires_login"),
    ("GET", "/api/jobs"): ("user", "test_access_control::test_job_list_shows_only_own_jobs"),
    ("GET", "/user/jobs/"): ("user", "test_access_control::test_history_routes_are_per_user"),
    ("GET", "/user/jobs/stats/summary"): ("user", "test_access_control::test_history_routes_are_per_user"),
    ("GET", "/api-keys/"): ("user", "test_access_control::test_api_keys_are_per_user"),
    ("POST", "/api-keys/"): ("user", "test_access_control::test_api_keys_are_per_user"),
    ("GET", "/api/tokens"): ("user", "test_personal_tokens::test_users_only_see_and_revoke_their_own_tokens"),
    ("POST", "/api/tokens"): ("user", "test_personal_tokens::test_users_only_see_and_revoke_their_own_tokens"),
    ("GET", "/api/profile"): ("user", "test_profile::test_profile_requires_login"),
    ("PATCH", "/api/profile"): ("user", "test_profile::test_retention_default_and_email_opt_out"),
    ("DELETE", "/api/profile"): ("user", "test_access_control::test_user_deleting_their_account_removes_their_data"),
    ("PUT", "/api/profile/openai-key"): ("user", "test_profile::test_openai_key_is_stored_encrypted_masked_and_replaceable"),
    ("DELETE", "/api/profile/openai-key"): (
        "user",
        "test_profile::test_openai_key_is_stored_encrypted_masked_and_replaceable",
    ),
    ("GET", "/auth/me"): ("user", "test_auth_audit::test_forged_and_malformed_tokens_are_refused"),
    ("POST", "/auth/change-password"): ("user", "test_auth_token_revocation::test_change_password_leaves_other_users_alone"),
    # Public on purpose: sign-up and sign-in cannot need a session, and each is rate limited or gives uniform errors.
    ("POST", "/auth/register"): ("public", "sign-up"),
    ("POST", "/auth/token"): ("public", "sign-in"),
    ("POST", "/auth/verify-email"): ("public", "the emailed link is the credential"),
    ("POST", "/auth/resend-verification"): ("public", "answers the same for every address"),
    ("GET", "/oauth/providers"): ("public", "lists which sign-in buttons to show"),
    ("GET", "/oauth/login/{provider}"): ("public", "starts the provider sign-in"),
    ("GET", "/oauth/callback/{provider}"): ("public", "the provider's redirect back; checks its signed state"),
    ("GET", "/health"): ("public", "liveness probe for the load balancer"),
    ("GET", "/"): ("public", "welcome message (moves to /api-info when the UI is served)"),
    ("GET", "/openapi.json"): ("public", "FastAPI's own API description"),
    ("GET", "/docs"): ("public", "FastAPI's own API docs"),
    ("GET", "/docs/oauth2-redirect"): ("public", "FastAPI's own API docs"),
    ("GET", "/redoc"): ("public", "FastAPI's own API docs"),
    ("MOUNT", "/"): ("public", "the built web UI: static files, sign-in happens in the page"),
}
# Every /admin route in ADMIN_ROUTES below is administrators only; the table lists them by pattern so none is forgotten.
AUDIT.update({(m, _admin_pattern(p)): ("admin", "ADMIN_ROUTES") for m, p, _ in ADMIN_ROUTES})


def _walk(routes: list[BaseRoute], prefix: str = "") -> set[tuple[str, str]]:
    """Every (method, path) the app serves, through nested routers: websockets as "WS", a mounted app as "MOUNT"."""
    found: set[tuple[str, str]] = set()
    for route in routes:
        nested = getattr(route, "original_router", None)  # FastAPI wraps an included router in one of these
        if nested is not None:
            found |= _walk(nested.routes, prefix + route.include_context.prefix)  # type: ignore[attr-defined]
        elif isinstance(route, APIWebSocketRoute):
            found.add(("WS", prefix + route.path))
        elif isinstance(route, (APIRoute, Route)):
            found |= {(m, prefix + route.path) for m in route.methods or () if m != "HEAD"}
        elif isinstance(route, Mount):
            found.add(("MOUNT", prefix + route.path))
    return found


def app_routes() -> set[tuple[str, str]]:
    # The welcome route moves to /api-info when the web UI is served from the same process (and the UI is mounted).
    return {(m, "/" if p == "/api-info" else p) for m, p in _walk(app.routes)}


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


def login(client: TestClient, name: str) -> dict[str, str]:
    r = client.post("/auth/token", data={"username": f"{name}@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def token_for(sub: str, key: str = TEST_SECRET_KEY, **claims: Any) -> dict[str, str]:
    payload = {"sub": sub, "exp": datetime.now(UTC) + timedelta(minutes=5), **claims}
    return {"Authorization": f"Bearer {jwt.encode(payload, key, algorithm='HS512')}"}


def snapshot(maker: async_sessionmaker[AsyncSession]) -> list[tuple[Any, ...]]:
    import asyncio

    async def read() -> list[tuple[Any, ...]]:
        async with maker() as db:
            rows = (await db.execute(select(User).order_by(User.id))).scalars().all()
            return [(u.id, u.is_active, u.is_superuser, u.must_change_password, u.hashed_password) for u in rows]

    return asyncio.run(read())


def test_admin_route_table_covers_every_admin_route() -> None:
    declared = {(m, _admin_pattern(p)) for m, p, _ in ADMIN_ROUTES}
    actual = {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        if path.startswith("/admin")
        for method in operations
    }
    assert declared == actual


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ROUTES)
def test_admin_route_refuses_anonymous_and_ordinary_users(
    client: TestClient, three_users: async_sessionmaker[AsyncSession], method: str, path: str, body: dict[str, Any] | None
) -> None:
    before = snapshot(three_users)
    anonymous = client.request(method, path, json=body)
    assert anonymous.status_code == 401
    ordinary = client.request(method, path, json=body, headers=login(client, "alice"))
    assert ordinary.status_code == 403
    assert snapshot(three_users) == before  # neither attempt changed anything


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ROUTES)
def test_admin_route_refuses_deactivated_administrator(
    client: TestClient, method: str, path: str, body: dict[str, Any] | None
) -> None:
    headers = login(client, "admin")
    assert client.post(f"/admin/users/{OTHER}/make-admin", headers=headers).status_code == 200  # a second admin to act
    other = login(client, "bob")
    assert client.post(f"/admin/users/{ADMIN}/deactivate", headers=other).status_code == 200
    assert client.request(method, path, json=body, headers=headers).status_code == 400  # "Inactive user"


def test_forged_and_malformed_tokens_are_refused(client: TestClient) -> None:
    expired = token_for("2", exp=datetime.now(UTC) - timedelta(minutes=1))
    wrong_key = token_for("2", key="x" * 80)
    unsigned = {"Authorization": "Bearer " + jwt.encode({"sub": "2"}, key=None, algorithm="none")}
    other_algorithm = {"Authorization": "Bearer " + jwt.encode({"sub": "2"}, TEST_SECRET_KEY, algorithm="HS256")}
    for headers in (expired, wrong_key, unsigned, other_algorithm, {"Authorization": "Bearer nonsense"}):
        assert client.get("/auth/me", headers=headers).status_code == 401
    assert client.get("/auth/me", headers=token_for("2")).status_code == 200  # the control: the same shape, valid


def test_token_of_a_deleted_account_is_refused(client: TestClient) -> None:
    alice = login(client, "alice")
    assert client.delete("/admin/users/2", headers=login(client, "admin")).status_code == 204
    assert client.get("/auth/me", headers=alice).status_code == 401


def test_token_of_a_deactivated_account_is_refused(client: TestClient) -> None:
    alice = login(client, "alice")
    assert client.post("/admin/users/2/deactivate", headers=login(client, "admin")).status_code == 200
    assert client.get("/auth/me", headers=alice).status_code == 400
    assert client.get("/api/profile", headers=alice).status_code == 400


def test_login_errors_are_the_same_for_unknown_users_and_wrong_passwords(client: TestClient) -> None:
    unknown = client.post("/auth/token", data={"username": "nobody@example.com", "password": PASSWORD})
    wrong = client.post("/auth/token", data={"username": "alice@example.com", "password": "wrong-password"})
    assert (unknown.status_code, unknown.json()) == (wrong.status_code, wrong.json())
    assert unknown.status_code == 401


def test_password_login_is_refused_for_oauth_accounts_with_the_same_error(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    import asyncio

    async def make_oauth() -> None:
        async with three_users() as db:
            (await db.get(User, ALICE)).oauth_provider = "google"  # type: ignore[union-attr]
            await db.commit()

    asyncio.run(make_oauth())
    refused = client.post("/auth/token", data={"username": "alice@example.com", "password": PASSWORD})
    unknown = client.post("/auth/token", data={"username": "nobody@example.com", "password": PASSWORD})
    assert (refused.status_code, refused.json()) == (unknown.status_code, unknown.json())


def test_tokens_expire_and_carry_an_expiry() -> None:
    assert auth.ACCESS_TOKEN_EXPIRE_MINUTES == 30
    token = auth.create_access_token({"sub": "alice"}, timedelta(minutes=30))
    claims = jwt.decode(token, TEST_SECRET_KEY, algorithms=[auth.ALGORITHM])
    assert 0 < claims["exp"] - datetime.now(UTC).timestamp() <= 30 * 60
    assert auth.create_access_token({"sub": "alice"}).count(".") == 2  # no expiry given: still gets the 15 minute default
    assert jwt.decode(auth.create_access_token({"sub": "alice"}), TEST_SECRET_KEY, algorithms=[auth.ALGORITHM])["exp"]


def test_sign_up_is_rate_limited_per_client_address(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from vtt_server.routes.auth import register_limiter

    register_limiter.hits.clear()
    monkeypatch.setenv("VTT_REGISTER_RATE_LIMIT", "2")
    body = {"email": "carol@example.com", "password": PASSWORD}
    codes = [client.post("/auth/register", json={**body, "email": f"c{i}@example.com"}).status_code for i in range(4)]
    assert codes == [201, 201, 429, 429]
    register_limiter.hits.clear()


def test_route_table_covers_every_route() -> None:
    actual, declared = app_routes(), set(AUDIT) - {("MOUNT", "/")}  # the UI mount exists only when a built UI is present
    missing, stale = sorted(actual - declared), sorted(declared - actual)
    assert not missing, f"routes with no row in AUDIT (add each, with the test that guards it): {missing}"
    assert not stale, f"AUDIT rows for routes that no longer exist: {stale}"


def _unresolved_references() -> list[tuple[str, str, str]]:
    """Owner and user rows must name a real test as "<module>::<test>" (or JOB_ROUTES); returns the ones that do not."""
    bad = []
    for (method, path), (kind, guard) in AUDIT.items():
        if kind in ("public", "admin") or guard == "JOB_ROUTES":
            continue
        module, _, test = guard.partition("::")
        source = Path(__file__).with_name(f"{module}.py")
        if not test or not source.is_file() or f"def {test}(" not in source.read_text():
            bad.append((method, path, guard))
    return sorted(bad)


def test_every_guard_named_in_the_audit_table_exists() -> None:
    unresolved = _unresolved_references()
    assert not unresolved, f"AUDIT rows whose guard is not a real test (module::test): {unresolved}"


def _job_route_patterns_with_a_cross_user_test() -> set[tuple[str, str]]:
    """The route patterns the concrete JOB_ROUTES requests hit (the literal route wins over one with an id in its place)."""
    patterns = [(m, p) for (m, p), (_, guard) in AUDIT.items() if guard == "JOB_ROUTES"]
    covered = set()
    for method, path, _ in JOB_ROUTES:
        bare = path.split("?")[0]
        hits = [(m, p) for m, p in patterns if m == method and re.fullmatch(re.sub(r"\{[^/]+\}", "[^/]+", p), bare)]
        if hits:
            covered.add(min(hits, key=lambda hit: hit[1].count("{")))
    return covered


def test_every_route_the_audit_gives_to_job_routes_is_in_job_routes() -> None:
    claimed = {(m, p) for (m, p), (_, guard) in AUDIT.items() if guard == "JOB_ROUTES"}
    assert claimed == _job_route_patterns_with_a_cross_user_test()
