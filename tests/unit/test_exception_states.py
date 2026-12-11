"""Exception state machine (spec §6.3): frozen table, matrix, note guards."""

import pytest

from backend.domain.exceptions.state_machine import (
    TRANSITIONS,
    ExceptionStatus,
    assert_transition,
    assert_transition_guard,
    can_transition,
)
from backend.infrastructure.errors import AppError

pytestmark = pytest.mark.unit

# Frozen table from spec §6.3. Hand-written here, never derived from
# TRANSITIONS, so a drift in the implementation fails this suite.
EXPECTED: dict[ExceptionStatus, frozenset[ExceptionStatus]] = {
    ExceptionStatus.OPEN: frozenset({ExceptionStatus.IN_PROGRESS, ExceptionStatus.DISMISSED}),
    ExceptionStatus.IN_PROGRESS: frozenset(
        {ExceptionStatus.WAITING_FOR_CLIENT, ExceptionStatus.RESOLVED}
    ),
    ExceptionStatus.WAITING_FOR_CLIENT: frozenset({ExceptionStatus.IN_PROGRESS}),
    ExceptionStatus.RESOLVED: frozenset({ExceptionStatus.OPEN}),
    ExceptionStatus.DISMISSED: frozenset({ExceptionStatus.OPEN}),
}

ALL_PAIRS = [(current, target) for current in ExceptionStatus for target in ExceptionStatus]


def test_status_enum_has_exactly_the_five_spec_values() -> None:
    assert [status.value for status in ExceptionStatus] == [
        "OPEN",
        "IN_PROGRESS",
        "WAITING_FOR_CLIENT",
        "RESOLVED",
        "DISMISSED",
    ]


def test_transition_table_matches_the_frozen_spec() -> None:
    assert TRANSITIONS == EXPECTED
    assert set(TRANSITIONS) == set(ExceptionStatus)


def test_legal_edge_count_is_seven() -> None:
    assert sum(len(targets) for targets in EXPECTED.values()) == 7


@pytest.mark.parametrize(("current", "target"), ALL_PAIRS)
def test_full_5x5_matrix(current: ExceptionStatus, target: ExceptionStatus) -> None:
    legal = target in EXPECTED[current]
    assert can_transition(current, target) is legal
    # The string form of a status is accepted interchangeably.
    assert can_transition(current.value, target.value) is legal
    if legal:
        assert_transition(current, target)
    else:
        with pytest.raises(AppError) as excinfo:
            assert_transition(current, target)
        assert excinfo.value.code == "INVALID_TRANSITION"
        assert excinfo.value.status_code == 409


@pytest.mark.parametrize(("current", "target"), ALL_PAIRS)
def test_guard_alone_never_rejects_legal_edges_with_a_note(
    current: ExceptionStatus, target: ExceptionStatus
) -> None:
    # With a note present and non-critical severity the guard itself only
    # ever objects to dismissing CRITICAL exceptions, never to the edge.
    if target in EXPECTED[current]:
        assert_transition_guard(current, target, severity="HIGH", note="because")


def test_unknown_target_is_an_invalid_transition() -> None:
    assert not can_transition(ExceptionStatus.OPEN, "BOGUS")
    assert not can_transition("BOGUS", ExceptionStatus.OPEN)
    with pytest.raises(AppError) as excinfo:
        assert_transition(ExceptionStatus.OPEN, "BOGUS")
    assert excinfo.value.code == "INVALID_TRANSITION"
    assert excinfo.value.status_code == 409
    with pytest.raises(AppError) as guard_info:
        assert_transition_guard(ExceptionStatus.OPEN, "BOGUS", severity="LOW", note="x")
    assert guard_info.value.code == "INVALID_TRANSITION"
    assert guard_info.value.status_code == 409


@pytest.mark.parametrize("note", [None, "", "   "])
def test_resolve_without_note_is_422(note: str | None) -> None:
    with pytest.raises(AppError) as excinfo:
        assert_transition_guard(
            ExceptionStatus.IN_PROGRESS,
            ExceptionStatus.RESOLVED,
            severity="LOW",
            note=note,
        )
    assert excinfo.value.code == "VALIDATION_ERROR"
    assert excinfo.value.status_code == 422


def test_resolve_with_note_is_allowed() -> None:
    assert_transition_guard(
        ExceptionStatus.IN_PROGRESS,
        ExceptionStatus.RESOLVED,
        severity="CRITICAL",
        note="corrected invoice received",
    )


@pytest.mark.parametrize("note", [None, "", "   "])
def test_dismiss_without_note_is_422(note: str | None) -> None:
    with pytest.raises(AppError) as excinfo:
        assert_transition_guard(
            ExceptionStatus.OPEN,
            ExceptionStatus.DISMISSED,
            severity="MEDIUM",
            note=note,
        )
    assert excinfo.value.code == "VALIDATION_ERROR"
    assert excinfo.value.status_code == 422


def test_critical_dismiss_is_forbidden_even_with_a_note() -> None:
    with pytest.raises(AppError) as excinfo:
        assert_transition_guard(
            ExceptionStatus.OPEN,
            ExceptionStatus.DISMISSED,
            severity="CRITICAL",
            note="not our problem",
        )
    assert excinfo.value.code == "CRITICAL_DISMISS_FORBIDDEN"
    assert excinfo.value.status_code == 409


@pytest.mark.parametrize("severity", ["LOW", "MEDIUM", "HIGH"])
def test_non_critical_dismiss_with_note_is_allowed(severity: str) -> None:
    assert_transition_guard(
        ExceptionStatus.OPEN,
        ExceptionStatus.DISMISSED,
        severity=severity,
        note="duplicate of another exception",
    )


@pytest.mark.parametrize(
    "current",
    [ExceptionStatus.RESOLVED, ExceptionStatus.DISMISSED],
)
@pytest.mark.parametrize("note", [None, "", "reopening because unresolved"])
def test_reopen_is_allowed_with_optional_note(current: ExceptionStatus, note: str | None) -> None:
    assert_transition(current, ExceptionStatus.OPEN)
    assert_transition_guard(current, ExceptionStatus.OPEN, severity="CRITICAL", note=note)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (ExceptionStatus.OPEN, ExceptionStatus.IN_PROGRESS),
        (ExceptionStatus.IN_PROGRESS, ExceptionStatus.WAITING_FOR_CLIENT),
        (ExceptionStatus.WAITING_FOR_CLIENT, ExceptionStatus.IN_PROGRESS),
    ],
)
def test_working_edges_need_no_note(current: ExceptionStatus, target: ExceptionStatus) -> None:
    assert_transition_guard(current, target, severity="CRITICAL", note=None)
