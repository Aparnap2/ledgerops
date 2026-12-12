"""IMAP fallback parsing (no network, no live mailbox)."""

from email.message import EmailMessage

import pytest

from backend.infrastructure.config import Settings
from backend.infrastructure.email.parser import parse_raw_email
from backend.infrastructure.email.poller import imap_enabled

pytestmark = pytest.mark.unit


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


def test_parse_raw_email_extracts_sender_and_attachment() -> None:
    message = EmailMessage()
    message["From"] = "Billing <billing@acme.example>"
    message["Subject"] = "Invoice 42"
    message["Message-ID"] = "<msg-42@acme.example>"
    message.set_content("See attached.")
    message.add_attachment(
        b"%PDF-1.7\nfake\n", maintype="application", subtype="pdf", filename="bill.pdf"
    )

    parsed = parse_raw_email(message.as_bytes())

    assert parsed.sender_email == "billing@acme.example"
    assert parsed.provider_message_id == "<msg-42@acme.example>"
    assert len(parsed.attachments) == 1
    assert parsed.attachments[0].filename == "bill.pdf"
    assert parsed.attachments[0].data.startswith(b"%PDF-")


def test_imap_disabled_without_configuration() -> None:
    assert imap_enabled(_settings()) is False
    assert imap_enabled(_settings(imap_host="imap.example.com")) is False
    assert (
        imap_enabled(
            _settings(
                imap_host="imap.example.com",
                imap_username="inbox@example.com",
                imap_password="configured-secret-value",
            )
        )
        is True
    )
