"""Processing-run claim fencing

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-11

Gate V re-review blocker: the QUEUED->RUNNING claim was CAS-protected, but a
Celery retry takeover updated an already-RUNNING row with only
``status = 'RUNNING'`` as the predicate, so two redeliveries could both own
the run and both spend on provider calls. Add the same fencing shape the
integration claims already use: a per-execution random claim token, a
monotonically increasing claim generation, and a lease expiry. Takeover is
only possible after expiry (or an explicit release on transient failure) and
CAS-increments the generation; every persist/finish path must present the
current token+generation, so a stale worker cannot commit after takeover.

``provider_calls`` gains the generation it was recorded under plus a unique
constraint on (run, operation, generation): one ledger row per provider
operation per claim generation, enforced by the database.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE processing_runs "
        "ADD COLUMN claim_token UUID, "
        "ADD COLUMN claim_generation BIGINT NOT NULL DEFAULT 0, "
        "ADD COLUMN claim_expires_at TIMESTAMPTZ"
    )
    op.execute(
        "ALTER TABLE provider_calls "
        "ADD COLUMN claim_generation BIGINT NOT NULL DEFAULT 0, "
        "ADD CONSTRAINT uq_provider_calls_run_operation_generation "
        "UNIQUE (run_id, operation, claim_generation)"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE provider_calls "
        "DROP CONSTRAINT uq_provider_calls_run_operation_generation, "
        "DROP COLUMN claim_generation"
    )
    op.execute(
        "ALTER TABLE processing_runs "
        "DROP COLUMN claim_expires_at, DROP COLUMN claim_generation, DROP COLUMN claim_token"
    )
