# Deployment & CI (T-6.4)

This document describes `.github/workflows/ci.yml`, `.github/workflows/nightly-eval.yml`,
the Dockerfiles in `infrastructure/docker/`, and the staging template in
`infrastructure/compose.staging.yml`. It is a template gate, not a claim that a
production deployment exists: no host, domain, or production secret is configured
in this repository.

## How CI mirrors `scripts/gates.sh`

`scripts/gates.sh` is the source of truth for the local gates. CI runs the same
commands (plus integration/e2e/deploy stages that `gates.sh` does not cover):

| CI job (`name:` = required-check context) | Command(s)                                                                                                                                                     | `gates.sh` equivalent |
| ----------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------- |
| `Typecheck`                               | `uv run mypy backend apps`; `pnpm -C apps/web tsc --noEmit`                                                                                                | identical             |
| `Lint`                                    | `uv run ruff format --check backend apps tests`; `uv run ruff check backend apps tests`; `pnpm -C apps/web biome check .` (+ compose rendering, below)      | identical (+ compose) |
| `Unit tests`                              | `uv run pytest -m "not integration and not e2e and not security and not eval"`                                                                               | identical             |
| `Web unit tests`                          | `pnpm -C apps/web test:unit`                                                                                                                                 | identical             |
| `Integration + security tests`            | `uv run alembic upgrade head`; `uv run pytest tests/integration tests/security`                                                                                | not in `gates.sh` (see notes) |
| `Backup drill (compose)`                 | `docker compose up -d postgres`; `uv run pytest tests/integration/test_backup_drill.py` (missing-table + archive-corruption failure paths; compose Postgres required) | not in `gates.sh` (see notes) |
| `E2E tests`                               | backing services + alembic + `scripts.bootstrap_roles`; `pnpm -C apps/web exec playwright test`                                                             | not in `gates.sh` (see notes) |
| `Deploy (production template)`           | main-push only; see "Deploy procedure"                                                                                                                         | —                     |

Toolchain pins: Python 3.12 (`uv.lock`, `.python-version`), Node 22
(`package.json` engines `>=22`, `@types/node` 22), pnpm `12.11.2` (root
`package.json` `packageManager`). Dependencies install with
`uv sync --frozen` / `pnpm install --frozen-lockfile` (lockfile-exact; `gates.sh`
relies on `uv run`'s implicit sync). Actions are pinned to commit SHAs with the
version tag in a trailing comment; bump them via Dependabot or a deliberate PR.

Jobs run in parallel where safe: `typecheck`, `lint`, `unit`, and `web-unit` are
independent. `integration` needs `[typecheck, lint]`; `e2e` needs `integration`;
`deploy` needs all five preceding jobs. Each job has a `timeout-minutes`; a
top-level concurrency group (`workflow-ref`) cancels superseded runs, except
`production-deploy`, which never cancels in progress. Test artifacts
(pytest JUnit, Playwright report) upload `if: failure()` only.

### Gates that cannot be mirrored mechanically (and what CI does instead)

1. **Unit tests need Postgres in CI.** `gates.sh` assumes the local compose
   stack is up: `tests/conftest.py` has a session-autouse `app_role_login`
   fixture that depends on `migrated_database`, which creates and migrates a
   `ledgerops_test` database even when only unit tests run. Mirroring the gate
   exactly therefore gives the `unit` job a `postgres:17-alpine` service on
   `localhost:5434`. (Fixing the autouse fixture so unit tests need no DB is
   application-test work, out of scope for T-6.4.)
2. **RustFS and Mockoon are not GitHub service containers.** They need a
   workspace volume mount (`infrastructure/mockoon/gmail.json`) and a
   named-volume `chown` to UID 10001 (`objectstore-perms`). The integration
   and e2e jobs start them from the committed `docker-compose.yml`
   (`docker compose up -d objectstore mock-gmail`) at the same host ports
   (9002/3001) the app defaults expect. Postgres/Redis do use GH services,
   port-mapped to the compose host ports (5434/6381) so `DATABASE_URL` etc.
   are identical to `.env.example`.
3. **An explicit `alembic upgrade head` precedes pytest in the integration
   job.** The pytest fixtures also migrate a fresh test DB; the explicit step
   additionally proves migrations apply cleanly to the main database on an
   empty server, and it is the same step the staging `migrate` service runs.
4. **E2E needs `scripts.bootstrap_roles` before Playwright.** Migrations
   create `ledgerops_app` as `NOLOGIN`; the pytest suites activate it from
   `tests/conftest.py`, but a fresh e2e database has no such step. The e2e job
   runs `uv run python -m scripts.bootstrap_roles` (Makefile `db-roles`) after
   migrating. Playwright's `webServer` config then starts the API, Celery
   beat, Celery worker, and a production web build itself — CI only provides
   the backing services (postgres/redis/objectstore/mock-gmail via compose).
5. **Integration selection is path-based in CI** (`tests/integration
   tests/security`), where the Makefile `test-integration` target uses
   `-m "integration or security"`. Equivalent for the current layout.
6. **Floating container tags remain in the templates** (`python:3.12-slim`,
   `node:22-alpine`, and `rustfs/rustfs:latest` / `mockoon/cli:latest` /
   `alpine:latest` inherited from `docker-compose.yml`). Pin by digest before
   any production use; app images built by the staging compose are tagged
   immutably via `IMAGE_TAG`.

## Branch protection (`main`)

Configure in GitHub → Settings → Branches → Add rule for `main` (or via API;
shown for humans to apply, not executed by CI):

```yaml
required_status_checks:
  strict: true            # branch must be up to date before merging
  contexts:               # the `name:` of each CI job
    - Typecheck
    - Lint
    - Unit tests
    - Web unit tests
    - Integration + security tests
    - E2E tests
enforce_admins: true
required_pull_request_reviews:
  required_approving_review_count: 1
  dismiss_stale_reviews: true
required_conversation_resolution: true
allow_force_pushes: false
allow_deletions: false
```

Recommended alongside: allow squash merging only, automatically delete head
branches after merge, and protect the `production` environment (Settings →
Environments) with required reviewers — the deploy job runs in that
environment, so its approval gate applies there. Apply the same status-check
rule to `feat/m0-foundation` while it is an integration branch, minus the
deploy job (which only triggers on `main`).

## Secrets

CI test jobs need **no** repository secrets: they use the throwaway local-only
credentials from `docker-compose.yml` / `.env.example` against ephemeral
service containers and throwaway test databases. Never put real credentials
there. Only the deploy job references secrets, by name:

| GitHub secret        | Used for                                                                 |
| -------------------- | ------------------------------------------------------------------------ |
| `DEPLOY_SSH_HOST`    | staging/production host                                                  |
| `DEPLOY_SSH_USER`    | SSH user on that host                                                    |
| `DEPLOY_SSH_PORT`    | SSH port                                                                 |
| `DEPLOY_PATH`        | repo checkout path on the host                                           |
| `DEPLOY_SSH_KEY`     | private key (written to `~/.ssh/id_ed25519`, mode 600, on the runner)   |

Host-side application secrets live only in `.env.staging` on the host
(created from `infrastructure/env.staging.example`), never in GitHub or git.
The staging compose interpolates secrets with `:?required` syntax, so a
missing value fails `docker compose config`/deploy loudly instead of falling
back to a default.

## Deploy procedure (template)

The `deploy` job runs **only** on push to `main`, in the `production`
environment, after all five test jobs pass. It is deliberately a template
gate: if any `DEPLOY_*` secret is unset it fails loudly with
`::error::Missing required secret: …`. Configure the secrets (and the host's
`.env.staging`) before merging anything to `main`, or accept a red deploy job.

What the job does, in order:

1. Validates `infrastructure/compose.staging.yml` renders against
   `infrastructure/env.staging.example` (also done in the `Lint` job for PRs).
2. Fails if any deploy secret is empty.
3. Over SSH on the host (`DEPLOY_PATH`, checked out at the pushed SHA):
   - requires `.env.staging` to exist;
   - `docker compose … up -d postgres redis`, then a `pg_dump` backup to
     `backups/pre-deploy-<sha>.sql` on the host;
   - builds `api`/`worker`/`web` images tagged `IMAGE_TAG=<git sha>`;
   - runs the one-shot `migrate` service (`alembic upgrade head` +
     `scripts.bootstrap_roles`);
   - `up -d --remove-orphans` (api/worker/beat wait for `migrate`; exactly
     one beat process);
   - host-local smoke check `curl http://127.0.0.1:<API_PORT>/health`
     (`GET /health` is liveness; `/ready` additionally probes DB/Redis).

Manual equivalent (staging host, repo root):

```bash
cp infrastructure/env.staging.example .env.staging   # fill in; never commit
docker compose --env-file .env.staging -f infrastructure/compose.staging.yml build
docker compose --env-file .env.staging -f infrastructure/compose.staging.yml run --rm migrate
docker compose --env-file .env.staging -f infrastructure/compose.staging.yml up -d
```

Topology notes: app ports bind to `127.0.0.1` only — put a TLS reverse proxy
in front. `NEXT_PUBLIC_API_BASE_URL` is browser-reachable and inlined at
image build time, so changing the public API origin requires rebuilding
`web`. The `mock-gmail` service is a staging-only fake; a real production
deployment must remove it and use real Gmail/IMAP credentials. The web image
needs the full workspace at runtime (no `output: "standalone"`), hence the
whole-workspace copy in `Dockerfile.web`.

## Rollback procedure

App rollback (preferred — code/images are immutable per SHA):

1. Identify the previous good SHA and its images (`ledgerops-api:<sha>`, …),
   or rebuild them: `IMAGE_TAG=<previous-sha> docker compose --env-file .env.staging -f infrastructure/compose.staging.yml build`.
2. If the bad release's migrations are still compatible with the old code,
   redeploy the old tag: `IMAGE_TAG=<previous-sha> … up -d` and re-check
   `/health` + `/ready`. Done — no database change.
3. If a downgrade is required, follow "Migration rollback" below first, then
   redeploy the old tag.

Migration rollback (manual, deliberate — there is intentionally no automatic
rollback job):

1. Stop writers first: `… stop beat worker api` (beat/worker keep writing
   rows in the new schema; the API could serve new-schema responses).
2. Confirm the pre-deploy backup exists:
   `backups/pre-deploy-<sha>.sql` on the host (written by the deploy job).
   Take an additional `pg_dump` now if the release ran for a while.
3. Inspect and downgrade to an explicit revision (never edit an applied
   migration):

   ```bash
   docker compose --env-file .env.staging -f infrastructure/compose.staging.yml run --rm migrate sh -c 'alembic current && alembic history'
   docker compose --env-file .env.staging -f infrastructure/compose.staging.yml run --rm migrate sh -c 'alembic downgrade <revision>'
   ```

   Verify each target revision actually implements `downgrade()` before
   relying on it; a migration without a downgrade (or one that drops data)
   needs a restore from the backup instead — that is a data-loss decision
   for a human, not a template default.
4. Restart: `… up -d`, then verify `/health`, `/ready`, and `alembic current`.

## Nightly eval

`.github/workflows/nightly-eval.yml` runs on a cron (`17 3 * * *` UTC) and via
`workflow_dispatch`. It runs only the stub provider — no real LLM calls, no API
budget: `uv run python -m evals.run --dataset gold-v1 --output eval-report.json`.
`evals/run.py` exits `0` when a report was produced and `2` on load errors; the
workflow asserts exit code 0 and uploads `eval-report.json` as an artifact
(`eval-report-gold-v1`) even on failure when a report exists. Real-provider
evals (`--provider openrouter`, requires `OPENROUTER_API_KEY` + pinned
`MODEL_NAME`) are manual and budget-gated; they are not part of this workflow.

## Validating these templates locally

```bash
python -c "import yaml,glob; [yaml.safe_load(open(f)) for f in glob.glob('.github/workflows/*.yml')]; print('workflows OK')"
docker compose -f docker-compose.yml config --quiet
docker compose --env-file infrastructure/env.staging.example \
  -f infrastructure/compose.staging.yml config --quiet
docker build -f infrastructure/docker/Dockerfile.api -t ledgerops-api:check .
docker build -f infrastructure/docker/Dockerfile.worker -t ledgerops-worker:check .
docker build -f infrastructure/docker/Dockerfile.web -t ledgerops-web:check .
```

Note: `yaml.safe_load` (YAML 1.1) parses the key `on:` as boolean `True`;
GitHub Actions reads it as the trigger map. That is expected.
