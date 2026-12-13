"""Email adapter seam for follow-up sends (T-4.7, SOP-007).

The service depends on the :class:`EmailAdapter` protocol, never on a
concrete transport. The only implementation today is
:class:`StubEmailAdapter`, which "sends" nothing: it returns a
deterministic provider message id so the draft -> approve -> send ->
delivery -> response -> close lifecycle can be exercised end to end
without a mail provider. A real provider adapter replaces the stub
behind the same protocol; the follow-up row (subject/body verbatim,
as supplied by the user) is handed over unchanged.

The stub can be told to fail (``fail=True``) so tests can drive the
``SEND_FAILED`` path. Its provider message id is deterministic per
send attempt: the service passes ``send_attempt`` (derived from the
follow-up's prior SENT/SEND_FAILED events) in the follow-up mapping,
so the first attempt yields exactly ``stub-{followup_id}`` and later
attempts ``stub-{followup_id}-{attempt}`` — never colliding with the
partial unique index on ``follow_up_events.provider_message_id``.
"""

from collections.abc import Mapping
from typing import Any, Protocol


class StubEmailAdapterError(RuntimeError):
    """Raised by the stub adapter when it is configured to fail."""


class EmailAdapter(Protocol):
    """Transport seam: hand one follow-up to a provider, return its id."""

    def send(self, *, follow_up: Mapping[str, Any]) -> str:
        """Send ``follow_up`` and return the provider message id."""
        ...


class StubEmailAdapter:
    """Deterministic no-op email stub (see module docstring)."""

    def __init__(self, *, fail: bool = False) -> None:
        """Store the failure switch; ``fail=True`` makes :meth:`send` raise."""
        self.fail = fail

    def send(self, *, follow_up: Mapping[str, Any]) -> str:
        """Return the deterministic provider message id for this attempt.

        ``follow_up`` carries ``id`` and, from the service, the 1-based
        ``send_attempt`` count derived from prior send events.
        """
        if self.fail:
            raise StubEmailAdapterError("stub email adapter configured to fail")
        follow_up_id = str(follow_up["id"])
        attempt = follow_up.get("send_attempt", 1)
        attempt_number = attempt if isinstance(attempt, int) else 1
        if attempt_number <= 1:
            return f"stub-{follow_up_id}"
        return f"stub-{follow_up_id}-{attempt_number}"
