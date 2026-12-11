"""VAL-002/VAL-003: date validity and period plausibility (SOP-004)."""

from contracts.extraction.models import ValidationIssue

from backend.validation.registry import ValidationContext

__all__ = ["DateValidityRule", "PeriodPlausibilityRule"]


class DateValidityRule:
    """VAL-002: invoice date is not future-dated; due date follows it."""

    id: str = "VAL-002"
    version: int = 1

    def evaluate(self, ctx: ValidationContext) -> list[ValidationIssue]:
        """Return issues for a future invoice date or a due date before it.

        Absent dates are skipped here; VAL-001 owns missing required fields.
        """
        extraction = ctx.extraction
        invoice_date = extraction.invoice_date
        due_date = extraction.due_date
        received_at = ctx.received_at
        issues: list[ValidationIssue] = []

        if (
            invoice_date is not None
            and received_at is not None
            and invoice_date > received_at.date()
        ):
            issues.append(
                ValidationIssue(
                    code=self.id,
                    severity="HIGH",
                    field="invoice_date",
                    message="invoice date is after the received date",
                    evidence={
                        "expected": received_at.date().isoformat(),
                        "extracted": invoice_date.isoformat(),
                    },
                )
            )

        if due_date is not None and invoice_date is not None and due_date < invoice_date:
            issues.append(
                ValidationIssue(
                    code=self.id,
                    severity="HIGH",
                    field="due_date",
                    message="due date is before the invoice date",
                    evidence={
                        "expected": invoice_date.isoformat(),
                        "extracted": due_date.isoformat(),
                    },
                )
            )
        return issues


class PeriodPlausibilityRule:
    """VAL-003: invoice date falls inside the configured period."""

    id: str = "VAL-003"
    version: int = 1

    def evaluate(self, ctx: ValidationContext) -> list[ValidationIssue]:
        """Return an issue when the invoice date is outside the period.

        The check runs only when both period bounds and the invoice date
        are present; the period bounds are inclusive.
        """
        invoice_date = ctx.extraction.invoice_date
        period_start = ctx.period_start
        period_end = ctx.period_end
        if invoice_date is None or period_start is None or period_end is None:
            return []
        if period_start <= invoice_date <= period_end:
            return []
        return [
            ValidationIssue(
                code=self.id,
                severity="MEDIUM",
                field="invoice_date",
                message="invoice date is outside the specified period",
                evidence={
                    "expected": f"{period_start}..{period_end}",
                    "extracted": invoice_date.isoformat(),
                },
            )
        ]
