"""RFC822 parsing for the IMAP poller (pure; no network here)."""

from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from typing import cast

from backend.domain.integrations.events import Attachment, ParsedIntake


def parse_raw_email(raw: bytes, *, tenant_slug: str | None = None) -> ParsedIntake:
    """Parse one raw message into the shared intake shape.

    Attachments are decoded by the stdlib parser; non-attachment bodies are
    ignored (intake only accepts file attachments, same as the webhook).
    """
    message = BytesParser(policy=policy.default).parsebytes(raw)
    _name, sender = parseaddr(str(message.get("From", "")))
    message_id = str(message.get("Message-ID", "")).strip()
    attachments: list[Attachment] = []
    for part in message.walk():
        if part.get_content_maintype() == "multipart":
            continue
        filename = part.get_filename()
        if not filename:
            continue
        payload = cast(bytes, part.get_payload(decode=True) or b"")
        attachments.append(
            Attachment(
                filename=filename,
                data=payload,
                attachment_id=f"part-{len(attachments)}",
            )
        )
    return ParsedIntake(
        provider_message_id=message_id or f"imap-{abs(hash(raw)) & 0xFFFFFFFFFFFFFFFF:x}",
        sender_email=sender.strip().lower(),
        tenant_slug=tenant_slug,
        attachments=attachments,
    )
