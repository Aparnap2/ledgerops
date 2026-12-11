"""Backwards-compatible shim for the document state machine.

The canonical implementation lives in backend.domain.workflows.state_machine
(spec §6.1); existing imports from this module keep working unchanged.
"""

from backend.domain.workflows.state_machine import (
    RETRY_PERMISSION,
    TRANSITIONS,
    DocumentStatus,
    TransitionContext,
    assert_guard,
    assert_transition,
    can_transition,
)

__all__ = [
    "RETRY_PERMISSION",
    "TRANSITIONS",
    "DocumentStatus",
    "TransitionContext",
    "assert_guard",
    "assert_transition",
    "can_transition",
]
