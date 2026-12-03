"""Tiers: a user's tier sets their storage allowance (and, further down, their retention); the default tier follows the
platform's environment settings."""

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD
from vtt_server import retention
from vtt_server.app import app
from vtt_server.models import Tier, User
from vtt_server.routes import transcription as tx


@pytest.fixture
def maker(three_users: async_sessionmaker[AsyncSession]) -> async_sessionmaker[AsyncSession]:
    return three_users


@pytest.fixture
def client(maker: async_sessionmaker[AsyncSession], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("VTT_USER_STORAGE_QUOTA_BYTES", raising=False)
    monkeypatch.delenv("VTT_DEFAULT_RETENTION_DAYS", raising=False)
    assert maker
    return TestClient(app)


def bearer(client: TestClient, name: str) -> dict[str, str]:
    r = client.post("/auth/token", data={"username": f"{name}@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def put_in_tier(maker: async_sessionmaker[AsyncSession], name: str, tier: str, **settings: Any) -> None:
    """Make (or update) the tier and move the user onto it, straight in the database."""

    async def write() -> None:
        async with maker() as db:
            row = (await db.execute(select(Tier).where(Tier.name == tier))).scalar_one_or_none()
            if row is None:
                row = Tier(name=tier)
                db.add(row)
            for key, value in settings.items():
                setattr(row, key, value)
            user = (await db.execute(select(User).where(User.email == f"{name}@example.com"))).scalar_one()
            user.tier_name = tier
            await db.commit()

    asyncio.run(write())


def upload(client: TestClient, headers: dict[str, str]) -> Any:
    with patch("vtt_server.engines.local_engine_available", return_value=True):
        return client.post(
            "/api/transcribe", headers=headers, files={"file": ("a.mp3", b"audio", "audio/mpeg")}, data={"engine": "local"}
        )


def test_profile_shows_the_tier_and_its_allowance(client: TestClient, maker: async_sessionmaker[AsyncSession]) -> None:
    alice = bearer(client, "alice")
    tx.jobs["mine"] = {"job_id": "mine", "user_id": 2, "status": "completed", "file_size": 700}
    put_in_tier(maker, "alice", "extended", storage_bytes=5000)
    profile = client.get("/api/profile", headers=alice).json()
    assert profile["tier"] == "extended"
    assert profile["storage"] == {"used_bytes": 700, "cap_bytes": 5000}


def test_the_default_tier_follows_the_platform_setting(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    alice = bearer(client, "alice")
    assert client.get("/api/profile", headers=alice).json()["storage"]["cap_bytes"] is None
    monkeypatch.setenv("VTT_USER_STORAGE_QUOTA_BYTES", "4096")
    profile = client.get("/api/profile", headers=alice).json()
    assert (profile["tier"], profile["storage"]["cap_bytes"]) == ("basic", 4096)


def test_a_tier_can_lift_the_platform_cap(
    client: TestClient, maker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VTT_USER_STORAGE_QUOTA_BYTES", "4096")
    put_in_tier(maker, "alice", "unlimited", storage_bytes=0)  # 0 is an explicit "no limit"
    assert client.get("/api/profile", headers=bearer(client, "alice")).json()["storage"]["cap_bytes"] is None


def test_uploads_are_checked_against_the_users_tier(client: TestClient, maker: async_sessionmaker[AsyncSession]) -> None:
    put_in_tier(maker, "alice", "small", storage_bytes=10)  # each upload below is 5 bytes
    alice, bob = bearer(client, "alice"), bearer(client, "bob")
    assert upload(client, alice).status_code == 200
    assert upload(client, alice).status_code == 200  # 5 + 5 == the allowance
    refused = upload(client, alice)
    assert refused.status_code == 413
    assert "storage" in refused.json()["detail"].lower()
    assert upload(client, bob).status_code == 200  # bob is on the default tier, which has no cap here


def test_changing_the_tier_changes_the_next_upload(client: TestClient, maker: async_sessionmaker[AsyncSession]) -> None:
    put_in_tier(maker, "alice", "small", storage_bytes=5)
    alice = bearer(client, "alice")
    assert upload(client, alice).status_code == 200
    assert upload(client, alice).status_code == 413
    put_in_tier(maker, "alice", "large", storage_bytes=1000)
    assert upload(client, alice).status_code == 200


# ---- retention: the job's choice, the user's default, the tier, the platform; an administrator's override beats all ----


def test_resolve_falls_back_from_the_users_default_to_the_tier_to_the_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_DEFAULT_RETENTION_DAYS", "30")
    keep = ("keep", None)
    assert retention.resolve(None, None, None, None) == {"mode": "hold", "days": 30}
    assert retention.resolve(None, None, None, None, tier=keep) == {"mode": "keep", "days": None}
    assert retention.resolve(None, None, "hold", 3, tier=keep) == {"mode": "hold", "days": 3}  # the user's own default
    assert retention.resolve("delete", None, "hold", 3, tier=keep) == {"mode": "delete", "days": None}  # the job's choice
    assert retention.resolve(None, None, None, None, tier=("hold", 90)) == {"mode": "hold", "days": 90}


def test_an_override_beats_the_job_the_user_and_the_tier() -> None:
    override = ("hold", 2)
    assert retention.resolve("keep", None, "keep", None, tier=("keep", None), override=override) == {"mode": "hold", "days": 2}


def test_a_new_job_follows_the_tier_unless_the_user_or_the_job_chooses(
    client: TestClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    put_in_tier(maker, "alice", "extended", retention_mode="hold", retention_days=90)
    alice = bearer(client, "alice")

    def submitted(**data: str) -> dict[str, Any]:
        with patch("vtt_server.engines.local_engine_available", return_value=True):
            r = client.post(
                "/api/transcribe", headers=alice, files={"file": ("a.mp3", b"audio", "audio/mpeg")},
                data={"engine": "local", **data},
            )  # fmt: skip
        assert r.status_code == 200, r.text
        return client.get(f"/api/jobs/{r.json()['job_id']}", headers=alice).json()  # type: ignore[no-any-return]

    assert (submitted()["retention_mode"], submitted()["retention_days"]) == ("hold", 90)
    assert submitted(retention_mode="keep")["retention_mode"] == "keep"
    client.patch("/api/profile", headers=alice, json={"retention_mode": "hold", "retention_days": 5})
    assert submitted()["retention_days"] == 5
    profile = client.get("/api/profile", headers=alice).json()
    assert profile["effective_retention"] == {"mode": "hold", "days": 5}
    assert profile["tier_retention"] == {"mode": "hold", "days": 90}


def test_profile_shows_the_tier_retention_when_the_user_has_no_default_of_their_own(
    client: TestClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    put_in_tier(maker, "alice", "extended", retention_mode="keep")
    profile = client.get("/api/profile", headers=bearer(client, "alice")).json()
    assert profile["effective_retention"] == {"mode": "keep", "days": None}
    assert profile["tier_retention"] == {"mode": "keep", "days": None}
