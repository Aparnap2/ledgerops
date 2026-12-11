"""Document state machine (spec S6.1): frozen table, matrix, human guards."""

import uuid

import pytest

from backend.application.policies import TenantRole
from backend.application.services import document_states as shim
from backend.domain.workflows.state_machine import (
    TRANSITIONS,
    DocumentStatus,
    TransitionContext,
    assert_guard,
    assert_transition,
    can_transition,
)
from backend.infrastructure.errors import AppError

pytestmark = pytest.mark.unit

# Frozen table from spec S6.1 plus the deliberate processing-failure edges
# RECEIVED/CLASSIFYING/VALIDATING -> FAILED. Hand-written here, never derived
# from TRANSITIONS, so a drift in the implementation fails this suite.
EXPECTED: dict[DocumentStatus, frozenset[DocumentStatus]] = {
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

ALL_PAIRS = [(current, target) for current in DocumentStatus for target in DocumentStatus]


def _ctx(
    *,
    actor_type: str = "USER",
    role: object = TenantRole.OWNER,
    manager_can_approve: bool = False,
) -> TransitionContext:
    return TransitionContext(
        actor_id=uuid.uuid4() if actor_type == "USER" else None,
        # Literal is checked by mypy callers; tests pass only USER/SYSTEM.
        actor_type=actor_type,  # type: ignore[arg-type]
        role=role,
        manager_can_approve=manager_can_approve,
    )


def test_status_enum_has_exactly_the_ten_spec_values() -> None:
    assert [status.value for status in DocumentStatus] == [
        "RECEIVED",
        "CLASSIFYING",
        "EXTRACTING",
        "VALIDATING",
        "REVIEW_REQUIRED",
        "APPROVED",
        "EXPORTED",
        "REJECTED",
        "FAILED",
        "ARCHIVED",
    ]


def test_transition_table_matches_the_frozen_spec() -> None:
    assert TRANSITIONS == EXPECTED
    assert set(TRANSITIONS) == set(DocumentStatus)


@pytest.mark.parametrize(("current", "target"), ALL_PAIRS)
def test_full_10x10_matrix(current: DocumentStatus, target: DocumentStatus) -> None:
    legal = target in EXPECTED[current]
    assert can_transition(current, target) is legal
    if legal:
        assert_transition(current, target)
    else:
        with pytest.raises(AppError) as excinfo:
            assert_transition(current, target)
        assert excinfo.value.code == "INVALID_TRANSITION"
        assert excinfo.value.status_code == 409


def test_legal_edge_count_is_eighteen() -> None:
    assert sum(len(targets) for targets in EXPECTED.values()) == 18


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (DocumentStatus.REVIEW_REQUIRED, DocumentStatus.EXPORTED),
        (DocumentStatus.VALIDATING, DocumentStatus.EXPORTED),
        (DocumentStatus.RECEIVED, DocumentStatus.EXPORTED),
        (DocumentStatus.RECEIVED, DocumentStatus.APPROVED),
    ],
)
def test_export_from_non_approved_is_an_illegal_transition(
    current: DocumentStatus, target: DocumentStatus
) -> None:
    assert not can_transition(current, target)
    with pytest.raises(AppError) as excinfo:
        assert_transition(current, target)
    assert excinfo.value.code == "INVALID_TRANSITION"
    assert excinfo.value.status_code == 409


def test_approval_by_bookkeeper_is_forbidden() -> None:
    with pytest.raises(AppError) as excinfo:
        assert_guard(
            DocumentStatus.REVIEW_REQUIRED,
            DocumentStatus.APPROVED,
            _ctx(role=TenantRole.BOOKKEEPER),
        )
    assert excinfo.value.code == "FORBIDDEN"
    assert excinfo.value.status_code == 403


def test_approval_by_manager_without_flag_is_forbidden() -> None:
    with pytest.raises(AppError) as excinfo:
        assert_guard(
            DocumentStatus.VALIDATING,
            DocumentStatus.APPROVED,
            _ctx(role=TenantRole.OPERATIONS_MANAGER),
        )
    assert excinfo.value.code == "FORBIDDEN"
    assert excinfo.value.status_code == 403


def test_approval_by_manager_with_flag_is_allowed() -> None:
    assert_guard(
        DocumentStatus.VALIDATING,
        DocumentStatus.APPROVED,
        _ctx(role=TenantRole.OPERATIONS_MANAGER, manager_can_approve=True),
    )


def test_approval_by_authorized_roles_is_allowed() -> None:
    for role in (TenantRole.SENIOR_ACCOUNTANT, TenantRole.OWNER, TenantRole.ADMIN):
        assert_guard(
            DocumentStatus.REVIEW_REQUIRED,
            DocumentStatus.APPROVED,
            _ctx(role=role),
        )


def test_system_actor_can_never_approve_or_export() -> None:
    system_owner = TransitionContext(
        actor_id=None,
        actor_type="SYSTEM",
        role=TenantRole.OWNER,
        manager_can_approve=True,
    )
    for current, target in (
        (DocumentStatus.REVIEW_REQUIRED, DocumentStatus.APPROVED),
        (DocumentStatus.VALIDATING, DocumentStatus.APPROVED),
        (DocumentStatus.APPROVED, DocumentStatus.EXPORTED),
    ):
        with pytest.raises(AppError) as excinfo:
            assert_guard(current, target, system_owner)
        assert excinfo.value.code == "FORBIDDEN"
        assert excinfo.value.status_code == 403


def test_export_by_approver_without_export_permission_is_forbidden() -> None:
    # Custom role string: unknown roles grant nothing, so even a caller
    # claiming an approver-like custom role cannot export without the
    # EXPORT_DOCUMENTS permission.
    with pytest.raises(AppError) as excinfo:
        assert_guard(
            DocumentStatus.APPROVED,
            DocumentStatus.EXPORTED,
            _ctx(role="APPROVER_WITHOUT_EXPORT"),
        )
    assert excinfo.value.code == "FORBIDDEN"
    assert excinfo.value.status_code == 403


def test_export_by_bookkeeper_is_forbidden() -> None:
    with pytest.raises(AppError) as excinfo:
        assert_guard(
            DocumentStatus.APPROVED,
            DocumentStatus.EXPORTED,
            _ctx(role=TenantRole.BOOKKEEPER),
        )
    assert excinfo.value.code == "FORBIDDEN"
    assert excinfo.value.status_code == 403


def test_export_by_authorized_user_is_allowed() -> None:
    assert_guard(
        DocumentStatus.APPROVED,
        DocumentStatus.EXPORTED,
        _ctx(role=TenantRole.SENIOR_ACCOUNTANT),
    )


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (DocumentStatus.RECEIVED, DocumentStatus.CLASSIFYING),
        (DocumentStatus.RECEIVED, DocumentStatus.FAILED),
        (DocumentStatus.CLASSIFYING, DocumentStatus.EXTRACTING),
        (DocumentStatus.VALIDATING, DocumentStatus.FAILED),
        (DocumentStatus.EXPORTED, DocumentStatus.ARCHIVED),
        (DocumentStatus.REJECTED, DocumentStatus.ARCHIVED),
    ],
)
def test_non_guarded_targets_have_no_human_guard(
    current: DocumentStatus, target: DocumentStatus
) -> None:
    # SYSTEM pipeline actors and low-privilege users alike pass these.
    assert_guard(current, target, _ctx(actor_type="SYSTEM", role=None))
    assert_guard(current, target, _ctx(role=TenantRole.BOOKKEEPER))
    assert_guard(current, target, _ctx(role="UNKNOWN_ROLE"))


def test_retry_by_system_actor_is_forbidden() -> None:
    # Spec §6.1: FAILED -> RECEIVED is an *authorized retry* — never a
    # pipeline transition, even for a SYSTEM actor carrying an OWNER role.
    with pytest.raises(AppError) as excinfo:
        assert_guard(
            DocumentStatus.FAILED,
            DocumentStatus.RECEIVED,
            _ctx(actor_type="SYSTEM", role=TenantRole.OWNER),
        )
    assert excinfo.value.code == "FORBIDDEN"
    assert excinfo.value.status_code == 403


def test_retry_by_unauthorized_user_is_forbidden() -> None:
    for role in (TenantRole.AUDITOR, "UNKNOWN_ROLE", None):
        with pytest.raises(AppError) as excinfo:
            assert_guard(
                DocumentStatus.FAILED,
                DocumentStatus.RECEIVED,
                _ctx(role=role),
            )
        assert excinfo.value.code == "FORBIDDEN"
        assert excinfo.value.status_code == 403


def test_retry_by_upload_authorized_user_is_allowed() -> None:
    for role in (
        TenantRole.BOOKKEEPER,
        TenantRole.OWNER,
        TenantRole.ADMIN,
        TenantRole.OPERATIONS_MANAGER,
        TenantRole.SENIOR_ACCOUNTANT,
        TenantRole.CLIENT_USER,
    ):
        assert_guard(
            DocumentStatus.FAILED,
            DocumentStatus.RECEIVED,
            _ctx(role=role),
        )


def test_transition_context_defaults_manager_flag_off() -> None:
    ctx = TransitionContext(actor_id=None, actor_type="SYSTEM", role=None)
    assert ctx.manager_can_approve is False


def test_shim_reexports_the_domain_objects() -> None:
    assert shim.DocumentStatus is DocumentStatus
    assert shim.TRANSITIONS is TRANSITIONS
    assert shim.can_transition is can_transition
    assert shim.assert_transition is assert_transition
    shim.assert_transition(DocumentStatus.FAILED, DocumentStatus.RECEIVED)


def test_unknown_role_string_gets_no_approval_or_export() -> None:
    for target in (DocumentStatus.APPROVED, DocumentStatus.EXPORTED):
        current = (
            DocumentStatus.REVIEW_REQUIRED
            if target is DocumentStatus.APPROVED
            else DocumentStatus.APPROVED
        )
        with pytest.raises(AppError) as excinfo:
            assert_guard(current, target, _ctx(role="NOT_A_ROLE"))
        assert excinfo.value.code == "FORBIDDEN"
