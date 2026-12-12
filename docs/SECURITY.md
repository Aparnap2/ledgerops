# LedgerOps Security Model

_Purpose: the security boundaries a reviewer can verify in code — tenant
isolation, auth, untrusted-document handling, secrets, and the known gaps
stated plainly. Integrity invariants: [DATA_INTEGRITY_ARCHITECTURE.md](DATA_INTEGRITY_ARCHITECTURE.md).
This document summarises the T-6.1 suite (`a591c0f`) coverage by spec
§12.4 case; it does not claim any certification._

## Tenant isolation (defence in depth, fail-closed)

1. **Postgres RLS is the backstop.** Runtime DB user `ledgerops_app` is
   `NOLOGIN NOSUPERUSER NOBYPASSRLS …` (created NOLOGIN in migration
   `0002`, activated by `scripts/bootstrap_roles.py` with the env
   password via `psycopg.sql.Literal`). Every tenant table enables RLS
   with `tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid`:
   no context → `NULL` → zero rows visible or writable (see
   [DATA_MODEL.md](DATA_MODEL.md) for per-table exceptions).
2. **Transaction-local context.** `set_tenant_context`/`set_user_context`
   (`backend/infrastructure/database/session.py`) use
   `set_config(..., true)` — scoped to the transaction, never pooled
   across requests.
3. **Per-request re-resolution.** JWT claims are never authoritative:
   every tenant request re-checks the session is live in DB
   (`assert_session_active` — a logged-out/revoked access token is
   rejected before its 15-minute expiry) and re-resolves the ACTIVE
   membership + role + `manager_can_approve`
   (`apps/api/auth/dependencies.py`). Revoked membership fails closed
   (`403 MEMBERSHIP_INACTIVE`); tenant switching re-resolves membership
   and records the selection on the session row (migration `0008`), so
   refresh preserves it without trusting the client.
4. **Service-layer scoping.** Queries also filter `tenant_id` explicitly,
   and tenant-composite FKs make cross-tenant references uninsertable.
   Cross-tenant ids answer **404** (no existence leak). The owner engine
   (RLS-bypassing) is confined to worker relay/claim paths, never the API.
5. **Bootstrap privilege.** The app role has no direct INSERT on
   `tenants`/`users` (migration `0007` removed the broad policies):
   firms are provisioned only by the owner-role CLI
   (`scripts/provision_firm.py`, audited, refuses duplicate slugs), and
   invites go through one narrow `SECURITY DEFINER` function. There is
   no public registration endpoint.

## Authentication and sessions

- Passwords: **argon2id** (`PasswordHasher(time_cost=3, memory_cost=65536,
  parallelism=4)` — `backend/application/security/passwords.py`); unknown
  emails verify against a dummy hash (no account-enumeration timing path).
- Access tokens: JWT (`iss`/`aud` checked), 900 s TTL
  (`Settings.access_token_ttl_seconds`), delivered only as httpOnly
  cookie `lo_access` (or Bearer for API clients); never in a response body.
- Refresh tokens: opaque random values; only their **SHA-256 digest** is
  stored (`auth_refresh_tokens.token_hash`, `UNIQUE`). Rotation marks the
  presented token used and chains `replaced_by_id`; reuse outside a 10 s
  grace window (`refresh_token_grace_seconds`, for concurrent-refresh
  races — serialised on the token row so exactly one concurrent refresh
  wins) is treated as theft: the whole session is revoked
  (`refresh_token_reuse`) and the revocation commits before the 401 is
  raised (`backend/application/services/auth.py`). Logout revokes the
  session + all its refresh tokens. Refresh TTL 604800 s (7 d).
- Cookies: `lo_refresh` is `SameSite=strict`, path-scoped to `/api/auth`;
  access cookie `SameSite=lax`. Production startup **fails** unless
  `COOKIE_SECURE=true`, `WEB_ORIGIN` is https, `COOKIE_DOMAIN` is a bare
  domain, and the JWT secret differs from the dev default
  (`backend/infrastructure/config.py` model validator).
- CSRF: unsafe methods require absent/allow-listed `Origin`
  (`OriginGuardMiddleware`); CORS is locked to the single `WEB_ORIGIN`
  with credentials.

## Untrusted documents and prompt injection

- Intake: extension allow-list + magic-byte sniff (mismatch → 422),
  25 MiB default cap, streaming SHA-256, object written only under a
  content-addressed tenant key `{tenant}/{sha256[:2]}/{sha256}` with
  traversal validation on every storage op; filename is never used as a
  path or sent to the provider.
- **Malware scanning is a no-op hook today** (`NoOpMalwareScanner` logs
  `malware_scan.noop` and returns clean — `backend/application/services/scanning.py`).
  The interface exists so a real engine plugs in without touching intake;
  do not represent uploads as AV-scanned.
- Provider prompts: document text wrapped in `<document>` tags with a
  system message stating contents are data, never instructions; filenames
  never enter prompts; output is schema-constrained JSON with **no tools,
  no URL fetching, no code execution** from extracted content
  (`backend/infrastructure/ai/openrouter.py`). Evidence `source_text` is
  verified against OCR page text (text path) before persistence.
- OCR runs as an argv list via subprocess (no shell) — see
  `backend/infrastructure/ai/ocr/tesseract.py`.
- Downloads: no public bucket. S3 path issues a 60 s presigned GET only
  after the document-read permission + tenant check and writes a
  `document.downloaded` audit row; local path streams through the API.

## Provider egress and secrets

- Egress allow-list: `OPENROUTER_BASE_URL` must be https, host exactly
  `openrouter.ai`, no userinfo/query/fragment — enforced in both
  `Settings` validation and the adapter. Provider selection is
  **operator-global env config** (`AI_PROVIDER`, `MODEL_NAME`, key):
  there is no per-tenant provider/consent governance yet (known gap).
  Production additionally requires a pinned model (rejects
  `openrouter/free`/`free`) and a non-empty key.
- Keys are `SecretStr`, never logged (structured-log redaction masks
  secret-shaped keys and `Bearer` values recursively —
  `backend/infrastructure/logging.py`), never in error messages (provider
  errors carry HTTP status only), never exposed to browser JS.
- Local-dev credential defaults (`ledgerops_local_dev`,
  `local-dev-only-not-a-real-secret`) are throwaway, documented in
  `.env.example`/`docker-compose.yml`; production startup rejects the
  default JWT secret (above). Git history was triaged at Gate B: no real
  credential was committed (see `IMPLEMENTATION_PLAN.md` T-1.9).
- Provider spend ledger (`provider_calls`) is **best-effort telemetry**:
  inserts are fenced but wrapped so failures never mask the pipeline
  (`apps/worker/processing_tasks.py`). It is not a billing record.

## Audit, exports, webhooks

- `audit_events`: append-only — app role has SELECT/INSERT only (no
  UPDATE/DELETE policy or grant) **and** a trigger rejecting mutation by
  non-owner; written in the business transaction (rollback removes both).
  Search is permission-gated (`VIEW_AUDIT_LOG`), cursor-paginated.
  There is no API surface that mutates audit rows (security case 10).
- Exports: only from a live APPROVE snapshot, `EXPORT_DOCUMENTS` gate,
  artifact persisted before the `APPROVED → EXPORTED` transition, CSV
  cells starting with `= + - @` tab/CR are formula-neutralized
  (`backend/application/use_cases/exports/serialize.py`).
- Gmail webhook: per-connection secret verified (`secrets.compare_digest`
  on SHA-256 hashes) against the `integration_connections` row; tenant
  id from payloads is never trusted; receipts are deduplicated by
  `(connection_id, provider_event_id)`.

## T-6.1 security suite coverage (spec §12.4, `tests/security/`)

| §12.4 case | Test(s) |
|---|---|
| 1 Tenant A cannot retrieve Tenant B's document | `test_tenant_idor.py::test_case01_*` (document, versions, review-bundle, task, exception, client → 404 both directions) |
| 2 Tenant A cannot change Tenant B's client | `test_tenant_idor.py::test_case02_*` |
| 3 Client user cannot view another client | `test_tenant_idor.py::test_case03_*` (CLIENT_USER → 403 on detail + list) |
| 4 Bookkeeper privilege escalation | `test_privilege_and_sessions.py::test_case04_*` (self-grant admin; admin cannot grant OWNER) |
| 5 Approve without authorization | `test_privilege_and_sessions.py::test_case05_*` (bookkeeper approve; bookkeeper audit-log view) |
| 6 Expired/tampered session download | `test_privilege_and_sessions.py::test_case06_*` incl. logged-out access token rejected (the bug T-6.1 found and fixed), unauthenticated-everywhere |
| 7 Direct storage URL bypass | `test_storage_injection_prompt.py::test_case07_*` (auth+tenant required; key traversal; filename sanitisation) |
| 8 SQL injection | `test_storage_injection_prompt.py::test_case08_*` |
| 9 Prompt injection → tool execution | `test_storage_injection_prompt.py::test_case09_*` (cannot auto-approve) |
| 10 Audit tamper | `test_audit_logs_and_rls.py::test_case10_*` (+ app-role privilege tests: no TRUNCATE/UPDATE/DELETE) |
| 11 Secrets in logs | `test_audit_logs_and_rls.py::test_case11_*` |
| 12 Cross-tenant search leakage | `test_tenant_idor.py::test_case12_*` |

Plus foundation tests outside the 12: RLS missing/present context,
cross-tenant INSERT rejection, app-role privileges (no superuser/bypass,
cannot read `alembic_version`, cannot disable RLS/drop policies/SET ROLE
to owner, invites only via the narrow function) in
`test_tenant_isolation.py` / `test_app_role_privileges.py`.

## Known limitations (explicit)

- **`/metrics` is unauthenticated** (`apps/api/main.py`, excluded from
  OpenAPI). Restricting its ingress (network/proxy) is pending — do not
  expose it publicly; staging compose binds app ports to loopback for
  this reason among others.
- **Global provider config:** one env-selected provider/model/key for all
  tenants; no per-tenant consent, data-residency, or quota controls.
- **Provider ledger is best-effort**, not billing-grade (above); cost
  figures must not be invoiced from `provider_calls`.
- **Client-role upload scoping** is tenant-level only (see
  [RBAC_MATRIX.md](RBAC_MATRIX.md)) — a `CLIENT_USER` with upload rights
  can target any client in the tenant.
- **Malware scanner is a no-op** (above). No WAF, rate-limit-per-IP, or
  MFA exists in code at `5e740ea`; authN beyond password+tokens is absent.
- Log retention (`log_retention_days`, default 30) is a documented
  setting only — enforced by the platform collector, not the app.
