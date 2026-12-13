"""Review exceptions: persistence models and the §6.3 state machine."""

from backend.domain.exceptions.models import DocumentException, ExceptionRecord, ValidationRun
from backend.domain.exceptions.state_machine import (
    TRANSITIONS,
    ExceptionStatus,
    assert_transition,
    assert_transition_guard,
    can_transition,
)

__all__ = [
    "TRANSITIONS",
    "DocumentException",
    "ExceptionRecord",
    "ExceptionStatus",
    "ValidationRun",
    "assert_transition",
    "assert_transition_guard",
    "can_transition",
]
