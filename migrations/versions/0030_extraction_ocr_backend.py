"""Extraction OCR backend identity (LiteParse spike follow-up)

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-13

The LiteParse backend (tesseract vs ocria-nano) is a materially different
OCR configuration, so it is persisted alongside parser name/version
(migration 0029) instead of being encoded into the parser identifier.
Null unless a backend-aware parser ran.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE extractions ADD COLUMN ocr_backend TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE extractions DROP COLUMN ocr_backend")
