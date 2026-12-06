"""Tickets for the URLs that cannot carry a login token (see :mod:`vtt_server.tickets`)."""

from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from vtt_server import tickets
from vtt_server.access import owned_job
from vtt_server.auth import get_current_active_user
from vtt_server.models import User

router = APIRouter(prefix="/api/jobs/{job_id}", tags=["tickets"])


class TicketRequest(BaseModel):
    """What the ticket is for: a speaker ``clip``, a transcript ``download`` or the job's WebSocket (``ws``)."""

    purpose: Literal["clip", "download", "ws"]


class TicketResponse(BaseModel):
    """The ticket to put in ``?ticket=``, and how many seconds it stays valid."""

    ticket: str
    expires_in: int


@router.post("/ticket")
async def create_ticket(
    body: TicketRequest,
    job: dict[str, Any] = Depends(owned_job),
    user: User = Depends(get_current_active_user),
) -> TicketResponse:
    """A short-lived ticket for one purpose on this job, so the login token never has to go in a URL.

    Needs the Authorization header (a ticket cannot make tickets). A download or WebSocket ticket works once; a clip
    ticket works repeatedly until it expires, because an audio element asks for the same URL again on every seek.
    """
    return TicketResponse(
        ticket=tickets.issue(user.id, body.purpose, job["job_id"]), expires_in=tickets.TTL_SECONDS[body.purpose]
    )
