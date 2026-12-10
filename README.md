# LedgerOps

Multi-tenant, auditable document-processing workflow for accounting firms.

## Project status

Implementation is tracked in [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md).

The MVP focuses on one vertical slice:

purchase invoice intake → extraction → deterministic validation → human approval → CSV/JSON export.

## Development principles

- OSS-first and free-tier-conscious.
- Local development through Docker Compose.
- PostgreSQL row-level security (RLS) plus service-layer tenant scoping.
- Human approval for accounting decisions and exports.
- Deterministic validation; AI is advisory and replaceable.
- No paid AI provider or mandatory paid infrastructure.

## Planned stack

- Python 3.12, FastAPI, SQLAlchemy 2.x, Alembic, Pydantic v2
- Next.js App Router, TypeScript, Tailwind
- PostgreSQL 17
- Celery + Redis (initial plan; evaluate against the PostgreSQL-backed alternative before implementation)
- Local filesystem and S3-compatible object storage (RustFS for local development)
- Tesseract OCR; fixture-driven extraction adapter initially
- Docker Compose, GitHub Actions

## Repository workflow

- Work on feature branches; do not commit directly to `main`.
- One task per atomic commit.
- No commit when required quality gates fail.
- Serialize Alembic migration authoring through one owner.
- Freeze shared API/schema contracts before parallel implementation.
- Stop at milestone gates for review.

## Security

Never commit secrets, credentials, customer documents, production data, or real refresh tokens. Keep local configuration in untracked `.env` files and provide safe examples in `.env.example`.

## License

Not yet selected. Do not assume this repository is licensed for redistribution until a LICENSE file is added.
