"""The bounded duration probe and the local-engine length setting (bead vtt-local-duration-cap)."""

import stat
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from vtt_server import duration


def fake_ffmpeg(directory: Path, body: str) -> Path:
    """A stand-in ``ffmpeg`` first on PATH; ``body`` is its shell script."""
    script = directory / "ffmpeg"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


@pytest.fixture
def bin_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "bin"
    directory.mkdir()
    monkeypatch.setenv("PATH", f"{directory}:/usr/bin:/bin")
    return directory


def test_probe_reads_the_duration_ffmpeg_prints(bin_dir: Path, tmp_path: Path) -> None:
    fake_ffmpeg(bin_dir, "echo '  Duration: 01:02:03.50, start: 0.000000, bitrate: 128 kb/s' >&2; exit 1")

    assert duration.probe(tmp_path / "a.mp3").seconds == pytest.approx(3723.5)


def test_probe_passes_the_path_as_one_argument_never_through_a_shell(bin_dir: Path, tmp_path: Path) -> None:
    seen = tmp_path / "argv"
    fake_ffmpeg(bin_dir, f'for a in "$@"; do echo "$a"; done > {seen}; echo "Duration: 00:00:01.00," >&2; exit 1')
    hostile = tmp_path / "a; touch pwned $(id).mp3"

    duration.probe(hostile)

    assert str(hostile) in seen.read_text().splitlines()
    assert not (tmp_path / "pwned").exists()


def test_probe_gives_up_on_a_hung_ffmpeg(bin_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_ffmpeg(bin_dir, "exec sleep 30")
    monkeypatch.setattr(duration, "PROBE_TIMEOUT_SECONDS", 0.5)

    with pytest.raises(duration.ProbeTimeoutError):
        duration.probe(tmp_path / "a.mp3")


def probe_timeouts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[float]:
    """Run one probe against a stubbed ``subprocess.run`` and return the timeouts it was given."""
    seen: list[float] = []

    def fake_run(_cmd: list[str], **kwargs: float) -> MagicMock:
        seen.append(kwargs["timeout"])
        return MagicMock(stderr=b"")

    monkeypatch.setattr(duration.subprocess, "run", fake_run)
    duration.probe(tmp_path / "a.mp3")
    return seen


def test_the_ffmpeg_ceiling_shortens_the_probe_timeout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("VTT_FFMPEG_TIMEOUT", "3")
    seen = probe_timeouts(monkeypatch, tmp_path)

    assert seen == [3]


def test_the_ffmpeg_ceiling_never_lengthens_the_probe_timeout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("VTT_FFMPEG_TIMEOUT", "3600")
    seen = probe_timeouts(monkeypatch, tmp_path)

    assert seen == [duration.PROBE_TIMEOUT_SECONDS]


@pytest.mark.parametrize("output", ["Duration: N/A, bitrate: N/A", "nothing useful", ""])
def test_probe_is_none_when_the_duration_is_unknown(bin_dir: Path, tmp_path: Path, output: str) -> None:
    fake_ffmpeg(bin_dir, f"echo '{output}' >&2; exit 1")

    assert duration.probe(tmp_path / "a.mp3").seconds is None


@pytest.mark.usefixtures("bin_dir")
def test_probe_is_none_when_ffmpeg_is_not_installed(tmp_path: Path) -> None:
    assert duration.probe(tmp_path / "a.mp3") is None


MP3 = (
    "Input #0, mp3, from 'a.mp3':\n  Duration: 00:00:02.00, start: 0.0, bitrate: 128 kb/s"
    "\n  Stream #0:0: Audio: mp3, 44100 Hz, stereo"
)
MP4_SILENT = (
    "Input #0, mov,mp4, from 'a.mp4':\n  Duration: 00:00:02.00, start: 0.0\n  Stream #0:0[0x1](und): Video: h264, 64x64"
)
MP4_WITH_SOUND = MP4_SILENT + "\n  Stream #0:1[0x2](und): Audio: aac, 44100 Hz"
NOT_MEDIA = "a.mp3: Invalid data found when processing input"


@pytest.mark.parametrize(
    ("output", "expected"),
    [  # expected: (is_media, has_audio)
        (MP3, (True, True)),
        (MP4_WITH_SOUND, (True, True)),
        (MP4_SILENT, (True, False)),
        (NOT_MEDIA, (False, False)),
        ("", (False, False)),
    ],
)
def test_probe_tells_media_from_other_files_and_whether_it_has_sound(
    bin_dir: Path, tmp_path: Path, output: str, expected: tuple[bool, bool]
) -> None:
    fake_ffmpeg(bin_dir, f"cat >&2 <<'EOF'\n{output}\nEOF\nexit 1")

    info = duration.probe(tmp_path / "a.mp3")

    assert info is not None
    assert (info.is_media, info.has_audio) == expected


def test_the_local_limit_defaults_to_ten_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VTT_LOCAL_MAX_SECONDS", raising=False)
    assert duration.local_max_seconds() == 600


@pytest.mark.parametrize(("raw", "expected"), [("1200", 1200), ("0", 0), ("abc", 600), ("-5", 600), ("", 600)])
def test_the_local_limit_can_be_set_or_disabled_with_zero(monkeypatch: pytest.MonkeyPatch, raw: str, expected: float) -> None:
    monkeypatch.setenv("VTT_LOCAL_MAX_SECONDS", raw)
    assert duration.local_max_seconds() == expected
