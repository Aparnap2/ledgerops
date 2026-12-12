"""Workflow domain: the document lifecycle state machine (spec §6.1)."""

from backend.domain.workflows.state_machine import (
    TRANSITIONS,
    DocumentStatus,
    TransitionContext,
    assert_guard,
    assert_transition,
    can_transition,
)

__all__ = [
    "TRANSITIONS",
    "DocumentStatus",
    "TransitionContext",
    "assert_guard",
    "assert_transition",
    "can_transition",
]
