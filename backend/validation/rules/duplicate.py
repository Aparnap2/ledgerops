"""VAL-009: duplicate candidates require review (SOP-004/SOP-005).

Detection lives in T-3.3 (``backend.validation.duplicates``); this rule is
only the hook that surfaces each candidate carried on the context as an
issue for human review. It never rejects a document by itself.
"""

from contracts.extraction.models import ValidationIssue

from backend.validation.registry import ValidationContext

__all__ = ["DuplicateCandidateRule"]


class DuplicateCandidateRule:
    """VAL-009: one MEDIUM issue per duplicate candidate in the context."""

    id: str = "VAL-009"
    version: int = 1

    def evaluate(self, ctx: ValidationContext) -> list[ValidationIssue]:
        """Return one issue per duplicate candidate, evidence passed through."""
        return [
            ValidationIssue(
                code=self.id,
                severity="MEDIUM",
                field=None,
                message="Duplicate candidate requires review",
                evidence=dict(entry),
            )
            for entry in ctx.duplicate_candidates
        ]
