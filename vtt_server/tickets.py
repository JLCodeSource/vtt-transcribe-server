"""Short-lived tickets for URLs that cannot carry an Authorization header (see docs/DESIGN.md).

An ``<audio src>``, a download link and a WebSocket cannot send ``Authorization``, and a query string is logged by
proxies, kept in browser history and sent in ``Referer``. So the login token never goes in a URL. A signed-in client
asks for a ticket instead: a random string, kept here in memory, good for one purpose on one job for one user, and
useless as a bearer token anywhere else. The server runs as one process (jobs live in memory too), so no shared store.
"""

import secrets
import time
from typing import NamedTuple

# How long each kind lasts. Downloads and WebSocket connects are used once, straight away. A clip is played by an
# <audio> element that asks for the same URL again on every seek, so it stays valid for a listening session.
TTL_SECONDS = {"clip": 300, "download": 60, "ws": 60}
_SINGLE_USE = frozenset({"download", "ws"})


class _Ticket(NamedTuple):
    user_id: int
    purpose: str
    job_id: str
    expires: float


_live: dict[str, _Ticket] = {}


def _now() -> float:
    return time.monotonic()


def _purge(now: float) -> None:
    for ticket in [t for t, entry in _live.items() if entry.expires <= now]:
        del _live[ticket]


def issue(user_id: int, purpose: str, job_id: str) -> str:
    """A new ticket for ``user_id`` to use for ``purpose`` on job ``job_id``."""
    if purpose not in TTL_SECONDS:
        msg = f"unknown ticket purpose: {purpose}"
        raise ValueError(msg)
    now = _now()
    _purge(now)
    ticket = secrets.token_urlsafe(32)
    _live[ticket] = _Ticket(user_id, purpose, job_id, now + TTL_SECONDS[purpose])
    return ticket


def redeem(ticket: str, purpose: str, job_id: str) -> int | None:
    """The user id the ticket was issued to, if it is live and was issued for exactly this purpose and job."""
    entry = _live.get(ticket)
    if entry is None:
        return None
    if entry.expires <= _now():
        del _live[ticket]
        return None
    if (entry.purpose, entry.job_id) != (purpose, job_id):
        return None
    if purpose in _SINGLE_USE:
        del _live[ticket]
    return entry.user_id
