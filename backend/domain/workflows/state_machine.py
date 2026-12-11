"""Document lifecycle state machine (spec §6.1).

Frozen transition table: the edges of the spec §6.1 diagram verbatim, plus
deliberate processing-failure edges RECEIVED -> FAILED, CLASSIFYING -> FAILED
and VALIDATING -> FAILED (the diagram only draws EXTRACTING -> FAILED and
REVIEW_REQUIRED -> FAILED). A pipeline stage that crashes before producing a
result must be able to land in FAILED without inventing an intermediate
state; those three edges are the documented extension.

Pure domain logic: no database access. Guards (who may approve/export) are
authorization rules expressed over TransitionContext, not state rules, so
they live here but are asserted separately from assert_transition.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal
from uuid import UUID

from backend.application.policies.roles import Permission, has_permission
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
    DocumentStatus.EXTRACTING: frozenset({DocumentStatus.VALIDATING, DocumentStatus.FAILED}),
    DocumentStatus.VALIDATING: frozenset(
        {DocumentStatus.REVIEW_REQUIRED, DocumentStatus.APPROVED, DocumentStatus.FAILED}
    ),
    DocumentStatus.REVIEW_REQUIRED: frozenset(
        {DocumentStatus.APPROVED, DocumentStatus.REJECTED, DocumentStatus.FAILED}
    ),
    DocumentStatus.APPROVED: frozenset({DocumentStatus.EXPORTED, DocumentStatus.REVIEW_REQUIRED}),
    DocumentStatus.EXPORTED: frozenset({DocumentStatus.ARCHIVED}),
    DocumentStatus.REJECTED: frozenset({DocumentStatus.ARCHIVED}),
    DocumentStatus.FAILED: frozenset({DocumentStatus.RECEIVED}),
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


@dataclass(frozen=True)
class TransitionContext:
    """Who is asking for a transition. Role is re-checked by assert_guard."""

    actor_id: UUID | None
    actor_type: Literal["USER", "SYSTEM"]
    role: object
    manager_can_approve: bool = False


def assert_guard(current: DocumentStatus, target: DocumentStatus, ctx: TransitionContext) -> None:
    """Human-only guards for APPROVED and EXPORTED; no guard elsewhere.

    Approval is a human accounting decision (spec §6.1: "Only authorized
    humans can approve"), so a SYSTEM actor is denied even with a privileged
    role attached. Export is likewise restricted to an authorized human; the
    transition table already restricts its source to APPROVED. Every other
    target is pipeline/automation work and carries no guard here — SYSTEM
    transitions therefore skip human guards except through these two targets.
    """
    if target is DocumentStatus.APPROVED and (
        ctx.actor_type != "USER"
        or not has_permission(
            ctx.role,
            Permission.APPROVE_DOCUMENTS,
            manager_can_approve=ctx.manager_can_approve,
        )
    ):
        raise AppError(
            "FORBIDDEN",
            "Only an authorized user can approve a document.",
            status_code=403,
        )
    elif target is DocumentStatus.EXPORTED and (
        ctx.actor_type != "USER" or not has_permission(ctx.role, Permission.EXPORT_DOCUMENTS)
    ):
        raise AppError(
            "FORBIDDEN",
            "Only an authorized user can export a document.",
            status_code=403,
        )
