"""Provider-neutral integration contract.

Notifications identify changes; workers fetch content through a
``ProviderAdapter``. Provider-specific payloads never leak past the
adapter boundary — downstream code only sees these normalized types.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class IncomingMessageEvent:
    """Normalized change notification (the unit of durable receipts)."""

    provider: str
    connection_id: str
    provider_event_id: str
    provider_message_id: str
    received_at: datetime


@dataclass(frozen=True)
class ProviderAttachmentRef:
    attachment_id: str
    filename: str
    mime_type: str | None = None


@dataclass(frozen=True)
class ProviderMessage:
    provider_message_id: str
    sender_email: str | None
    subject: str | None
    attachments: list[ProviderAttachmentRef]


@dataclass(frozen=True)
class HistoryPage:
    message_ids: list[str]
    next_cursor: str | None


class ProviderError(Exception):
    """Provider call failed; ``status`` is the HTTP status when known."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class ProviderRateLimited(ProviderError):
    """HTTP 429 — retryable with backoff (Celery autoretry handles it)."""


class ProviderUnavailable(ProviderError):
    """HTTP 5xx / transport failure — retryable, then DLQ."""


@runtime_checkable
class ProviderAdapter(Protocol):
    """Everything the pipeline needs from a mail provider."""

    def fetch_message(self, provider_message_id: str) -> ProviderMessage:
        """Fetch message metadata + attachment references."""
        ...

    def fetch_attachment(self, provider_message_id: str, attachment_id: str) -> bytes:
        """Download one attachment's bytes."""
        ...

    def list_history_since(self, cursor: str | None) -> HistoryPage:
        """Message ids changed since ``cursor`` (reconciliation source)."""
        ...

    def renew_subscription(self, external_mailbox_id: str) -> datetime:
        """Renew the push watch; returns the new expiry."""
        ...


@dataclass(frozen=True)
class Attachment:
    """A downloaded attachment ready for the shared ingestion pipeline."""

    filename: str
    data: bytes
    attachment_id: str | None = None


@dataclass(frozen=True)
class ParsedIntake:
    """One fully-fetched message normalized for ingestion (IMAP fallback path)."""

    provider_message_id: str
    sender_email: str
    tenant_slug: str | None
    attachments: list[Attachment]
