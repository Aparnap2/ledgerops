"""VAL-005: supplier identity matches the configured master (SOP-004)."""

from contracts.extraction.models import ValidationIssue

from backend.validation.registry import ValidationContext

__all__ = ["SupplierMatchRule"]


def _present(value: str | None) -> str | None:
    """Return the stripped value, or None when absent/blank."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _normalize_name(value: str | None) -> str | None:
    """Normalize a supplier name: casefold, strip, collapse whitespace."""
    if value is None:
        return None
    normalized = " ".join(value.casefold().split())
    return normalized or None


class SupplierMatchRule:
    """VAL-005: extracted supplier GSTIN/name agree with the supplier master."""

    id: str = "VAL-005"
    version: int = 1

    def evaluate(self, ctx: ValidationContext) -> list[ValidationIssue]:
        """Return MEDIUM issues for GSTIN/name mismatches against the master.

        Runs only when a supplier master is configured; each side of a
        comparison is checked only when present on both sides.
        """
        master = ctx.supplier_master
        if master is None:
            return []

        extraction = ctx.extraction
        issues: list[ValidationIssue] = []

        extracted_gstin = _present(extraction.supplier_gstin)
        master_gstin = _present(master.gstin)
        if (
            extracted_gstin is not None
            and master_gstin is not None
            and extracted_gstin != master_gstin
        ):
            issues.append(
                ValidationIssue(
                    code=self.id,
                    severity="MEDIUM",
                    field="supplier_gstin",
                    message="supplier GSTIN does not match the supplier master",
                    evidence={"expected": master_gstin, "extracted": extracted_gstin},
                )
            )

        extracted_name = _normalize_name(extraction.supplier_name)
        master_name = _normalize_name(master.name)
        if extracted_name is not None and master_name is not None and extracted_name != master_name:
            issues.append(
                ValidationIssue(
                    code=self.id,
                    severity="MEDIUM",
                    field="supplier_name",
                    message="supplier name does not match the supplier master",
                    evidence={
                        "expected": master.name or "",
                        "extracted": extraction.supplier_name or "",
                    },
                )
            )
        return issues
