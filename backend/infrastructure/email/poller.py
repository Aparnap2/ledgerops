"""IMAP poller: fetch unseen mail and feed the shared intake path.

Disabled unless IMAP_* settings are present. The network fetch lives here;
message parsing is in ``parser`` so it is unit-testable without a server.
Live-server behaviour is unverified in this environment (no IMAP fixture
server) — the Celery task is the integration point when one is configured.
"""

from __future__ import annotations

import imaplib

import structlog

from backend.infrastructure.config import Settings

logger = structlog.get_logger(__name__)


def imap_enabled(settings: Settings) -> bool:
    return bool(settings.imap_host and settings.imap_username and settings.imap_password)


def fetch_unseen(settings: Settings, limit: int) -> list[bytes]:
    """Fetch up to ``limit`` unseen raw messages (marking them seen)."""
    if not imap_enabled(settings):
        return []
    password = settings.imap_password.get_secret_value() if settings.imap_password else ""
    raw_messages: list[bytes] = []
    with imaplib.IMAP4_SSL(settings.imap_host or "", settings.imap_port) as mail:
        mail.login(settings.imap_username or "", password)
        mail.select(settings.imap_mailbox)
        _status, data = mail.search(None, "UNSEEN")
        ids = (data[0].split() if data and data[0] else [])[:limit]
        for message_id in ids:
            _status, fetched = mail.fetch(message_id, "(RFC822)")
            if fetched and fetched[0] and isinstance(fetched[0][1], bytes):
                raw_messages.append(fetched[0][1])
                mail.store(message_id, "+FLAGS", "\\Seen")
    return raw_messages
