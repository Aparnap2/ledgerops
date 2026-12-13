"""Gmail API HTTP client (worker-side, synchronous).

Talks to a configurable base URL: Mockoon locally (Gate B), the real
Gmail API later behind OAuth (post-Gate B). Errors map to typed
ProviderError subclasses so retry/DLQ handling can distinguish 429/5xx.
"""

import base64
import binascii
from datetime import UTC, datetime
from typing import Any

import httpx

from backend.domain.integrations.events import (
    HistoryPage,
    ProviderAttachmentRef,
    ProviderError,
    ProviderMessage,
    ProviderRateLimited,
    ProviderUnavailable,
)


def _decode_b64url(data: str) -> bytes:
    padded = data + "=" * (-len(data) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode())
    except (binascii.Error, ValueError) as exc:
        raise ProviderError(f"invalid base64url payload: {exc}") from exc


class GmailClient:
    def __init__(
        self,
        base_url: str,
        *,
        access_token: str | None = None,
        timeout: float = 10.0,
        http: httpx.Client | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._access_token = access_token
        self._http = http or httpx.Client(timeout=timeout)

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        headers = dict(kwargs.pop("headers", {}) or {})
        if self._access_token:
            headers["Authorization"] = f"Bearer {self._access_token}"
        try:
            response = self._http.request(method, f"{self._base}{path}", headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(f"Gmail request failed: {exc}") from exc
        if response.status_code == 429:
            raise ProviderRateLimited(f"Gmail rate limited: {path}", status=429)
        if response.status_code >= 500:
            raise ProviderUnavailable(
                f"Gmail server error {response.status_code}: {path}", status=response.status_code
            )
        if response.status_code >= 400:
            raise ProviderError(
                f"Gmail request failed {response.status_code}: {path}",
                status=response.status_code,
            )
        return response.json()

    def get_message(self, message_id: str) -> ProviderMessage:
        payload = self._request("GET", f"/gmail/v1/users/me/messages/{message_id}")
        headers = {
            str(h.get("name", "")).lower(): str(h.get("value", ""))
            for h in (payload.get("payload") or {}).get("headers", [])
        }
        from_value = headers.get("from", "")
        sender = (
            from_value.rsplit("<", 1)[-1].rstrip(">").strip().lower()
            if "<" in from_value
            else from_value.strip().lower()
        )
        attachments: list[ProviderAttachmentRef] = []
        for part in (payload.get("payload") or {}).get("parts", []):
            filename = part.get("filename")
            if not filename:
                continue
            body = part.get("body") or {}
            attachments.append(
                ProviderAttachmentRef(
                    attachment_id=str(body.get("attachmentId", "")),
                    filename=str(filename),
                    mime_type=part.get("mimeType"),
                )
            )
        return ProviderMessage(
            provider_message_id=str(payload.get("id", message_id)),
            sender_email=sender or None,
            subject=headers.get("subject"),
            attachments=attachments,
        )

    def get_attachment(self, message_id: str, attachment_id: str) -> bytes:
        payload = self._request(
            "GET",
            f"/gmail/v1/users/me/messages/{message_id}/attachments/{attachment_id}",
        )
        return _decode_b64url(str(payload.get("data", "")))

    def list_history(self, cursor: str | None) -> HistoryPage:
        params = {"startHistoryId": cursor} if cursor else {}
        payload = self._request("GET", "/gmail/v1/users/me/history", params=params)
        message_ids: list[str] = []
        for entry in payload.get("history", []):
            for message in entry.get("messages", []):
                mid = str(message.get("id", ""))
                if mid and mid not in message_ids:
                    message_ids.append(mid)
        next_cursor = payload.get("historyId")
        return HistoryPage(
            message_ids=message_ids,
            next_cursor=str(next_cursor) if next_cursor else cursor,
        )

    def watch(self, external_mailbox_id: str) -> datetime:
        payload = self._request(
            "POST",
            "/gmail/v1/users/me/watch",
            json={"labelIds": ["INBOX"], "topicName": external_mailbox_id},
        )
        expiration_ms = int(payload.get("expiration", 0))
        return datetime.fromtimestamp(expiration_ms / 1000, tz=UTC)


class GmailAdapter:
    """ProviderAdapter implementation over GmailClient."""

    def __init__(self, client: GmailClient) -> None:
        self._client = client

    def fetch_message(self, provider_message_id: str) -> ProviderMessage:
        return self._client.get_message(provider_message_id)

    def fetch_attachment(self, provider_message_id: str, attachment_id: str) -> bytes:
        return self._client.get_attachment(provider_message_id, attachment_id)

    def list_history_since(self, cursor: str | None) -> HistoryPage:
        return self._client.list_history(cursor)

    def renew_subscription(self, external_mailbox_id: str) -> datetime:
        return self._client.watch(external_mailbox_id)


def gmail_adapter(base_url: str, *, access_token: str | None = None) -> GmailAdapter:
    return GmailAdapter(GmailClient(base_url, access_token=access_token))
