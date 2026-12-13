import pytest

from backend.application.policies import (
    Permission,
    TenantRole,
    allowed_permissions,
    coerce_role,
    has_permission,
)

pytestmark = pytest.mark.unit

FULL = frozenset(Permission)


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        (TenantRole.OWNER, FULL),
        (TenantRole.ADMIN, FULL),
        (
            TenantRole.OPERATIONS_MANAGER,
            frozenset(
                {
                    Permission.MANAGE_CLIENTS,
                    Permission.UPLOAD_DOCUMENTS,
                    Permission.REVIEW_DOCUMENTS,
                    Permission.RESOLVE_EXCEPTIONS,
                    Permission.EXPORT_DOCUMENTS,
                    Permission.VIEW_AUDIT_LOG,
                }
            ),
        ),
        (
            TenantRole.SENIOR_ACCOUNTANT,
            frozenset(
                {
                    Permission.UPLOAD_DOCUMENTS,
                    Permission.REVIEW_DOCUMENTS,
                    Permission.RESOLVE_EXCEPTIONS,
                    Permission.APPROVE_DOCUMENTS,
                    Permission.EXPORT_DOCUMENTS,
                    Permission.VIEW_AUDIT_LOG,
                }
            ),
        ),
        (
            TenantRole.BOOKKEEPER,
            frozenset(
                {
                    Permission.UPLOAD_DOCUMENTS,
                    Permission.REVIEW_DOCUMENTS,
                    Permission.RESOLVE_EXCEPTIONS,
                }
            ),
        ),
        (TenantRole.CLIENT_COORDINATOR, frozenset({Permission.UPLOAD_DOCUMENTS})),
        (TenantRole.CLIENT_USER, frozenset({Permission.UPLOAD_DOCUMENTS})),
        (TenantRole.AUDITOR, frozenset({Permission.VIEW_AUDIT_LOG})),
    ],
)
def test_role_matrix_matches_the_specification(
    role: TenantRole, expected: frozenset[Permission]
) -> None:
    assert allowed_permissions(role) == expected


def test_bookkeeper_cannot_approve_or_export() -> None:
    assert not has_permission(TenantRole.BOOKKEEPER, Permission.APPROVE_DOCUMENTS)
    assert not has_permission(TenantRole.BOOKKEEPER, Permission.EXPORT_DOCUMENTS)
    assert not has_permission(TenantRole.BOOKKEEPER, Permission.MANAGE_USERS)
    assert not has_permission(TenantRole.BOOKKEEPER, Permission.MANAGE_FIRM)


def test_client_user_cannot_review_or_export() -> None:
    for permission in (
        Permission.REVIEW_DOCUMENTS,
        Permission.EXPORT_DOCUMENTS,
        Permission.APPROVE_DOCUMENTS,
        Permission.MANAGE_CLIENTS,
    ):
        assert not has_permission(TenantRole.CLIENT_USER, permission)


def test_manager_approval_is_configurable_per_membership() -> None:
    assert not has_permission(TenantRole.OPERATIONS_MANAGER, Permission.APPROVE_DOCUMENTS)
    assert has_permission(
        TenantRole.OPERATIONS_MANAGER,
        Permission.APPROVE_DOCUMENTS,
        manager_can_approve=True,
    )


def test_manager_flag_does_not_grant_approval_to_other_roles() -> None:
    assert not has_permission(
        TenantRole.BOOKKEEPER, Permission.APPROVE_DOCUMENTS, manager_can_approve=True
    )
    assert not has_permission(
        TenantRole.CLIENT_USER, Permission.APPROVE_DOCUMENTS, manager_can_approve=True
    )


def test_unknown_or_malformed_roles_get_nothing() -> None:
    for value in ("owner", "SUPERUSER", "", None, 7):
        assert coerce_role(value) is None
        assert allowed_permissions(value) == frozenset()
        assert not any(has_permission(value, permission) for permission in Permission)


def test_auditor_is_read_only() -> None:
    granted = allowed_permissions(TenantRole.AUDITOR)
    assert granted == frozenset({Permission.VIEW_AUDIT_LOG})
    assert Permission.APPROVE_DOCUMENTS not in granted
    assert Permission.UPLOAD_DOCUMENTS not in granted
