"""Audio duration, for the local-engine length cap.

The probe is ``ffmpeg -i <file>`` with no output: ffmpeg prints the container's duration and exits at once, without
decoding. (The image bundles only the static ffmpeg binary, no ffprobe, and the server cannot rely on probing helpers
in core releases newer than the one it pins.) It runs as an argument list, never through a shell, and is killed
after :data:`PROBE_TIMEOUT_SECONDS`.
"""

import logging
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

PROBE_TIMEOUT_SECONDS = 10

# A local job with diarization needs about 1.1 GB per 10 minutes of audio, and memory grows with length; the 2 GB box
# holds 10 minutes (docs/AWS_EDGE.md, "What fits in 2 GB").
DEFAULT_LOCAL_MAX_SECONDS = 600

_DURATION = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")


class ProbeTimeoutError(Exception):
    """ffmpeg did not report the duration in time."""


@dataclass(frozen=True)
class MediaInfo:
    """What the one ffmpeg probe learned about an upload."""

    seconds: float | None  # None: the container does not say
    has_audio: bool
    is_media: bool


def probe(path: Path) -> MediaInfo | None:  # stub: the real probe comes with the next commit
    return MediaInfo(seconds=None, has_audio=True, is_media=True)


def probe_seconds(path: Path) -> float | None:
    """The audio length in seconds; ``None`` when it cannot be told (unknown duration, or ffmpeg is not installed).

    Raises :class:`ProbeTimeoutError` when ffmpeg hangs.
    """
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, check=False, timeout=PROBE_TIMEOUT_SECONDS)  # noqa: S603
    except FileNotFoundError:
        logger.warning("ffmpeg is not installed: audio length is not checked")
        return None
    except subprocess.TimeoutExpired as exc:
        raise ProbeTimeoutError from exc
    match = _DURATION.search(proc.stderr.decode(errors="replace"))
    if match is None:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def local_max_seconds() -> float:
    """Longest audio ``engine=local`` accepts: ``VTT_LOCAL_MAX_SECONDS`` (default 600; ``0`` disables the limit)."""
    try:
        value = float(os.environ.get("VTT_LOCAL_MAX_SECONDS") or DEFAULT_LOCAL_MAX_SECONDS)
    except ValueError:
        return DEFAULT_LOCAL_MAX_SECONDS
    return value if value >= 0 else DEFAULT_LOCAL_MAX_SECONDS
