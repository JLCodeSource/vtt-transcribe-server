"""Audio duration, for the local-engine length cap (stub: filled in by the next commit)."""

from pathlib import Path


PROBE_TIMEOUT_SECONDS = 10


class ProbeTimeoutError(Exception):
    pass


def probe_seconds(path: Path) -> float | None:
    return None


def local_max_seconds() -> float:
    return 0.0
