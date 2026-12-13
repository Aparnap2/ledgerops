"""Review-exception endpoints (tenant-scoped, T-3.5).

Mutations delegate to ``backend.application.services.exceptions`` so the
domain state machine, its guards, membership checks and audit events stay
single-sourced; reads are inline RLS-scoped queries. ``assign_exception``
and ``transition_exception`` commit independently, so a combined patch (or
resolving an unassigned exception, which assigns the actor first) is a
sequence of separately audited steps.
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.auth.dependencies import CurrentTenant, DbSession, TenantContext, require
from apps.api.schemas.common import Page
from apps.api.schemas.exceptions import (
    DismissRequest,
    ExceptionDetailOut,
    ExceptionOut,
    ExceptionPatchRequest,
    ReopenRequest,
    ResolveRequest,
)
from backend.application.pagination import clamp_limit, decode_cursor, encode_cursor
from backend.application.policies import Permission, TenantRole
from backend.application.services.exceptions import (
    EXCEPTION_COLUMNS,
    assign_exception,
    transition_exception,
)
from backend.domain.exceptions.state_machine import ExceptionStatus
from backend.infrastructure.database.session import set_tenant_context, set_user_context
from backend.infrastructure.errors import AppError

router = APIRouter(prefix="/api/exceptions", tags=["exceptions"])

ResolveExceptions = Annotated[TenantContext, Depends(require(Permission.RESOLVE_EXCEPTIONS))]

_MANAGER_ROLES = frozenset({TenantRole.OWNER, TenantRole.ADMIN, TenantRole.OPERATIONS_MANAGER})
_SEVERITIES = frozenset({"LOW", "MEDIUM", "HIGH", "CRITICAL"})


def _require_exception_read(context: TenantContext) -> None:
    """Firm-side review access: the same rule as document reads."""
    if not context.allows(Permission.REVIEW_DOCUMENTS):
        raise AppError("FORBIDDEN", "Your role cannot view exceptions.", status_code=403)


def _is_manager(context: TenantContext) -> bool:
    return context.role in _MANAGER_ROLES


def _visible_to(context: TenantContext, record: dict[str, Any]) -> bool:
    """Read visibility: managers see all; others see own + unassigned work.

    The exceptions inbox is a claimable work queue, so unassigned items are
    visible to every reviewer; items assigned to someone else are hidden
    from non-managers (detail answers 404, never leaking existence).
    """
    if _is_manager(context):
        return True
    assignee = record.get("assignee_id")
    return assignee is None or uuid.UUID(str(assignee)) == context.user_id


def _assert_can_read(context: TenantContext, record: dict[str, Any]) -> None:
    if not _visible_to(context, record):
        raise AppError("NOT_FOUND", "Exception not found.", status_code=404)


async def _load_exception(
    session: AsyncSession, *, tenant_id: uuid.UUID, exception_id: uuid.UUID
) -> dict[str, Any]:
    row = (
        (
            await session.execute(
                text(
                    f"SELECT {EXCEPTION_COLUMNS} FROM exceptions "  # noqa: S608
                    "WHERE tenant_id = :t AND id = :exc"
                ),
                {"t": str(tenant_id), "exc": str(exception_id)},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise AppError("NOT_FOUND", "Exception not found.", status_code=404)
    return dict(row)


def _assert_assigned_can_act(context: TenantContext, record: dict[str, Any]) -> None:
    """Assigned-only rule: a non-manager may only act on their own exceptions."""
    assignee = record["assignee_id"]
    if assignee is None:
        return
    if uuid.UUID(str(assignee)) != context.user_id and not _is_manager(context):
        raise AppError(
            "FORBIDDEN",
            "This exception is assigned to another user.",
            status_code=403,
        )


async def _assign_actor_if_unassigned(
    session: AsyncSession,
    *,
    context: TenantContext,
    exception_id: uuid.UUID,
    record: dict[str, Any],
) -> dict[str, Any]:
    """Claim an unassigned exception for the actor (separately audited step)."""
    if record["assignee_id"] is not None:
        return record
    return await assign_exception(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        exception_id=exception_id,
        assignee_id=context.user_id,
    )


async def _load_checked_exception(
    session: AsyncSession, *, context: TenantContext, exception_id: uuid.UUID
) -> dict[str, Any]:
    record = await _load_exception(session, tenant_id=context.tenant_id, exception_id=exception_id)
    _assert_assigned_can_act(context, record)
    return record


async def _restore_context(session: AsyncSession, context: TenantContext) -> None:
    """Re-apply tenant/user context after a service-layer commit.

    ``set_config(..., true)`` is transaction-local, and the exception
    service commits after every step, so the next transaction on this
    session starts with no tenant context and RLS would hide every row.
    """
    await set_user_context(session, context.user_id)
    await set_tenant_context(session, context.tenant_id)


@router.get("", response_model=Page[ExceptionOut])
async def list_exceptions(
    session: DbSession,
    context: CurrentTenant,
    limit: int = Query(default=25, ge=1, le=100),
    cursor: str | None = Query(default=None),
    status: str | None = Query(default=None),
    severity: str | None = Query(default=None),
    assignee_id: str | None = Query(default=None),
    document_id: uuid.UUID | None = Query(default=None),
) -> Page[ExceptionOut]:
    _require_exception_read(context)
    if status is not None:
        try:
            ExceptionStatus(status)
        except ValueError as exc:
            raise AppError(
                "VALIDATION_ERROR", f"Unknown exception status: {status}", status_code=422
            ) from exc
    if severity is not None and severity not in _SEVERITIES:
        raise AppError(
            "VALIDATION_ERROR", f"Unknown exception severity: {severity}", status_code=422
        )

    size = clamp_limit(limit)
    sql = f"SELECT {EXCEPTION_COLUMNS} FROM exceptions WHERE tenant_id = :t"  # noqa: S608
    params: dict[str, Any] = {"t": str(context.tenant_id), "limit": size + 1}
    if not _is_manager(context):
        sql += " AND (assignee_id IS NULL OR assignee_id = :actor)"
        params["actor"] = str(context.user_id)
    if status is not None:
        sql += " AND status = :status"
        params["status"] = status
    if severity is not None:
        sql += " AND severity = :severity"
        params["severity"] = severity
    if document_id is not None:
        sql += " AND document_id = :document_id"
        params["document_id"] = str(document_id)
    if assignee_id is not None:
        if assignee_id == "me":
            sql += " AND assignee_id = :assignee"
            params["assignee"] = str(context.user_id)
        elif assignee_id == "unassigned":
            sql += " AND assignee_id IS NULL"
        else:
            try:
                parsed = uuid.UUID(assignee_id)
            except ValueError as exc:
                raise AppError(
                    "VALIDATION_ERROR",
                    "assignee_id must be a UUID, 'me', or 'unassigned'.",
                    status_code=422,
                ) from exc
            sql += " AND assignee_id = :assignee"
            params["assignee"] = str(parsed)
    if cursor:
        cursor_at, cursor_id = decode_cursor(cursor)
        sql += " AND (created_at, id) < (:cursor_at, :cursor_id)"
        params["cursor_at"] = cursor_at
        params["cursor_id"] = str(cursor_id)
    sql += " ORDER BY created_at DESC, id DESC LIMIT :limit"

    rows = (await session.execute(text(sql), params)).mappings().all()
    has_more = len(rows) > size
    page = rows[:size]
    next_cursor = (
        encode_cursor(page[-1]["created_at"], page[-1]["id"]) if has_more and page else None
    )
    return Page[ExceptionOut](
        items=[ExceptionOut.model_validate(dict(row)) for row in page],
        next_cursor=next_cursor,
    )


@router.get("/{exception_id}", response_model=ExceptionDetailOut)
async def get_exception(
    exception_id: uuid.UUID, session: DbSession, context: CurrentTenant
) -> ExceptionDetailOut:
    _require_exception_read(context)
    record = await _load_exception(session, tenant_id=context.tenant_id, exception_id=exception_id)
    _assert_can_read(context, record)
    rows = (
        (
            await session.execute(
                text(
                    "SELECT actor_type, actor_id, action, before_data, after_data, created_at "
                    "FROM audit_events WHERE tenant_id = :t AND resource_id = :rid "
                    "ORDER BY created_at, id"
                ),
                {"t": str(context.tenant_id), "rid": str(exception_id)},
            )
        )
        .mappings()
        .all()
    )
    detail = dict(record)
    detail["audit_trail"] = [dict(row) for row in rows]
    return ExceptionDetailOut.model_validate(detail)


@router.patch("/{exception_id}", response_model=ExceptionOut)
async def patch_exception(
    exception_id: uuid.UUID,
    payload: ExceptionPatchRequest,
    session: DbSession,
    context: CurrentTenant,
) -> ExceptionOut:
    fields = payload.model_fields_set
    new_assignee_id = payload.assignee_id
    target_status = payload.status
    wants_assign = "assignee_id" in fields and new_assignee_id is not None
    wants_status = "status" in fields and target_status is not None

    if wants_assign and not context.allows(Permission.MANAGE_USERS):
        raise AppError(
            "FORBIDDEN",
            "Your role does not allow assigning exceptions.",
            status_code=403,
        )
    if wants_status and not context.allows(Permission.RESOLVE_EXCEPTIONS):
        raise AppError(
            "FORBIDDEN",
            "Your role does not allow changing exception status.",
            status_code=403,
        )

    # Read visibility applies to every PATCH (even empty/null-field ones):
    # another user's assigned exception answers 404 here exactly as on GET.
    record: dict[str, Any] = await _load_exception(
        session, tenant_id=context.tenant_id, exception_id=exception_id
    )
    _assert_can_read(context, record)
    if wants_status or wants_assign:
        # Assigned-only authorization for mutations, before anything lands.
        _assert_assigned_can_act(context, record)
    if wants_assign and new_assignee_id is not None:
        record = await assign_exception(
            session,
            tenant_id=context.tenant_id,
            actor_id=context.user_id,
            exception_id=exception_id,
            assignee_id=new_assignee_id,
        )
        await _restore_context(session, context)
    if wants_status and target_status is not None:
        record = await transition_exception(
            session,
            tenant_id=context.tenant_id,
            actor_id=context.user_id,
            exception_id=exception_id,
            target=target_status,
            note=payload.resolution_note,
        )
    return ExceptionOut.model_validate(record)


@router.post("/{exception_id}/resolve", response_model=ExceptionOut)
async def resolve_exception(
    exception_id: uuid.UUID,
    payload: ResolveRequest,
    session: DbSession,
    context: ResolveExceptions,
) -> ExceptionOut:
    record = await _load_checked_exception(session, context=context, exception_id=exception_id)
    record = await _assign_actor_if_unassigned(
        session, context=context, exception_id=exception_id, record=record
    )
    await _restore_context(session, context)
    # RESOLVED is only reachable from IN_PROGRESS, and the resolve action
    # is the claim itself: walk the legal OPEN/WAITING -> IN_PROGRESS edge
    # first so resolving works from those states too.
    startable = (ExceptionStatus.OPEN.value, ExceptionStatus.WAITING_FOR_CLIENT.value)
    if str(record["status"]) in startable:
        record = await transition_exception(
            session,
            tenant_id=context.tenant_id,
            actor_id=context.user_id,
            exception_id=exception_id,
            target=ExceptionStatus.IN_PROGRESS,
        )
        await _restore_context(session, context)
    record = await transition_exception(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        exception_id=exception_id,
        target=ExceptionStatus.RESOLVED,
        note=payload.note,
    )
    return ExceptionOut.model_validate(record)


@router.post("/{exception_id}/dismiss", response_model=ExceptionOut)
async def dismiss_exception(
    exception_id: uuid.UUID,
    payload: DismissRequest,
    session: DbSession,
    context: ResolveExceptions,
) -> ExceptionOut:
    record = await _load_checked_exception(session, context=context, exception_id=exception_id)
    if str(record["severity"]) == "CRITICAL":
        # Reject before claiming assignment: a failed dismiss must leave
        # assignee and audit trail untouched.
        raise AppError(
            "CRITICAL_DISMISS_FORBIDDEN",
            "A CRITICAL exception cannot be dismissed.",
            status_code=409,
        )
    record = await _assign_actor_if_unassigned(
        session, context=context, exception_id=exception_id, record=record
    )
    await _restore_context(session, context)
    record = await transition_exception(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        exception_id=exception_id,
        target=ExceptionStatus.DISMISSED,
        note=payload.note,
    )
    return ExceptionOut.model_validate(record)


@router.post("/{exception_id}/reopen", response_model=ExceptionOut)
async def reopen_exception(
    exception_id: uuid.UUID,
    payload: ReopenRequest,
    session: DbSession,
    context: ResolveExceptions,
) -> ExceptionOut:
    await _load_checked_exception(session, context=context, exception_id=exception_id)
    record = await transition_exception(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        exception_id=exception_id,
        target=ExceptionStatus.OPEN,
        note=payload.note,
    )
    return ExceptionOut.model_validate(record)
