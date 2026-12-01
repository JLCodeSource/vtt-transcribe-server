"""Email cannot be used to spam a third party: each recipient, and the server as a whole, get a capped number per window."""

from collections.abc import Iterator
from typing import Any

import pytest

from vtt_server import mailer


class FakeSmtp:
    sent: list[str]

    def __init__(self, sent: list[str]) -> None:
        self.sent = sent

    def __enter__(self) -> "FakeSmtp":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def starttls(self, **_: Any) -> None: ...

    def send_message(self, msg: Any) -> None:
        self.sent.append(msg["To"])


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    sent: list[str] = []
    monkeypatch.setenv("SMTP_HOST", "smtp.invalid")
    monkeypatch.setattr(mailer, "transport_factory", lambda _settings: FakeSmtp(sent))
    for limiter in (mailer.mail_recipient_limiter, mailer.mail_total_limiter):
        limiter.hits.clear()
    yield sent
    for limiter in (mailer.mail_recipient_limiter, mailer.mail_total_limiter):
        limiter.hits.clear()


def send(to: str) -> bool:
    return mailer.send_email_sync(to, "Hello", "text", "<p>html</p>")


def test_one_recipient_gets_a_capped_number_of_messages_per_window(outbox: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_MAIL_RECIPIENT_RATE_LIMIT", "2")
    monkeypatch.setenv("VTT_MAIL_RATE_LIMIT", "0")
    assert [send("victim@example.com") for _ in range(3)] == [True, True, False]
    assert send("Victim@Example.com") is False  # the same mailbox however it is spelled
    assert send("friend@example.com") is True
    assert outbox == ["victim@example.com", "victim@example.com", "friend@example.com"]


def test_the_server_as_a_whole_sends_a_capped_number_of_messages_per_window(
    outbox: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VTT_MAIL_RECIPIENT_RATE_LIMIT", "0")
    monkeypatch.setenv("VTT_MAIL_RATE_LIMIT", "2")
    assert [send(f"user{n}@example.com") for n in range(3)] == [True, True, False]
    assert len(outbox) == 2


def test_the_limits_can_be_switched_off(outbox: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_MAIL_RECIPIENT_RATE_LIMIT", "0")
    monkeypatch.setenv("VTT_MAIL_RATE_LIMIT", "0")
    assert all(send("victim@example.com") for _ in range(20))
    assert len(outbox) == 20
