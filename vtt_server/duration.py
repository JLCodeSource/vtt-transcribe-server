"""The upload probe: is it media, does it have audio, how long (the length feeds the local-engine cap).

The probe is ``ffmpeg -i <file>`` with no output: ffmpeg prints the container's duration and lists its streams and exits
at once, without decoding. One call tells the length, whether the file is media at all, and whether it has audio.
(The image bundles only the static ffmpeg binary, no ffprobe, and this probe also needs the container check and the
stream list that core's duration probe does not return.) It runs as an argument list, never through a shell, and is
killed after :data:`PROBE_TIMEOUT_SECONDS` (or the shorter ``VTT_FFMPEG_TIMEOUT`` ceiling).
"""

import logging
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from vtt_transcribe.ffmpeg import ffmpeg_timeout

logger = logging.getLogger(__name__)

PROBE_TIMEOUT_SECONDS = 10

# A local job with diarization needs about 1.1 GB per 10 minutes of audio, and memory grows with length; the 2 GB box
# holds 10 minutes (docs/AWS_EDGE.md, "What fits in 2 GB").
DEFAULT_LOCAL_MAX_SECONDS = 600

_DURATION = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
_INPUT = re.compile(r"^Input #\d+", re.MULTILINE)
_AUDIO_STREAM = re.compile(r"^\s*Stream #\S+: Audio:", re.MULTILINE)


def within_ceiling(seconds: float) -> float:
    """``seconds``, or the ``VTT_FFMPEG_TIMEOUT`` ceiling if that is shorter (the ceiling core applies to its calls)."""
    return min(seconds, ffmpeg_timeout(0))  # core's own floor (60 s) is above every server timeout: only the ceiling bites


class ProbeTimeoutError(Exception):
    """ffmpeg did not report the duration in time."""


@dataclass(frozen=True)
class MediaInfo:
    """What the one ffmpeg probe learned about an upload."""

    seconds: float | None  # None: the container does not say
    has_audio: bool
    is_media: bool


def probe(path: Path) -> MediaInfo | None:
    """What ffmpeg says about the file; ``None`` when ffmpeg is not installed (nothing can be told).

    Raises :class:`ProbeTimeoutError` when ffmpeg hangs.
    """
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path)]
    try:
        timeout = within_ceiling(PROBE_TIMEOUT_SECONDS)
        proc = subprocess.run(cmd, capture_output=True, check=False, timeout=timeout)  # noqa: S603
    except FileNotFoundError:
        logger.warning("ffmpeg is not installed: uploads are not checked for media or length")
        return None
    except subprocess.TimeoutExpired as exc:
        raise ProbeTimeoutError from exc
    output = proc.stderr.decode(errors="replace")
    match = _DURATION.search(output)
    seconds = None
    if match is not None:
        hours, minutes, secs = match.groups()
        seconds = int(hours) * 3600 + int(minutes) * 60 + float(secs)
    # ffmpeg prints "Input #0, ..." once it has recognised a container, even though this run (no output) exits non-zero
    return MediaInfo(
        seconds=seconds, has_audio=_AUDIO_STREAM.search(output) is not None, is_media=_INPUT.search(output) is not None
    )


def local_max_seconds() -> float:
    """Longest audio ``engine=local`` accepts: ``VTT_LOCAL_MAX_SECONDS`` (default 600; ``0`` disables the limit)."""
    try:
        value = float(os.environ.get("VTT_LOCAL_MAX_SECONDS") or DEFAULT_LOCAL_MAX_SECONDS)
    except ValueError:
        return DEFAULT_LOCAL_MAX_SECONDS
    return value if value >= 0 else DEFAULT_LOCAL_MAX_SECONDS
