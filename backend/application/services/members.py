"""Membership operations: invite, list, role/status changes.

Two invariants protect the firm from being locked out:

* only an OWNER may grant the OWNER role, and
* the last active OWNER can never be demoted or revoked.

Both are checked inside the same transaction as the write, so two concurrent
demotions cannot both slip through.
"""

import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy import text

from backend.application.policies import TenantRole
from backend.application.services import audit
from backend.infrastructure.errors import AppError

MEMBER_COLUMNS = (
    "m.id AS membership_id, m.user_id, m.role, m.status, m.manager_can_approve, "
    "m.created_at, u.email, u.full_name"
)


def _member_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "membership_id": row["membership_id"],
        "user_id": row["user_id"],
        "email": row["email"],
        "full_name": row["full_name"],
        "role": row["role"],
        "status": row["status"],
        "manager_can_approve": row["manager_can_approve"],
        "created_at": row["created_at"],
    }


async def list_members(session: object, *, tenant_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    f"SELECT {MEMBER_COLUMNS} "  # noqa: S608 - constant column list
                    f"FROM memberships m JOIN users u ON u.id = m.user_id "
                    f"WHERE m.tenant_id = :tenant_id "
                    f"ORDER BY m.created_at, m.user_id"
                ),
                {"tenant_id": str(tenant_id)},
            )
        )
        .mappings()
        .all()
    )
    return [_member_dict(row) for row in rows]


async def invite(
    session: object,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    email: str,
    full_name: str,
    role: TenantRole,
) -> dict[str, Any]:
    user_id = (
        await session.execute(  # type: ignore[attr-defined]
            text("SELECT app_invite_user(:email, :full_name)"),
            {"email": email, "full_name": full_name},
        )
    ).scalar_one()

    existing = (
        await session.execute(  # type: ignore[attr-defined]
            text("SELECT id FROM memberships WHERE tenant_id = :tenant_id AND user_id = :user_id"),
            {"tenant_id": str(tenant_id), "user_id": str(user_id)},
        )
    ).first()
    if existing is not None:
        raise AppError(
            "MEMBERSHIP_EXISTS",
            "That user is already a member of this firm.",
            status_code=409,
        )

    # An invited user has no password yet; membership starts in INVITED.
    row = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    "INSERT INTO memberships (tenant_id, user_id, role, status) "
                    "VALUES (:tenant_id, :user_id, :role, 'INVITED') "
                    "RETURNING id, user_id, role, status"
                ),
                {"tenant_id": str(tenant_id), "user_id": str(user_id), "role": role.value},
            )
        )
        .mappings()
        .one()
    )

    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="membership.invited",
        resource_type="membership",
        resource_id=row["id"],
        after={
            "user_id": str(user_id),
            "email": email,
            "role": role.value,
            "status": "INVITED",
        },
    )
    return {
        "membership_id": row["id"],
        "user_id": row["user_id"],
        "role": row["role"],
        "status": row["status"],
    }


async def _load_membership(
    session: object, *, tenant_id: uuid.UUID, user_id: uuid.UUID
) -> dict[str, Any]:
    row = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    f"SELECT {MEMBER_COLUMNS} "  # noqa: S608 - constant column list
                    f"FROM memberships m JOIN users u ON u.id = m.user_id "
                    f"WHERE m.tenant_id = :tenant_id AND m.user_id = :user_id"
                ),
                {"tenant_id": str(tenant_id), "user_id": str(user_id)},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise AppError("NOT_FOUND", "Membership not found.", status_code=404)
    return _member_dict(row)


async def _active_owner_count(
    session: object, *, tenant_id: uuid.UUID, exclude_user_id: uuid.UUID | None = None
) -> int:
    sql = (
        "SELECT count(*) FROM memberships "
        "WHERE tenant_id = :tenant_id AND role = 'OWNER' AND status = 'ACTIVE'"
    )
    params: dict[str, Any] = {"tenant_id": str(tenant_id)}
    if exclude_user_id is not None:
        sql += " AND user_id <> :exclude"
        params["exclude"] = str(exclude_user_id)
    return int((await session.execute(text(sql), params)).scalar_one())  # type: ignore[attr-defined]


async def update_membership(
    session: object,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    actor_role: TenantRole,
    target_user_id: uuid.UUID,
    changes: Mapping[str, Any],
) -> dict[str, Any]:
    current = await _load_membership(session, tenant_id=tenant_id, user_id=target_user_id)

    new_role = changes.get("role", current["role"])
    new_status = changes.get("status", current["status"])

    if new_role == TenantRole.OWNER and actor_role is not TenantRole.OWNER:
        raise AppError("FORBIDDEN", "Only an owner can grant the owner role.", status_code=403)

    loses_owner = current["role"] == "OWNER" and (
        new_role != TenantRole.OWNER or new_status != "ACTIVE"
    )
    if (
        loses_owner
        and await _active_owner_count(session, tenant_id=tenant_id, exclude_user_id=target_user_id)
        == 0
    ):
        raise AppError(
            "LAST_OWNER",
            "The last active owner cannot be demoted or revoked.",
            status_code=409,
        )

    assignments: list[str] = []
    params: dict[str, Any] = {
        "tenant_id": str(tenant_id),
        "user_id": str(target_user_id),
    }
    if "role" in changes:
        assignments.append("role = :role")
        params["role"] = changes["role"].value
    if "status" in changes:
        assignments.append("status = :status")
        params["status"] = changes["status"]
    if "manager_can_approve" in changes:
        assignments.append("manager_can_approve = :manager_can_approve")
        params["manager_can_approve"] = changes["manager_can_approve"]

    if not assignments:
        return current

    await session.execute(  # type: ignore[attr-defined]
        text(
            f"UPDATE memberships SET {', '.join(assignments)} "  # noqa: S608 - whitelisted fields
            f"WHERE tenant_id = :tenant_id AND user_id = :user_id"
        ),
        params,
    )
    updated = await _load_membership(session, tenant_id=tenant_id, user_id=target_user_id)

    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="membership.updated",
        resource_type="membership",
        resource_id=updated["membership_id"],
        before=current,
        after=updated,
    )
    return _member_dict(updated)
