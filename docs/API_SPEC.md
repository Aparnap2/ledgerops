# LedgerOps API Specification

_Purpose: the human-readable endpoint catalogue — auth per router,
pagination, and the error envelope. The **normative** contract is the
generated OpenAPI: `uv run python -m scripts.export_openapi` writes
`apps/web/lib/api/openapi.json` (52 paths at last export, verified against
the committed file) and `pnpm -C apps/web gen:api` regenerates
`apps/web/lib/api/schema.d.ts` (`scripts/export_openapi.py`,
`apps/web/package.json`). If this page and the generated schema disagree,
the schema wins and this page is stale._

## Conventions

- **Base:** routers under `/api/*` plus `/health`, `/ready` (`apps/api/main.py`;
  OpenAPI served at `/api/openapi.json`, docs at `/api/docs`).
  `GET /metrics` exists (Prometheus) but is `include_in_schema=False` and
  unauthenticated — ingress restriction is pending (see [SECURITY.md](SECURITY.md)).
- **Auth transport:** httpOnly cookies (`lo_access`, `lo_refresh` scoped to
  `/api/auth`) or `Authorization: Bearer …` for the access token
  (`apps/api/auth/dependencies.py:_token_from`). No tokens in response bodies.
- **Tenant/permission resolution (every tenant route):** the access token
  is decoded, then the session is verified live in DB
  (`assert_session_active`), the ACTIVE membership is re-resolved, and only
  then is `app.tenant_id` set transaction-locally. Role claims in the JWT
  are **never** authoritative. Missing tenant selection → `400
  TENANT_REQUIRED`; inactive membership → `403 MEMBERSHIP_INACTIVE`.
- **Cross-tenant/cross-client ids answer 404** (existence is not leaked),
  except client-role denial on client reads, which answers 403 (below).
- **Idempotency:** mutating endpoints that accept `Idempotency-Key` claim
  `(tenant, operation, key)` before work and replay the stored response;
  same key + different body → `409 IDEMPOTENCY_KEY_REUSED`, concurrent
  duplicate → `409 IDEMPOTENCY_IN_PROGRESS` (`apps/api/idempotency.py`,
  `backend/domain/idempotency/models.py`). Exports have their own
  `(tenant, idempotency_key)` uniqueness and their route **requires** a
  non-empty key (`apps/api/routes/exports.py`). Header absent = no-op on
  the generic helper and on document upload (the service claims only when
  a key is present); when a claim is made, a blank key → `400
  IDEMPOTENCY_KEY_REQUIRED`, >255 chars → `400 IDEMPOTENCY_KEY_TOO_LONG`
  (`backend/application/services/idempotency.py`). Claim TTL is 24 h.
- **Unsafe methods** need an absent or allow-listed `Origin`
  (`apps/api/middleware/csrf.py`, allow-list = `WEB_ORIGIN`).

## Pagination

List endpoints returning `Page[T]` (`apps/api/schemas/common.py`):
`{items: [...], next_cursor: string|null}`. Cursor is keyset over
`(created_at DESC, id DESC)`, opaque base64url of `created_at|id`
(`backend/application/pagination.py`); `limit` defaults to 25 and is
clamped to `[1, 100]` (`clamp_limit`). Invalid cursor → `400
INVALID_CURSOR`. A few lists return plain arrays instead: members,
document versions, tenant summaries (`GET /api/auth/tenants`).

## Error envelope

Every error (handlers in `apps/api/errors.py`):

```json
{"error": {"code": "…", "message": "…", "request_id": "…", "details": {}}}
```

`details` is `{}` unless the error carries data (e.g. FastAPI validation
errors under `details.errors`). Status→code mapping for bare HTTP errors:
400 `BAD_REQUEST`, 401 `UNAUTHORIZED`, 403 `FORBIDDEN`, 404 `NOT_FOUND`,
405 `METHOD_NOT_ALLOWED`, 409 `CONFLICT`, 413 `PAYLOAD_TOO_LARGE`,
422 `VALIDATION_ERROR`, 429 `RATE_LIMITED`, fallback `HTTP_ERROR`;
unhandled exceptions → `500 INTERNAL_ERROR` (message only, no internals).
Domain `AppError` codes keep their own stable names, e.g.
`INVALID_TRANSITION` (409), `UNAUTHENTICATED`/`INVALID_TOKEN`/
`SESSION_REVOKED` (401), `FORBIDDEN` (403), `NOT_FOUND` (404),
`STALE_VERSION` (409), `APPROVAL_BLOCKED` (409), `APPROVAL_REQUIRED` (403),
`CRITICAL_DISMISS_FORBIDDEN` (409), `MIME_MISMATCH`/`EMPTY_FILE` (422),
`FILE_TOO_LARGE` (413), `ORIGIN_NOT_ALLOWED` (403), `EMAIL_SEND_FAILED`
(502). The full set is defined at the raise sites; the OpenAPI schema is
normative for shapes.

## Endpoint catalogue by router

Permission names are from `backend/application/policies/roles.py`; the
role×permission matrix is in [RBAC_MATRIX.md](RBAC_MATRIX.md). "Tenant"
means any authenticated tenant context (session + membership re-resolved);
a permission column adds that gate on top.

| Router (`apps/api/routes/`) | Endpoints | Auth / permission |
|---|---|---|
| ops (`main.py`) | `GET /health`, `GET /ready` (DB+Redis probes, 503 when down) | public |
| auth (`auth.py`) | `POST /login`, `POST /refresh`, `POST /logout`, `GET /me`, `GET /tenants`, `POST /tenant`, `GET /tenant` | public for login/refresh (credential/refresh-cookie); access-token + live-session check for the rest; tenant selection re-resolves membership server-side |
| clients (`clients.py`, `/api/clients`) | `POST`, `GET`, `GET/{id}`, `PATCH/{id}`, `DELETE/{id}`, `POST/{id}/periods`, `GET/{id}/periods` | writes: `MANAGE_CLIENTS`; reads: `MANAGE_CLIENTS` **or** `REVIEW_DOCUMENTS` (client-side roles get 403 — see RBAC notes) |
| members (`members.py`, `/api/members`) | `GET`, `POST /invite`, `PATCH/{user_id}`, `DELETE/{user_id}` (revoke) | `MANAGE_USERS` (OWNER/ADMIN only in current matrix) |
| documents (`documents.py`, corrections, approvals, review, exports) | `POST /api/documents` (multipart upload, 201) | `UPLOAD_DOCUMENTS` |
| | `POST /api/documents/{id}/reprocess` (201) | `UPLOAD_DOCUMENTS` (also the domain retry guard) |
| | `GET /api/documents`, `GET /{id}`, `GET /{id}/versions`, `GET /{id}/download` (307 presigned 60 s on S3, stream locally) | tenant + (`REVIEW_DOCUMENTS` or `MANAGE_CLIENTS`) |
| | `GET /api/documents/{id}/review-bundle` | `REVIEW_DOCUMENTS` |
| | `POST /api/documents/{id}/corrections` | `REVIEW_DOCUMENTS` |
| | `POST /api/documents/{id}/approvals` (APPROVE/REJECT/RETURN) | route: document-read gate; service: `APPROVE_DOCUMENTS` (+ manager flag), expected-extraction check → `409 STALE_VERSION` |
| | `POST /api/documents/{id}/exports`, `GET /api/exports/{id}` (+`/download`) | create: `EXPORT_DOCUMENTS`; read/download: `REVIEW_DOCUMENTS` |
| exceptions (`exceptions.py`, `/api/exceptions`) | `GET`, `GET/{id}`, `PATCH/{id}`, `POST /{id}/resolve|dismiss|reopen` | reads: `REVIEW_DOCUMENTS` + visibility (managers see all; others own + unassigned); resolve/dismiss/reopen: `RESOLVE_EXCEPTIONS` + assigned-only rule; PATCH assign needs `MANAGE_USERS`, status needs `RESOLVE_EXCEPTIONS` |
| tasks (`tasks.py`, `/api/tasks`) | `POST`, `GET`, `GET/{id}`, `PATCH/{id}` | create: `MANAGE_USERS`; reads: `REVIEW_DOCUMENTS`; patch: read gate + assigned/manager rules, assignment needs `MANAGE_USERS` |
| checklists (`checklists.py`, `/api/checklists`) | `POST/GET /templates`, `GET /templates/{id}`, `POST /clients/{client_id}/instantiate`, `GET`, `GET/{id}`, `PATCH /{id}/items/{item_id}`, `POST`/`DELETE …/evidence` | templates/instantiate: `MANAGE_CLIENTS`; item patch & evidence delete: `REVIEW_DOCUMENTS`; evidence link: `REVIEW_DOCUMENTS` or `UPLOAD_DOCUMENTS`; reads: `MANAGE_CLIENTS` or `REVIEW_DOCUMENTS` |
| follow-ups (`followups.py`, `/api/follow-ups`) | `POST`, `GET`, `GET/{id}`, `POST /{id}/approve|send|delivery|response|close` | create/delivery/response/close: `REVIEW_DOCUMENTS`; approve/send: `APPROVE_DOCUMENTS`; reads: `MANAGE_CLIENTS` or `REVIEW_DOCUMENTS` |
| audit (`audit.py`, `/api/audit`) | `GET /events` (cursor, reverse-chronological) | `VIEW_AUDIT_LOG` |
| dashboard (`dashboard.py`, `/api/dashboard`) | `GET /summary` | `REVIEW_DOCUMENTS` |
| metrics (`metrics.py`, `/api/metrics`) | `POST /snapshots` (201), `GET /snapshots`, `GET /snapshots/{id}` | create: `MANAGE_FIRM`; read: `REVIEW_DOCUMENTS` |
| integrations (`integrations.py`, `/api/integrations`) | `POST /gmail/notifications` (202) | **no user auth**: per-connection `X-Connection-Id` + `X-Webhook-Secret` verified against the stored hash; tenant taken from the connection row only |

## Notes a reviewer should check in the generated schema

- Request/response models per endpoint (`apps/api/schemas/*.py`) are the
  contract; money/dates travel as decimal strings/ISO dates, never floats.
- Upload accepts form fields `client_id` (required), `period_id`,
  `document_type`, and the file; allowed extensions/magic families are
  pdf/png/jpg/jpeg/gif/docx/xlsx/csv/txt (25 MiB default cap).
- `POST /api/auth/tenant` returns the permission list computed **without**
  the per-membership `manager_can_approve` flag, while `GET /tenant`
  includes it — an OPERATIONS_MANAGER with the flag sees approve only via
  GET. Flagged as an open question in this pack's delivery report, not
  silently harmonised here.
