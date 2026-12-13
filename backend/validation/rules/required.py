"""VAL-001: required invoice fields are present (SOP-004)."""

from contracts.extraction.models import ValidationIssue

from backend.validation.registry import ValidationContext

__all__ = ["RequiredFieldsRule"]


def _is_missing_string(value: str | None) -> bool:
    """Return True when a required string field is absent or blank."""
    return value is None or value.strip() == ""


class RequiredFieldsRule:
    """VAL-001: supplier name, invoice number, date and grand total exist."""

    id: str = "VAL-001"
    version: int = 1

    def evaluate(self, ctx: ValidationContext) -> list[ValidationIssue]:
        """Return one HIGH issue per missing required field."""
        extraction = ctx.extraction
        issues: list[ValidationIssue] = []

        missing: list[str] = []
        if _is_missing_string(extraction.supplier_name):
            missing.append("supplier_name")
        if _is_missing_string(extraction.invoice_number):
            missing.append("invoice_number")
        if extraction.invoice_date is None:
            missing.append("invoice_date")
        if extraction.grand_total is None:
            missing.append("grand_total")

        for field_name in missing:
            issues.append(
                ValidationIssue(
                    code=self.id,
                    severity="HIGH",
                    field=field_name,
                    message=f"required field '{field_name}' is missing",
                    evidence={},
                )
            )
        return issues
