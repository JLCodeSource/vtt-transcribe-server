"""Admin API: list, deactivate, force reset, delete, and the guards around them (in-memory SQLite)."""

from collections.abc import AsyncGenerator, Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import OpenDb
from vtt_server.app import app
from vtt_server.auth import get_current_admin, get_password_hash
from vtt_server.database import get_db
from vtt_server.models import TranscriptionJob, User

PASSWORD = "correct-horse-battery"


@pytest.fixture
def client(memory_db: OpenDb) -> Iterator[TestClient]:
    async def seed(db: AsyncSession) -> None:
        hashed = get_password_hash(PASSWORD)
        db.add(User(email="admin@example.com", hashed_password=hashed, is_superuser=True))
        db.add(User(email="alice@example.com", hashed_password=hashed))
        db.add(User(email="bob@example.com", hashed_password=hashed))
        await db.commit()
        db.add(TranscriptionJob(job_id="job-1", user_id=2, filename="a.wav", status="completed"))
        await db.commit()

    maker = memory_db(seed)

    async def override() -> AsyncGenerator[AsyncSession, None]:
        async with maker() as db:
            yield db

    app.dependency_overrides[get_db] = override
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def login(client: TestClient, name: str, password: str = PASSWORD) -> dict[str, str]:
    r = client.post("/auth/token", data={"username": f"{name}@example.com", "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_requires_admin(client: TestClient) -> None:
    assert client.get("/admin/users").status_code == 401
    assert client.get("/admin/users", headers=login(client, "alice")).status_code == 403


def test_list_search_and_counts(client: TestClient) -> None:
    h = login(client, "admin")
    body = client.get("/admin/users", headers=h).json()
    assert body["total"] == 3
    assert {u["email"]: u["job_count"] for u in body["users"]} == {
        "admin@example.com": 0,
        "alice@example.com": 1,
        "bob@example.com": 0,
    }
    assert all("username" not in u for u in body["users"])
    assert "hashed_password" not in client.get("/admin/users", headers=h).text
    found = client.get("/admin/users", params={"q": "ali"}, headers=h).json()
    assert [u["email"] for u in found["users"]] == ["alice@example.com"]


def test_deactivate_blocks_login_and_existing_token(client: TestClient) -> None:
    alice_h = login(client, "alice")
    h = login(client, "admin")
    assert client.post("/admin/users/2/deactivate", headers=h).json()["is_active"] is False
    assert client.get("/auth/me", headers=alice_h).status_code == 400  # existing token stops working
    r = client.post("/auth/token", data={"username": "alice@example.com", "password": PASSWORD})
    assert r.status_code == 403
    assert client.post("/admin/users/2/activate", headers=h).json()["is_active"] is True
    login(client, "alice")


def test_force_reset_requires_change_before_use(client: TestClient) -> None:
    h = login(client, "admin")
    r = client.post("/admin/users/2/reset-password", headers=h)
    assert r.status_code == 200
    temp = r.json()["temporary_password"]
    assert len(temp) >= 8

    assert (
        client.post("/auth/token", data={"username": "alice@example.com", "password": PASSWORD}).status_code == 401
    )  # old one dead
    token = client.post("/auth/token", data={"username": "alice@example.com", "password": temp}).json()
    assert token["must_change_password"] is True
    ah = {"Authorization": f"Bearer {token['access_token']}"}
    assert client.get("/auth/me", headers=ah).json()["must_change_password"] is True
    assert client.get("/user/jobs/", headers=ah).status_code == 403  # blocked until changed

    too_short = {"current_password": temp, "new_password": "short"}
    assert client.post("/auth/change-password", json=too_short, headers=ah).status_code == 400
    good = {"current_password": temp, "new_password": "a-brand-new-pass"}
    ok = client.post("/auth/change-password", json=good, headers=ah)
    assert ok.status_code == 200
    assert client.get("/user/jobs/", headers=ah).status_code == 401  # the session that was forced to change is replaced
    fresh = {"Authorization": f"Bearer {ok.json()['access_token']}"}
    assert client.get("/user/jobs/", headers=fresh).status_code == 200
    relogin = client.post("/auth/token", data={"username": "alice@example.com", "password": "a-brand-new-pass"})
    assert relogin.json()["must_change_password"] is False


def test_reset_with_chosen_password(client: TestClient) -> None:
    h = login(client, "admin")
    chosen = {"temporary_password": "temp-pass-123"}
    r = client.post("/admin/users/3/reset-password", json=chosen, headers=h)
    assert r.json()["temporary_password"] == "temp-pass-123"
    weak = {"temporary_password": "x"}
    assert client.post("/admin/users/3/reset-password", json=weak, headers=h).status_code == 400


def test_delete_user_removes_jobs(client: TestClient) -> None:
    h = login(client, "admin")
    assert client.delete("/admin/users/2", headers=h).status_code == 204
    assert client.get("/admin/users/2", headers=h).status_code == 404
    assert client.get("/admin/users", headers=h).json()["total"] == 2
    assert client.post("/auth/token", data={"username": "alice@example.com", "password": PASSWORD}).status_code == 401


def test_guards_on_self_and_last_admin(client: TestClient) -> None:
    h = login(client, "admin")
    assert client.delete("/admin/users/1", headers=h).status_code == 400
    assert client.post("/admin/users/1/deactivate", headers=h).status_code == 400
    assert client.post("/admin/users/1/remove-admin", headers=h).status_code == 400
    # a second admin can demote the first, but only while another active admin remains
    assert client.post("/admin/users/2/make-admin", headers=h).json()["is_superuser"] is True
    h2 = login(client, "alice")
    assert client.post("/admin/users/1/remove-admin", headers=h2).status_code == 200
    assert client.post("/admin/users/3/deactivate", headers=h).status_code == 403  # the demoted admin lost access


@pytest.mark.parametrize(
    ("method", "path", "detail"),
    [
        ("post", "/admin/users/1/remove-admin", "Cannot remove the last active administrator"),
        ("post", "/admin/users/1/deactivate", "Cannot deactivate the last active administrator"),
        ("delete", "/admin/users/1", "Cannot delete the last active administrator"),
    ],
)
def test_the_last_active_administrator_is_protected_from_another_caller(
    client: TestClient, method: str, path: str, detail: str
) -> None:
    """Characterisation. The self-guard normally answers first, so act as a caller who is not the target.

    The caller is not in the table, as after a concurrent demotion: the guard must hold on its own.
    """
    app.dependency_overrides[get_current_admin] = lambda: User(id=99, email="gone@example.com", is_superuser=True)
    r = client.request(method, path)
    assert (r.status_code, r.json()["detail"]) == (400, detail)
    assert client.get("/admin/users/1", headers=login(client, "admin")).json()["is_superuser"] is True


def test_unknown_user_404(client: TestClient) -> None:
    h = login(client, "admin")
    assert client.get("/admin/users/999", headers=h).status_code == 404
    assert client.delete("/admin/users/999", headers=h).status_code == 404
