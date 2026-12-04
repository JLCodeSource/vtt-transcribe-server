"""Administrators manage tiers: list, create, edit and delete them."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD, add_job
from vtt_server import retention
from vtt_server.app import app
from vtt_server.routes import transcription as tx


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:  # noqa: ARG001
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path))
    return TestClient(app)


def bearer(client: TestClient, name: str) -> dict[str, str]:
    r = client.post("/auth/token", data={"username": f"{name}@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_only_administrators_manage_tiers(client: TestClient) -> None:
    assert client.get("/admin/tiers").status_code == 401
    assert client.get("/admin/tiers", headers=bearer(client, "alice")).status_code == 403


def test_the_default_tier_is_always_listed_with_its_user_count(client: TestClient) -> None:
    body = client.get("/admin/tiers", headers=bearer(client, "admin")).json()
    assert body == [
        {"name": "basic", "storage_bytes": None, "retention_mode": None, "retention_days": None, "buffer_bytes": None,
         "user_count": 3, "is_default": True}
    ]  # fmt: skip


def test_create_edit_and_delete_a_tier(client: TestClient) -> None:
    admin = bearer(client, "admin")
    made = client.post(
        "/admin/tiers", headers=admin, json={"name": "extended", "storage_bytes": 5000, "retention_mode": "keep"}
    )
    assert made.status_code == 201, made.text
    assert (made.json()["name"], made.json()["storage_bytes"], made.json()["retention_mode"]) == ("extended", 5000, "keep")
    assert client.post("/admin/tiers", headers=admin, json={"name": "extended"}).status_code == 409
    edited = client.patch(
        "/admin/tiers/extended", headers=admin, json={"retention_mode": "hold", "retention_days": 30, "storage_bytes": None}
    )
    assert edited.status_code == 200, edited.text
    assert (edited.json()["retention_days"], edited.json()["storage_bytes"]) == (30, None)
    assert [t["name"] for t in client.get("/admin/tiers", headers=admin).json()] == ["basic", "extended"]
    assert client.delete("/admin/tiers/extended", headers=admin).status_code == 204
    assert client.delete("/admin/tiers/extended", headers=admin).status_code == 404


def test_tier_values_are_validated(client: TestClient) -> None:
    admin = bearer(client, "admin")
    for body in (
        {"name": ""},
        {"name": "x", "storage_bytes": -1},
        {"name": "x", "retention_mode": "forever"},
        {"name": "x", "retention_mode": "hold", "retention_days": 0},
        {"name": "x", "buffer_bytes": -5},
    ):
        assert client.post("/admin/tiers", headers=admin, json=body).status_code == 422, body


def test_the_default_tier_cannot_be_deleted(client: TestClient) -> None:
    assert client.delete("/admin/tiers/basic", headers=bearer(client, "admin")).status_code == 400


# ---- per-user tier, retention override and usage ----


def test_assigning_a_tier_shows_on_the_user_with_retention_and_usage(client: TestClient) -> None:
    admin = bearer(client, "admin")
    add_job("mine", 2, size=700)
    client.post(
        "/admin/tiers",
        headers=admin,
        json={"name": "extended", "storage_bytes": 5000, "retention_mode": "hold", "retention_days": 90},
    )
    r = client.put("/admin/users/2/tier", headers=admin, json={"tier": "extended"})
    assert r.status_code == 200, r.text
    user = r.json()
    assert user["tier"] == "extended"
    assert (user["storage_used_bytes"], user["storage_cap_bytes"]) == (700, 5000)
    assert user["retention"] == {"mode": "hold", "days": 90}
    assert user["retention_override"] is None
    assert client.get("/admin/users/2", headers=admin).json()["tier"] == "extended"
    assert client.get("/admin/users/3", headers=admin).json()["tier"] == "basic"


def test_an_unknown_tier_is_refused_and_only_administrators_assign(client: TestClient) -> None:
    admin = bearer(client, "admin")
    assert client.put("/admin/users/2/tier", headers=admin, json={"tier": "nope"}).status_code == 404
    assert client.put("/admin/users/2/tier", headers=bearer(client, "alice"), json={"tier": "basic"}).status_code == 403


def test_a_tier_with_users_cannot_be_deleted(client: TestClient) -> None:
    admin = bearer(client, "admin")
    client.post("/admin/tiers", headers=admin, json={"name": "extended"})
    client.put("/admin/users/2/tier", headers=admin, json={"tier": "extended"})
    assert client.delete("/admin/tiers/extended", headers=admin).status_code == 409


def test_an_administrator_overrides_a_users_retention_and_can_clear_it(client: TestClient) -> None:
    admin = bearer(client, "admin")
    r = client.put("/admin/users/2/retention", headers=admin, json={"mode": "hold", "days": 3})
    assert r.status_code == 200, r.text
    assert r.json()["retention_override"] == {"mode": "hold", "days": 3}
    assert r.json()["retention"] == {"mode": "hold", "days": 3}
    assert client.put("/admin/users/2/retention", headers=admin, json={"mode": "forever"}).status_code == 422
    cleared = client.put("/admin/users/2/retention", headers=admin, json={"mode": "default"})
    assert cleared.json()["retention_override"] is None
    assert cleared.json()["retention"]["mode"] == "hold"  # back to the platform default


# ---- a change reaches the jobs the user already has ----


def finished_job(client: TestClient, headers: dict[str, str], **data: str) -> str:
    """Submit a job as the user and mark it finished now; its id."""
    with patch("vtt_server.engines.local_engine_available", return_value=True):
        r = client.post(
            "/api/transcribe", headers=headers, files={"file": ("a.mp3", b"audio", "audio/mpeg")},
            data={"engine": "local", **data},
        )  # fmt: skip
    assert r.status_code == 200, r.text
    job = tx.jobs[r.json()["job_id"]]
    job.update(status="completed", completed_at=datetime.now(UTC).isoformat())
    retention.apply_expiry(job)
    return str(job["job_id"])


def policy(client: TestClient, headers: dict[str, str], job_id: str) -> tuple[Any, Any, bool]:
    job = client.get(f"/api/jobs/{job_id}", headers=headers).json()
    return job["retention_mode"], job["retention_days"], job["expires_at"] is not None


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("VTT_DEFAULT_RETENTION_DAYS", raising=False)


@pytest.mark.usefixtures("data_dir")
def test_moving_a_user_to_another_tier_changes_the_retention_of_jobs_they_did_not_choose(client: TestClient) -> None:
    admin, alice = bearer(client, "admin"), bearer(client, "alice")
    plain = finished_job(client, alice)
    chosen = finished_job(client, alice, retention_mode="delete")
    assert policy(client, alice, plain) == ("hold", 7, True)
    client.post("/admin/tiers", headers=admin, json={"name": "extended", "retention_mode": "keep"})
    client.put("/admin/users/2/tier", headers=admin, json={"tier": "extended"})
    assert policy(client, alice, plain) == ("keep", None, False)  # never expires now
    assert policy(client, alice, chosen) == ("delete", None, True)  # the user's own choice stands


@pytest.mark.usefixtures("data_dir")
def test_editing_a_tier_reaches_the_jobs_of_everyone_on_it(client: TestClient) -> None:
    admin, alice, bob = bearer(client, "admin"), bearer(client, "alice"), bearer(client, "bob")
    a, b = finished_job(client, alice), finished_job(client, bob)
    client.patch("/admin/tiers/basic", headers=admin, json={"retention_mode": "hold", "retention_days": 2})
    assert policy(client, alice, a) == ("hold", 2, True)
    assert policy(client, bob, b) == ("hold", 2, True)


@pytest.mark.usefixtures("data_dir")
def test_an_override_beats_a_jobs_own_choice_and_clearing_it_brings_the_choice_back(client: TestClient) -> None:
    admin, alice = bearer(client, "admin"), bearer(client, "alice")
    chosen = finished_job(client, alice, retention_mode="keep")
    client.put("/admin/users/2/retention", headers=admin, json={"mode": "hold", "days": 1})
    assert policy(client, alice, chosen) == ("hold", 1, True)
    client.put("/admin/users/2/retention", headers=admin, json={"mode": "default"})
    assert policy(client, alice, chosen) == ("keep", None, False)


@pytest.mark.usefixtures("data_dir")
def test_a_user_cannot_change_a_jobs_retention_while_an_override_is_set(client: TestClient) -> None:
    admin, alice = bearer(client, "admin"), bearer(client, "alice")
    job = finished_job(client, alice)
    client.put("/admin/users/2/retention", headers=admin, json={"mode": "hold", "days": 1})
    r = client.put(f"/api/jobs/{job}/retention", headers=alice, json={"mode": "keep"})
    assert r.status_code == 409
    assert policy(client, alice, job) == ("hold", 1, True)
