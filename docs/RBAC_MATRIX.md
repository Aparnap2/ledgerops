# LedgerOps RBAC Matrix

_Purpose: who may do what, generated from the enforcing code
(`backend/application/policies/roles.py`) — the deny-by-default baseline.
Route-level gates are in [API_SPEC.md](API_SPEC.md); the permission names
below are the `Permission` enum values exactly as stored/returned._

## Roles × permissions

`●` = granted by `ROLE_PERMISSIONS`. Permissions are never trusted from
the JWT: role and `manager_can_approve` are re-resolved from the ACTIVE
membership on **every** tenant-scoped request
(`apps/api/auth/dependencies.py:get_tenant_context`); an unknown role
string resolves to no permissions (`coerce_role` → `None`).

| Permission | OWNER | ADMIN | OPERATIONS_MANAGER | SENIOR_ACCOUNTANT | BOOKKEEPER | CLIENT_COORDINATOR | CLIENT_USER | AUDITOR |
|---|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|
| `manage_firm` | ● | ● | | | | | | |
| `manage_users` | ● | ● | | | | | | |
| `manage_clients` | ● | ● | ● | | | | | |
| `upload_documents` | ● | ● | ● | ● | ● | ● | ● | |
| `review_documents` | ● | ● | ● | ● | ● | | | |
| `resolve_exceptions` | ● | ● | ● | ● | ● | | | |
| `approve_documents` | ● | ● | ◐ | ● | | | | |
| `export_documents` | ● | ● | ● | ● | | | | |
| `view_audit_log` | ● | ● | ● | ● | | | | ● |

- OWNER and ADMIN both receive the full set (`_ALL = frozenset(Permission)`),
  including `manage_firm`/`manage_users` — there is no OWNER-vs-ADMIN split
  in the matrix today. Member-role changes are additionally fenced in the
  members service (e.g. last-owner protection exists as
  `LAST_OWNER` — see `backend/application/services/members.py`).
- **◐ OPERATIONS_MANAGER approval flag:** `approve_documents` is granted
  only when that membership's `manager_can_approve` is true
  (`allowed_permissions(role, manager_can_approve=…)`; column on
  `memberships`, migration `0001`). Default false. The same flag feeds the
  document state-machine guard, so a manager without it cannot approve
  even via a direct service call.

## Resource-level narrowing on top of the matrix

The matrix grants are necessary, not sufficient. Verified narrowing:

| Rule | Where |
|---|---|
| **Assigned-only exceptions/tasks:** OWNER/ADMIN/OPERATIONS_MANAGER see and act on all; other reviewers see only own + unassigned (others' items → 404, existence not leaked) and may act only on their own. Unassigned exception is claimed by the resolver. Assignment changes require `MANAGE_USERS` | `apps/api/routes/exceptions.py` (`_visible_to`, `_assert_assigned_can_act`), `apps/api/routes/tasks.py` |
| **Client-role scoping (as implemented):** `CLIENT_COORDINATOR`/`CLIENT_USER` hold only `upload_documents`. In practice they are **denied outright (403)** on client reads, document reads/lists, review bundle, exceptions, tasks, checklists and follow-ups (those gates require `REVIEW_DOCUMENTS` or `MANAGE_CLIENTS`) — there is no per-client row filter, because `memberships` carries no client link. Upload resolves the client/period **in-tenant only**: a client user holding the upload permission can upload against any client of the tenant, not a scoped subset. Treat "own client only" as **not yet enforced** for uploads — a tracked limitation, see [SECURITY.md](SECURITY.md) | `apps/api/routes/clients.py:_require_client_read`, `documents.py:_require_document_read`, `backend/application/services/documents.py:_resolve_client` |
| **AUDITOR is read-only by construction:** only `view_audit_log`; every other gate 403s. Audit *search* is the dedicated endpoint; audit rows have no write API at all | `apps/api/routes/audit.py` (migration `0005` grants) |
| **Approval/execution guards:** bookkeeper (no `approve_documents`/`export_documents`) gets 403 at the service even though the route gate passes (`REVIEW_DOCUMENTS`); `APPROVE` also needs the expected extraction (`409 STALE_VERSION`) and no open HIGH/CRITICAL exceptions (`409 APPROVAL_BLOCKED`); export needs a live, un-superseded APPROVE snapshot (`403 APPROVAL_REQUIRED`) | `backend/domain/approvals/service.py`, `backend/application/use_cases/exports/service.py` |
| **Checklist/follow-up gates** reuse the same permissions (`MANAGE_CLIENTS` for templates/instantiation, `REVIEW_DOCUMENTS` for item/evidence work, `APPROVE_DOCUMENTS` for follow-up approve/send) | `apps/api/routes/checklists.py`, `followups.py` |
| **Metrics:** snapshot creation needs `MANAGE_FIRM` (= OWNER/ADMIN); reads need `REVIEW_DOCUMENTS` | `apps/api/routes/metrics.py` |

## Tests pinning this matrix

`tests/unit/test_rbac.py` (exhaustive role×permission assertions incl.
flag behaviour) and the security suite's privilege cases
(`tests/security/test_privilege_and_sessions.py`, cases 04–05) — see
[SECURITY.md](SECURITY.md) for the §12.4 coverage map.
