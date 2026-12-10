"""Document lifecycle state machine.

Single source of truth for legal status transitions. The reprocess reset
(FAILED -> RECEIVED) is the only transition that targets RECEIVED besides
initial creation; everything else follows the intake pipeline forward.
"""

from enum import StrEnum

from backend.infrastructure.errors import AppError


class DocumentStatus(StrEnum):
    RECEIVED = "RECEIVED"
    CLASSIFYING = "CLASSIFYING"
    EXTRACTING = "EXTRACTING"
    VALIDATING = "VALIDATING"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    APPROVED = "APPROVED"
    EXPORTED = "EXPORTED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    ARCHIVED = "ARCHIVED"


TRANSITIONS: dict[DocumentStatus, frozenset[DocumentStatus]] = {
    DocumentStatus.RECEIVED: frozenset({DocumentStatus.CLASSIFYING, DocumentStatus.FAILED}),
    DocumentStatus.CLASSIFYING: frozenset(
        {DocumentStatus.EXTRACTING, DocumentStatus.REVIEW_REQUIRED, DocumentStatus.FAILED}
    ),
    DocumentStatus.EXTRACTING: frozenset(
        {DocumentStatus.VALIDATING, DocumentStatus.REVIEW_REQUIRED, DocumentStatus.FAILED}
    ),
    DocumentStatus.VALIDATING: frozenset(
        {
            DocumentStatus.REVIEW_REQUIRED,
            DocumentStatus.APPROVED,
            DocumentStatus.FAILED,
        }
    ),
    DocumentStatus.REVIEW_REQUIRED: frozenset(
        {DocumentStatus.APPROVED, DocumentStatus.REJECTED, DocumentStatus.FAILED}
    ),
    DocumentStatus.APPROVED: frozenset({DocumentStatus.EXPORTED, DocumentStatus.ARCHIVED}),
    DocumentStatus.EXPORTED: frozenset({DocumentStatus.ARCHIVED}),
    DocumentStatus.REJECTED: frozenset({DocumentStatus.ARCHIVED}),
    DocumentStatus.FAILED: frozenset({DocumentStatus.RECEIVED, DocumentStatus.ARCHIVED}),
    DocumentStatus.ARCHIVED: frozenset(),
}


def can_transition(current: DocumentStatus, target: DocumentStatus) -> bool:
    return target in TRANSITIONS[current]


def assert_transition(current: DocumentStatus, target: DocumentStatus) -> None:
    if not can_transition(current, target):
        raise AppError(
            "INVALID_TRANSITION",
            f"Document cannot move from {current.value} to {target.value}.",
            status_code=409,
        )
