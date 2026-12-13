"""VAL-006/VAL-007/VAL-008: money arithmetic reconciliation (SOP-004).

All comparisons are ``Decimal`` against ``ctx.config.amount_tolerance``
(strictly greater than the tolerance is a mismatch, so a difference exactly
equal to the tolerance passes). Evidence carries stringified Decimals:
``expected`` is the computed reference amount, ``extracted`` is the amount
stated on the document under check, and ``difference`` is the absolute gap.
"""

from decimal import Decimal

from contracts.extraction.models import Money, ValidationIssue

from backend.validation.registry import ValidationContext

__all__ = ["GrandTotalRule", "LineTotalsRule", "TaxReconciliationRule"]


def _arithmetic_issue(
    *,
    code: str,
    field: str,
    message: str,
    expected: Decimal,
    extracted: Decimal,
) -> ValidationIssue:
    """Build a HIGH arithmetic issue with stringified Decimal evidence."""
    return ValidationIssue(
        code=code,
        severity="HIGH",
        field=field,
        message=message,
        evidence={
            "expected": str(expected),
            "extracted": str(extracted),
            "difference": str(abs(expected - extracted)),
        },
    )


def _sum_present_amounts(components: tuple[Money | None, ...]) -> Decimal:
    """Sum the amounts of the present components (missing counts as zero)."""
    total = Decimal("0")
    for component in components:
        if component is not None:
            total += component.amount
    return total


class LineTotalsRule:
    """VAL-006: line totals reconcile with quantity x unit price and taxable."""

    id: str = "VAL-006"
    version: int = 1

    def evaluate(self, ctx: ValidationContext) -> list[ValidationIssue]:
        """Return HIGH issues for lines/invoice taxable value out of tolerance."""
        extraction = ctx.extraction
        tolerance = ctx.config.amount_tolerance
        issues: list[ValidationIssue] = []

        line_totals_sum = Decimal("0")
        has_line_total = False
        for index, line in enumerate(extraction.lines):
            if line.total_amount is not None:
                has_line_total = True
                line_totals_sum += line.total_amount.amount
            if line.quantity is None or line.unit_price is None or line.total_amount is None:
                continue
            expected = line.quantity * line.unit_price.amount
            extracted = line.total_amount.amount
            if abs(expected - extracted) > tolerance:
                issues.append(
                    _arithmetic_issue(
                        code=self.id,
                        field=f"lines[{index}].total_amount",
                        message="line total does not match quantity multiplied by unit price",
                        expected=expected,
                        extracted=extracted,
                    )
                )

        taxable_value = extraction.taxable_value
        if has_line_total and taxable_value is not None:
            extracted = taxable_value.amount
            if abs(line_totals_sum - extracted) > tolerance:
                issues.append(
                    _arithmetic_issue(
                        code=self.id,
                        field="taxable_value",
                        message="sum of line totals does not match the taxable value",
                        expected=line_totals_sum,
                        extracted=extracted,
                    )
                )
        return issues


class TaxReconciliationRule:
    """VAL-007: per-line tax amounts and tax components reconcile."""

    id: str = "VAL-007"
    version: int = 1

    def evaluate(self, ctx: ValidationContext) -> list[ValidationIssue]:
        """Return HIGH issues for per-line or invoice-level tax mismatches.

        Per line: ``|taxable * rate / 100 - tax_amount|`` is compared
        against the amount tolerance only (no implied-rate check). At
        invoice level the CGST+SGST+IGST components (missing = 0) are
        compared against the sum of the line tax amounts.
        """
        extraction = ctx.extraction
        tolerance = ctx.config.amount_tolerance
        issues: list[ValidationIssue] = []

        line_taxes_sum = Decimal("0")
        has_line_tax = False
        for index, line in enumerate(extraction.lines):
            if line.tax_amount is not None:
                has_line_tax = True
                line_taxes_sum += line.tax_amount.amount
            if line.taxable_value is None or line.tax_rate is None or line.tax_amount is None:
                continue
            expected = line.taxable_value.amount * line.tax_rate / Decimal("100")
            extracted = line.tax_amount.amount
            if abs(expected - extracted) > tolerance:
                issues.append(
                    _arithmetic_issue(
                        code=self.id,
                        field=f"lines[{index}].tax_amount",
                        message="line tax amount does not match taxable value and tax rate",
                        expected=expected,
                        extracted=extracted,
                    )
                )

        components = (extraction.cgst, extraction.sgst, extraction.igst)
        if has_line_tax and any(component is not None for component in components):
            extracted = _sum_present_amounts(components)
            if abs(line_taxes_sum - extracted) > tolerance:
                issues.append(
                    _arithmetic_issue(
                        code=self.id,
                        field="tax_total",
                        message="tax components do not match the sum of line tax amounts",
                        expected=line_taxes_sum,
                        extracted=extracted,
                    )
                )
        return issues


class GrandTotalRule:
    """VAL-008: grand total equals taxable value plus CGST/SGST/IGST."""

    id: str = "VAL-008"
    version: int = 1

    def evaluate(self, ctx: ValidationContext) -> list[ValidationIssue]:
        """Return a HIGH issue when the grand total does not reconcile.

        Missing tax components count as zero. A component whose currency
        differs from the grand total currency is reported as a mismatch
        issue instead of an amount comparison (amounts in different
        currencies are not comparable).
        """
        extraction = ctx.extraction
        grand_total = extraction.grand_total
        taxable_value = extraction.taxable_value
        if grand_total is None or taxable_value is None:
            return []

        # ``Money.currency`` is Literal["INR"] in this contracts version, so
        # the mismatch branch is unreachable today; widening to ``str`` keeps
        # the guard intact when the contract gains currencies.
        grand_currency: str = grand_total.currency
        components: tuple[Money, ...] = tuple(
            component
            for component in (
                taxable_value,
                extraction.cgst,
                extraction.sgst,
                extraction.igst,
            )
            if component is not None
        )
        mismatched = [
            component for component in components if str(component.currency) != grand_currency
        ]
        if mismatched:
            return [
                ValidationIssue(
                    code=self.id,
                    severity="HIGH",
                    field="grand_total",
                    message="component currency does not match the grand total currency",
                    evidence={
                        "expected": grand_currency,
                        "extracted": str(component.currency),
                    },
                )
                for component in mismatched
            ]

        expected = _sum_present_amounts(
            (taxable_value, extraction.cgst, extraction.sgst, extraction.igst)
        )
        extracted = grand_total.amount
        if abs(expected - extracted) > ctx.config.amount_tolerance:
            return [
                _arithmetic_issue(
                    code=self.id,
                    field="grand_total",
                    message="grand total does not match taxable value plus taxes",
                    expected=expected,
                    extracted=extracted,
                )
            ]
        return []
