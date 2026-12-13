"""Extraction OCR provenance (LiteParse spike)

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-13

Records which OCR/parser produced the text an extraction was based on:
parser name and version, plus a SHA-256 over the canonical parsed output.
Null for the stub provider and for vision (image) paths that never run
OCR. Additive only -- approved processing behavior is unchanged; the
default OCR provider remains Tesseract.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE extractions "
        "ADD COLUMN ocr_parser TEXT, "
        "ADD COLUMN ocr_parser_version TEXT, "
        "ADD COLUMN ocr_output_sha256 TEXT"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE extractions "
        "DROP COLUMN ocr_output_sha256, DROP COLUMN ocr_parser_version, DROP COLUMN ocr_parser"
    )
