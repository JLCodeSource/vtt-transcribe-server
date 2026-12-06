"""Short-lived tickets for URLs that cannot carry an Authorization header (see docs/DESIGN.md)."""

import time

TTL_SECONDS: dict[str, int] = {}
_live: dict[str, tuple[int, str, str, float]] = {}


def _now() -> float:
    return time.monotonic()


def issue(user_id: int, purpose: str, job_id: str) -> str:
    """A new ticket for ``user_id`` to use for ``purpose`` on job ``job_id``."""
    return ""


def redeem(ticket: str, purpose: str, job_id: str) -> int | None:
    """The user id the ticket was issued to, if it is live and was issued for exactly this purpose and job."""
    return None
