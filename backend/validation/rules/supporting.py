"""VAL-010: supporting document exists when required (SOP-004)."""

from contracts.extraction.models import ValidationIssue

from backend.validation.registry import ValidationContext

__all__ = ["SupportingDocumentRule"]


class SupportingDocumentRule:
    """VAL-010: a required supporting document must be present."""

    id: str = "VAL-010"
    version: int = 1

    def evaluate(self, ctx: ValidationContext) -> list[ValidationIssue]:
        """Return a single MEDIUM issue when support is required but absent."""
        if ctx.require_supporting_document and not ctx.has_supporting_document:
            return [
                ValidationIssue(
                    code=self.id,
                    severity="MEDIUM",
                    field=None,
                    message="supporting document is required but missing",
                    evidence={},
                )
            ]
        return []
