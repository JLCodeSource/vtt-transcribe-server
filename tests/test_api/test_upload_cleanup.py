"""A refused, failed or cancelled upload leaves no job folder behind (and hostile file names stay out of paths)."""

import asyncio
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile

from vtt_server.app import app
from vtt_server.routes import transcription as tx

pytestmark = pytest.mark.usefixtures("fake_auth")


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path))
    return tmp_path


def _store(content: bytes, filename: str, job_id: str = "j1") -> int:
    upload = UploadFile(io.BytesIO(content), filename=filename)
    return asyncio.run(tx._store_upload(upload, {"job_id": job_id}))


def test_upload_over_the_limit_leaves_no_folder(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tx, "MAX_FILE_SIZE", 1024)
    with pytest.raises(tx.HTTPException) as caught:
        _store(b"x" * 4096, "big.mp3")
    assert caught.value.status_code == 413
    assert list(data_dir.iterdir()) == []


def test_cancelled_upload_leaves_no_folder(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def cancelled(_file: UploadFile, path: Path) -> int:
        await asyncio.to_thread(path.write_bytes, b"partial")
        raise asyncio.CancelledError

    monkeypatch.setattr(tx, "_copy_upload", cancelled)
    with pytest.raises(asyncio.CancelledError):
        _store(b"x", "a.mp3")
    assert list(data_dir.iterdir()) == []


@pytest.mark.parametrize("filename", ["../../etc/passwd.mp3", "..\\..\\evil.wav", "/abs/path.mp3", "a/b/../../../c.ogg"])
def test_hostile_file_names_never_reach_the_stored_path(data_dir: Path, filename: str) -> None:
    _store(b"audio", filename)
    stored = [p.relative_to(data_dir) for p in data_dir.rglob("*") if p.is_file()]
    assert len(stored) == 1
    assert stored[0].parts[0] == "j1"
    assert stored[0].name.startswith("input.")
    assert len(stored[0].parts) == 2


def test_detect_language_removes_its_temp_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.setattr(tx, "VideoTranscriber", lambda _key: type("T", (), {"detect_language": lambda *_a: "en"})())
    client = TestClient(app)
    ok = client.post("/api/detect-language", files={"file": ("a.mp3", b"audio")}, data={"api_key": "k"})
    assert ok.status_code == 200
    monkeypatch.setattr(tx, "VideoTranscriber", lambda _key: type("T", (), {"detect_language": lambda *_a: 1 / 0})())
    failed = client.post("/api/detect-language", files={"file": ("a.mp3", b"audio")}, data={"api_key": "k"})
    assert failed.status_code == 500
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("path", ["/api/transcribe", "/api/diarize"])
def test_empty_upload_is_refused_and_leaves_no_folder(data_dir: Path, path: str) -> None:
    client = TestClient(app)
    response = client.post(path, files={"file": ("silence.mp3", b"")}, data={"api_key": "k"})
    assert response.status_code == 422
    assert "empty" in response.json()["detail"].lower()
    assert list(data_dir.iterdir()) == []


def test_job_that_cannot_be_saved_leaves_no_folder(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken_save(_job: dict) -> None:
        msg = "database is down"
        raise OSError(msg)

    monkeypatch.setattr(tx.store, "save", broken_save)
    client = TestClient(app, raise_server_exceptions=False)
    response = client.post("/api/transcribe", files={"file": ("a.mp3", b"audio")}, data={"api_key": "k"})
    assert response.status_code == 500
    assert list(data_dir.iterdir()) == []
    assert tx.jobs == {}
