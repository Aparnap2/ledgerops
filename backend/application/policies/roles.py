"""Tenant roles and the permissions each one grants.

The matrix is the deny-by-default baseline from spec §13.1. Cells the spec
marks "Limited" or "Assigned" are enforced by resource-level checks in later
milestones; here they grant nothing extra, which fails closed.
"""

from enum import StrEnum


class TenantRole(StrEnum):
    OWNER = "OWNER"
    ADMIN = "ADMIN"
    OPERATIONS_MANAGER = "OPERATIONS_MANAGER"
    SENIOR_ACCOUNTANT = "SENIOR_ACCOUNTANT"
    BOOKKEEPER = "BOOKKEEPER"
    CLIENT_COORDINATOR = "CLIENT_COORDINATOR"
    CLIENT_USER = "CLIENT_USER"
    AUDITOR = "AUDITOR"


class Permission(StrEnum):
    MANAGE_FIRM = "manage_firm"
    MANAGE_USERS = "manage_users"
    MANAGE_CLIENTS = "manage_clients"
    UPLOAD_DOCUMENTS = "upload_documents"
    REVIEW_DOCUMENTS = "review_documents"
    RESOLVE_EXCEPTIONS = "resolve_exceptions"
    APPROVE_DOCUMENTS = "approve_documents"
    EXPORT_DOCUMENTS = "export_documents"
    VIEW_AUDIT_LOG = "view_audit_log"


_ALL = frozenset(Permission)

ROLE_PERMISSIONS: dict[TenantRole, frozenset[Permission]] = {
    TenantRole.OWNER: _ALL,
    TenantRole.ADMIN: _ALL,
    # Approve is tenant-configurable for this role; see has_permission().
    TenantRole.OPERATIONS_MANAGER: frozenset(
        {
            Permission.MANAGE_CLIENTS,
            Permission.UPLOAD_DOCUMENTS,
            Permission.REVIEW_DOCUMENTS,
            Permission.RESOLVE_EXCEPTIONS,
            Permission.EXPORT_DOCUMENTS,
            Permission.VIEW_AUDIT_LOG,
        }
    ),
    TenantRole.SENIOR_ACCOUNTANT: frozenset(
        {
            Permission.UPLOAD_DOCUMENTS,
            Permission.REVIEW_DOCUMENTS,
            Permission.RESOLVE_EXCEPTIONS,
            Permission.APPROVE_DOCUMENTS,
            Permission.EXPORT_DOCUMENTS,
            Permission.VIEW_AUDIT_LOG,
        }
    ),
    TenantRole.BOOKKEEPER: frozenset(
        {
            Permission.UPLOAD_DOCUMENTS,
            Permission.REVIEW_DOCUMENTS,
            Permission.RESOLVE_EXCEPTIONS,
        }
    ),
    # Client-side accounts act only on their own client; scope is checked per
    # resource once documents exist.
    TenantRole.CLIENT_COORDINATOR: frozenset({Permission.UPLOAD_DOCUMENTS}),
    TenantRole.CLIENT_USER: frozenset({Permission.UPLOAD_DOCUMENTS}),
    TenantRole.AUDITOR: frozenset({Permission.VIEW_AUDIT_LOG}),
}


def coerce_role(value: object) -> TenantRole | None:
    """Parse a role string. Unknown values are rejected, never defaulted."""
    if not isinstance(value, str):
        return None
    try:
        return TenantRole(value)
    except ValueError:
        return None


def allowed_permissions(
    role: object, *, manager_can_approve: bool = False
) -> frozenset[Permission]:
    parsed = coerce_role(role)
    if parsed is None:
        return frozenset()

    granted = ROLE_PERMISSIONS[parsed]
    # Spec §13.1 marks manager approval as configurable. The flag lives on the
    # membership, so a firm can enable approval per manager.
    if parsed is TenantRole.OPERATIONS_MANAGER and manager_can_approve:
        return granted | {Permission.APPROVE_DOCUMENTS}
    return granted


def has_permission(
    role: object,
    permission: Permission,
    *,
    manager_can_approve: bool = False,
) -> bool:
    return permission in allowed_permissions(role, manager_can_approve=manager_can_approve)
