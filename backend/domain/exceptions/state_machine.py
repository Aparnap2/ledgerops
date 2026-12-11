"""Exception lifecycle state machine (spec §6.3, T-3.4).

Frozen transition table::

    OPEN -> IN_PROGRESS -> WAITING_FOR_CLIENT -> IN_PROGRESS -> RESOLVED
    OPEN -> DISMISSED
    RESOLVED -> OPEN          (reopen)
    DISMISSED -> OPEN         (reopen)

Pure domain logic: no database access. ``assert_transition`` encodes the
table; ``assert_transition_guard`` encodes the §6.3 business rules --
resolution (and dismissal) requires a note, and a CRITICAL exception can
never be dismissed. Reopening requires no note.
"""

from enum import StrEnum

from backend.infrastructure.errors import AppError

__all__ = [
    "TRANSITIONS",
    "ExceptionStatus",
    "assert_transition",
    "assert_transition_guard",
    "can_transition",
]


class ExceptionStatus(StrEnum):
    """Lifecycle states of a review exception (spec §6.3)."""

    OPEN = "OPEN"
    IN_PROGRESS = "IN_PROGRESS"
    WAITING_FOR_CLIENT = "WAITING_FOR_CLIENT"
    RESOLVED = "RESOLVED"
    DISMISSED = "DISMISSED"


TRANSITIONS: dict[ExceptionStatus, frozenset[ExceptionStatus]] = {
    ExceptionStatus.OPEN: frozenset({ExceptionStatus.IN_PROGRESS, ExceptionStatus.DISMISSED}),
    ExceptionStatus.IN_PROGRESS: frozenset(
        {ExceptionStatus.WAITING_FOR_CLIENT, ExceptionStatus.RESOLVED}
    ),
    ExceptionStatus.WAITING_FOR_CLIENT: frozenset({ExceptionStatus.IN_PROGRESS}),
    ExceptionStatus.RESOLVED: frozenset({ExceptionStatus.OPEN}),
    ExceptionStatus.DISMISSED: frozenset({ExceptionStatus.OPEN}),
}


def _coerce_status(value: ExceptionStatus | str) -> ExceptionStatus | None:
    """Return the status for ``value``, or ``None`` when it is unknown."""
    if isinstance(value, ExceptionStatus):
        return value
    try:
        return ExceptionStatus(str(value))
    except ValueError:
        return None


def can_transition(current: ExceptionStatus | str, target: ExceptionStatus | str) -> bool:
    """True exactly when the frozen table permits ``current -> target``."""
    current_status = _coerce_status(current)
    target_status = _coerce_status(target)
    if current_status is None or target_status is None:
        return False
    return target_status in TRANSITIONS[current_status]


def assert_transition(current: ExceptionStatus | str, target: ExceptionStatus | str) -> None:
    """Raise ``INVALID_TRANSITION`` (409) unless the frozen table allows the edge."""
    current_status = _coerce_status(current)
    target_status = _coerce_status(target)
    if (
        current_status is None
        or target_status is None
        or not can_transition(current_status, target_status)
    ):
        raise AppError(
            "INVALID_TRANSITION",
            f"Exception cannot move from {current!r} to {target!r}.",
            status_code=409,
        )


def assert_transition_guard(
    current: ExceptionStatus | str,
    target: ExceptionStatus | str,
    *,
    severity: str,
    note: str | None,
) -> None:
    """Business guards on top of the transition table (spec §6.3).

    * ``RESOLVED`` requires a non-empty note (422 otherwise).
    * ``DISMISSED`` requires a non-empty note (422 otherwise) and is
      forbidden outright for ``CRITICAL`` severity (409
      ``CRITICAL_DISMISS_FORBIDDEN``) -- critical exceptions cannot be
      silently dismissed.
    * Reopening (``RESOLVED``/``DISMISSED -> OPEN``) makes the note
      optional.
    """
    target_status = _coerce_status(target)
    if target_status is None:
        raise AppError(
            "INVALID_TRANSITION",
            f"Unknown target exception status {target!r}.",
            status_code=409,
        )
    has_note = note is not None and note.strip() != ""
    if target_status is ExceptionStatus.RESOLVED and not has_note:
        raise AppError(
            "VALIDATION_ERROR",
            "Resolving an exception requires a note.",
            status_code=422,
        )
    if target_status is ExceptionStatus.DISMISSED:
        if str(severity).upper() == "CRITICAL":
            raise AppError(
                "CRITICAL_DISMISS_FORBIDDEN",
                "A CRITICAL exception cannot be dismissed.",
                status_code=409,
            )
        if not has_note:
            raise AppError(
                "VALIDATION_ERROR",
                "Dismissing an exception requires a note.",
                status_code=422,
            )
    # Reopening (RESOLVED/DISMISSED -> OPEN) and every other target carry
    # no note guard; ``current`` is accepted for symmetry with
    # ``assert_transition`` and for the reopen rule above.


# Document-machine naming alias: assert_guard is the document module's name.
assert_guard = assert_transition_guard
