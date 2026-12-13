"""Tenant work-task endpoints (T-3.5, spec section 6.4).

There is no task service module: these routes own the small inline
persistence helper below (status transitions via the domain state machine,
membership/link validation, audit events in the caller's transaction).
Reads are RLS-scoped inline queries, mirroring the clients/documents
patterns.
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.auth.dependencies import CurrentTenant, DbSession, TenantContext, require
from apps.api.idempotency import claim, store
from apps.api.schemas.common import Page
from apps.api.schemas.exceptions import TaskCreateRequest, TaskOut, TaskPatchRequest
from backend.application.pagination import clamp_limit, decode_cursor, encode_cursor
from backend.application.policies import Permission, TenantRole
from backend.application.services import audit
from backend.domain.exceptions.state_machine import (
    TaskStatus,
    assert_task_transition,
    assert_task_transition_guard,
)
from backend.infrastructure.errors import AppError

router = APIRouter(prefix="/api/tasks", tags=["tasks"])

ManageUsersTasks = Annotated[TenantContext, Depends(require(Permission.MANAGE_USERS))]

_MANAGER_ROLES = frozenset({TenantRole.OWNER, TenantRole.ADMIN, TenantRole.OPERATIONS_MANAGER})

TASK_COLUMNS = (
    "id, title, description, status, assignee_id, document_id, exception_id, "
    "due_at, created_by, cancelled_reason, created_at, updated_at"
)


def _require_task_read(context: TenantContext) -> None:
    """Firm-side review access: the same rule as exceptions/documents reads."""
    if not context.allows(Permission.REVIEW_DOCUMENTS):
        raise AppError("FORBIDDEN", "Your role cannot view tasks.", status_code=403)


def _is_manager(context: TenantContext) -> bool:
    return context.role in _MANAGER_ROLES


def _id_str(value: Any) -> str | None:
    return str(value) if value is not None else None


async def _load_task(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    task_id: uuid.UUID,
    for_update: bool = False,
) -> dict[str, Any]:
    suffix = " FOR UPDATE" if for_update else ""
    row = (
        (
            await session.execute(
                text(
                    f"SELECT {TASK_COLUMNS} FROM tasks "  # noqa: S608
                    f"WHERE tenant_id = :t AND id = :task{suffix}"
                ),
                {"t": str(tenant_id), "task": str(task_id)},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise AppError("NOT_FOUND", "Task not found.", status_code=404)
    return dict(row)


async def _assert_active_member(
    session: AsyncSession, *, tenant_id: uuid.UUID, assignee_id: uuid.UUID
) -> None:
    member = (
        await session.execute(
            text(
                "SELECT id FROM memberships WHERE tenant_id = :t AND user_id = :u "
                "AND status = 'ACTIVE'"
            ),
            {"t": str(tenant_id), "u": str(assignee_id)},
        )
    ).first()
    if member is None:
        raise AppError(
            "ASSIGNEE_NOT_MEMBER",
            "Assignee is not an active member of this tenant.",
            status_code=422,
        )


async def _assert_exists(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    table: str,
    row_id: uuid.UUID,
    kind: str,
) -> None:
    # ``table`` is a hard-coded literal at every call site below.
    row = (
        await session.execute(
            text(f"SELECT id FROM {table} WHERE tenant_id = :t AND id = :id"),  # noqa: S608
            {"t": str(tenant_id), "id": str(row_id)},
        )
    ).first()
    if row is None:
        raise AppError("NOT_FOUND", f"{kind} not found.", status_code=404)


@router.post("", response_model=TaskOut, status_code=status.HTTP_201_CREATED)
async def create_task(
    payload: TaskCreateRequest,
    request: Request,
    session: DbSession,
    context: ManageUsersTasks,
) -> TaskOut | JSONResponse:
    replay = await claim(
        request,
        session,
        tenant_id=context.tenant_id,
        operation="task.create",
        payload=payload.model_dump(mode="json"),
    )
    if replay is not None:
        return JSONResponse(status_code=replay.status_code, content=replay.body)

    if payload.assignee_id is not None:
        await _assert_active_member(
            session, tenant_id=context.tenant_id, assignee_id=payload.assignee_id
        )
    if payload.document_id is not None:
        await _assert_exists(
            session,
            tenant_id=context.tenant_id,
            table="documents",
            row_id=payload.document_id,
            kind="Document",
        )
    if payload.exception_id is not None:
        await _assert_exists(
            session,
            tenant_id=context.tenant_id,
            table="exceptions",
            row_id=payload.exception_id,
            kind="Exception",
        )

    row = (
        (
            await session.execute(
                text(
                    f"INSERT INTO tasks "  # noqa: S608
                    f"(tenant_id, title, description, status, assignee_id, document_id, "
                    f" exception_id, due_at, created_by) "
                    f"VALUES (:t, :title, :description, 'TODO', :assignee, :document, "
                    f" :exception, :due_at, :created_by) RETURNING {TASK_COLUMNS}"
                ),
                {
                    "t": str(context.tenant_id),
                    "title": payload.title,
                    "description": payload.description,
                    "assignee": _id_str(payload.assignee_id),
                    "document": _id_str(payload.document_id),
                    "exception": _id_str(payload.exception_id),
                    "due_at": payload.due_at,
                    "created_by": str(context.user_id),
                },
            )
        )
        .mappings()
        .one()
    )
    record = dict(row)

    await audit.record(
        session,
        tenant_id=context.tenant_id,
        actor_type="USER",
        actor_id=context.user_id,
        action="task.created",
        resource_type="task",
        resource_id=record["id"],
        after={
            "title": record["title"],
            "status": record["status"],
            "assignee_id": _id_str(record["assignee_id"]),
            "document_id": _id_str(record["document_id"]),
            "exception_id": _id_str(record["exception_id"]),
        },
    )

    out = TaskOut.model_validate(record)
    await store(
        request,
        session,
        tenant_id=context.tenant_id,
        operation="task.create",
        status_code=status.HTTP_201_CREATED,
        body=out.model_dump(mode="json"),
    )
    return out


@router.get("", response_model=Page[TaskOut])
async def list_tasks(
    session: DbSession,
    context: CurrentTenant,
    limit: int = Query(default=25, ge=1, le=100),
    cursor: str | None = Query(default=None),
    status: str | None = Query(default=None),
    assignee_id: str | None = Query(default=None),
    document_id: uuid.UUID | None = Query(default=None),
    exception_id: uuid.UUID | None = Query(default=None),
) -> Page[TaskOut]:
    _require_task_read(context)
    if status is not None:
        try:
            TaskStatus(status)
        except ValueError as exc:
            raise AppError(
                "VALIDATION_ERROR", f"Unknown task status: {status}", status_code=422
            ) from exc

    size = clamp_limit(limit)
    sql = f"SELECT {TASK_COLUMNS} FROM tasks WHERE tenant_id = :t"  # noqa: S608
    params: dict[str, Any] = {"t": str(context.tenant_id), "limit": size + 1}
    if not _is_manager(context):
        # Same read policy as exceptions: non-managers see own + unassigned.
        sql += " AND (assignee_id IS NULL OR assignee_id = :actor)"
        params["actor"] = str(context.user_id)
    if status is not None:
        sql += " AND status = :status"
        params["status"] = status
    if document_id is not None:
        sql += " AND document_id = :document_id"
        params["document_id"] = str(document_id)
    if exception_id is not None:
        sql += " AND exception_id = :exception_id"
        params["exception_id"] = str(exception_id)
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
    return Page[TaskOut](
        items=[TaskOut.model_validate(dict(row)) for row in page],
        next_cursor=next_cursor,
    )


@router.get("/{task_id}", response_model=TaskOut)
async def get_task(task_id: uuid.UUID, session: DbSession, context: CurrentTenant) -> TaskOut:
    _require_task_read(context)
    record = await _load_task(session, tenant_id=context.tenant_id, task_id=task_id)
    if not _is_manager(context):
        assignee = record.get("assignee_id")
        if assignee is not None and uuid.UUID(str(assignee)) != context.user_id:
            raise AppError("NOT_FOUND", "Task not found.", status_code=404)
    return TaskOut.model_validate(record)


@router.patch("/{task_id}", response_model=TaskOut)
async def patch_task(
    task_id: uuid.UUID,
    payload: TaskPatchRequest,
    session: DbSession,
    context: CurrentTenant,
) -> TaskOut:
    _require_task_read(context)
    current = await _load_task(
        session, tenant_id=context.tenant_id, task_id=task_id, for_update=True
    )
    if not _is_manager(context):
        # Same read policy as GET detail — applies even to an empty PATCH,
        # so mutation endpoints can never leak another user's task.
        assignee = current.get("assignee_id")
        if assignee is not None and uuid.UUID(str(assignee)) != context.user_id:
            raise AppError("NOT_FOUND", "Task not found.", status_code=404)

    fields = payload.model_fields_set
    new_assignee_id = payload.assignee_id
    target_status = payload.status
    cancel_reason = payload.cancelled_reason
    wants_assign = "assignee_id" in fields and new_assignee_id is not None
    wants_status = "status" in fields and target_status is not None
    edit_fields = fields & {"title", "description", "due_at"}
    # A null title cannot be persisted (title is NOT NULL); treat it as unset.
    if payload.title is None:
        edit_fields.discard("title")
    wants_edits = bool(edit_fields)

    is_manager = _is_manager(context)
    current_assignee = current["assignee_id"]
    is_assignee = (
        current_assignee is not None and uuid.UUID(str(current_assignee)) == context.user_id
    )

    if wants_assign and not context.allows(Permission.MANAGE_USERS):
        raise AppError(
            "FORBIDDEN",
            "Your role does not allow assigning tasks.",
            status_code=403,
        )
    if wants_edits and not (is_assignee or is_manager):
        raise AppError(
            "FORBIDDEN",
            "Only the assignee or a manager may edit this task.",
            status_code=403,
        )
    if wants_status and target_status is not None:
        # Assigned-only rule for non-managers, as on exceptions: an
        # unassigned task may be claimed by moving its status.
        if current_assignee is not None and not is_assignee and not is_manager:
            raise AppError(
                "FORBIDDEN",
                "This task is assigned to another user.",
                status_code=403,
            )
        assert_task_transition(str(current["status"]), target_status)
        assert_task_transition_guard(
            str(current["status"]),
            target_status,
            cancelled_reason=cancel_reason,
        )
    if wants_assign and new_assignee_id is not None:
        await _assert_active_member(
            session, tenant_id=context.tenant_id, assignee_id=new_assignee_id
        )

    cancelling = wants_status and target_status is TaskStatus.CANCELLED
    # The guard above has already rejected a missing/blank reason when
    # cancelling, so this is a non-empty string exactly when cancelling.
    cancelled_reason_text = (
        cancel_reason.strip() if cancelling and cancel_reason is not None else None
    )

    assignments: list[str] = []
    params: dict[str, Any] = {"t": str(context.tenant_id), "task": str(task_id)}
    if "title" in edit_fields:
        assignments.append("title = :title")
        params["title"] = payload.title
    if "description" in edit_fields:
        assignments.append("description = :description")
        params["description"] = payload.description
    if "due_at" in edit_fields:
        assignments.append("due_at = :due_at")
        params["due_at"] = payload.due_at
    if wants_assign:
        assignments.append("assignee_id = :assignee")
        params["assignee"] = _id_str(new_assignee_id)
    if wants_status and target_status is not None:
        assignments.append("status = :status")
        params["status"] = target_status.value
        if cancelling and cancelled_reason_text is not None:
            # Only persisted when cancelling; ignored for every other target.
            assignments.append("cancelled_reason = :cancelled_reason")
            params["cancelled_reason"] = cancelled_reason_text

    if not assignments:
        return TaskOut.model_validate(current)

    assignments.append("updated_at = now()")
    row = (
        (
            await session.execute(
                text(
                    f"UPDATE tasks SET {', '.join(assignments)} "  # noqa: S608
                    f"WHERE tenant_id = :t AND id = :task RETURNING {TASK_COLUMNS}"
                ),
                params,
            )
        )
        .mappings()
        .one()
    )
    record = dict(row)

    if wants_assign and _id_str(current_assignee) != _id_str(new_assignee_id):
        await audit.record(
            session,
            tenant_id=context.tenant_id,
            actor_type="USER",
            actor_id=context.user_id,
            action="task.assigned",
            resource_type="task",
            resource_id=task_id,
            before={"assignee_id": _id_str(current_assignee)},
            after={"assignee_id": _id_str(new_assignee_id)},
        )
    if wants_edits:
        await audit.record(
            session,
            tenant_id=context.tenant_id,
            actor_type="USER",
            actor_id=context.user_id,
            action="task.updated",
            resource_type="task",
            resource_id=task_id,
            before={name: current[name] for name in sorted(edit_fields)},
            after={name: record[name] for name in sorted(edit_fields)},
        )
    if wants_status and target_status is not None:
        after_status: dict[str, Any] = {"status": target_status.value}
        if cancelling and cancelled_reason_text is not None:
            after_status["cancelled_reason"] = cancelled_reason_text
        await audit.record(
            session,
            tenant_id=context.tenant_id,
            actor_type="USER",
            actor_id=context.user_id,
            action="task.status_changed",
            resource_type="task",
            resource_id=task_id,
            before={"status": current["status"]},
            after=after_status,
        )
    return TaskOut.model_validate(record)
