"""Tickets: short-lived, single-purpose stand-ins for the login token in media, download and WebSocket URLs."""

import pytest

from vtt_server import tickets


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """A settable clock: ``clock[0]`` is the current time in seconds."""
    now = [1000.0]
    monkeypatch.setattr(tickets, "_now", lambda: now[0])
    return now


@pytest.fixture(autouse=True)
def empty_store() -> None:
    tickets._live.clear()


def test_a_ticket_gives_back_its_user(clock: list[float]) -> None:  # noqa: ARG001
    ticket = tickets.issue(7, "clip", "j1")
    assert tickets.redeem(ticket, "clip", "j1") == 7


def test_tickets_are_random_and_not_a_login_token(clock: list[float]) -> None:  # noqa: ARG001
    first, second = tickets.issue(7, "clip", "j1"), tickets.issue(7, "clip", "j1")
    assert first != second
    assert len(first) >= 32
    assert first.count(".") != 2  # not shaped like a JWT


def test_a_ticket_only_works_for_its_own_purpose_and_job(clock: list[float]) -> None:  # noqa: ARG001
    ticket = tickets.issue(7, "clip", "j1")
    assert tickets.redeem(ticket, "download", "j1") is None
    assert tickets.redeem(ticket, "clip", "j2") is None
    assert tickets.redeem(ticket, "clip", "j1") == 7  # a wrong guess does not spend it


def test_unknown_tickets_are_refused(clock: list[float]) -> None:  # noqa: ARG001
    assert tickets.redeem("", "clip", "j1") is None
    assert tickets.redeem("garbage", "clip", "j1") is None


def test_a_ticket_expires(clock: list[float]) -> None:
    ticket = tickets.issue(7, "download", "j1")
    clock[0] += tickets.TTL_SECONDS["download"] + 1
    assert tickets.redeem(ticket, "download", "j1") is None


def test_download_and_websocket_tickets_are_single_use(clock: list[float]) -> None:  # noqa: ARG001
    for purpose in ("download", "ws"):
        ticket = tickets.issue(7, purpose, "j1")
        assert tickets.redeem(ticket, purpose, "j1") == 7
        assert tickets.redeem(ticket, purpose, "j1") is None


def test_a_clip_ticket_lasts_a_listening_session_for_seeking(clock: list[float]) -> None:
    """An <audio> element asks for the same URL again on every seek, so a clip ticket can be used repeatedly."""
    ticket = tickets.issue(7, "clip", "j1")
    clock[0] += 120
    assert tickets.redeem(ticket, "clip", "j1") == 7
    assert tickets.redeem(ticket, "clip", "j1") == 7
    clock[0] += tickets.TTL_SECONDS["clip"]
    assert tickets.redeem(ticket, "clip", "j1") is None


def test_download_and_websocket_tickets_last_about_a_minute() -> None:
    assert tickets.TTL_SECONDS["download"] == tickets.TTL_SECONDS["ws"] == 60


def test_an_unknown_purpose_cannot_be_issued() -> None:
    with pytest.raises(ValueError, match="purpose"):
        tickets.issue(7, "everything", "j1")
