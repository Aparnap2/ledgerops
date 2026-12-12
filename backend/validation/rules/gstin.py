"""VAL-004: GSTIN format and mod-36 checksum (SOP-004)."""

import re

from contracts.extraction.models import ValidationIssue

from backend.validation.registry import ValidationContext

__all__ = ["GstinFormatRule"]

_GSTIN_PATTERN = re.compile(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]")
_GSTIN_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _check_character(first_fourteen: str) -> str:
    """Return the expected GSTIN check character for the first 14 characters.

    Standard mod-36 checksum: values are positions in ``0-9A-Z``; the factor
    alternates 1, 2 starting at 1; each contribution is
    ``(factor * value) // 36 + (factor * value) % 36``; the check value is
    ``(36 - (total % 36)) % 36`` mapped through the same alphabet.
    """
    total = 0
    for index, char in enumerate(first_fourteen):
        factor = 1 if index % 2 == 0 else 2
        product = factor * _GSTIN_ALPHABET.index(char)
        total += product // 36 + product % 36
    return _GSTIN_ALPHABET[(36 - (total % 36)) % 36]


def _is_valid_gstin(value: str, *, checksum: bool) -> bool:
    """Return True when ``value`` matches the GSTIN shape (and checksum)."""
    if _GSTIN_PATTERN.fullmatch(value) is None:
        return False
    if not checksum:
        return True
    return value[-1] == _check_character(value[:14])


class GstinFormatRule:
    """VAL-004: supplier and buyer GSTINs are well-formed when present."""

    id: str = "VAL-004"
    version: int = 1

    def evaluate(self, ctx: ValidationContext) -> list[ValidationIssue]:
        """Return one HIGH issue per present-but-invalid GSTIN field."""
        extraction = ctx.extraction
        issues: list[ValidationIssue] = []
        for field_name, value in (
            ("supplier_gstin", extraction.supplier_gstin),
            ("buyer_gstin", extraction.buyer_gstin),
        ):
            if value is None:
                continue
            if _is_valid_gstin(value, checksum=ctx.config.gstin_checksum):
                continue
            issues.append(
                ValidationIssue(
                    code=self.id,
                    severity="HIGH",
                    field=field_name,
                    message="GSTIN format or checksum is invalid",
                    evidence={
                        "extracted": value,
                        "expected": "valid GSTIN format/checksum",
                    },
                )
            )
        return issues
