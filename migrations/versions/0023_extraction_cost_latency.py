"""Extraction cost and latency capture

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-11

Gate V: persist per-extraction provider cost (USD, exact decimal) and
latency (ms) alongside provider/model/prompt/schema versions so spend
and slow-provider behavior are auditable per document. Null for the
stub provider (no cost) and for providers that do not report usage.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE extractions ADD COLUMN cost_usd NUMERIC(14, 6), ADD COLUMN latency_ms INTEGER"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE extractions DROP COLUMN latency_ms, DROP COLUMN cost_usd")
