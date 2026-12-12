"""Deterministic validation engine (SOP-004, T-3.1).

The engine evaluates every registered rule against a frozen
:class:`ValidationContext` and folds the findings into a
:class:`ValidationResult`. It imports no LLM/provider code -- only the
extraction contracts, the registry types, stdlib and pydantic models -- so
the same input plus the same ruleset version always produces byte-identical
``model_dump_json()`` output, whatever order rules were registered in.
"""

from contracts.extraction.models import ValidationIssue, ValidationResult

from backend.validation.registry import (
    RULESET_VERSION,
    RuleRegistry,
    SupplierMaster,
    ValidationConfig,
    ValidationContext,
    ValidationRule,
)

__all__ = [
    "RULESET_VERSION",
    "RuleRegistry",
    "SupplierMaster",
    "ValidationConfig",
    "ValidationContext",
    "ValidationEngine",
    "ValidationRule",
]


class ValidationEngine:
    """Run a frozen ruleset over an extraction context."""

    def __init__(
        self,
        registry: RuleRegistry,
        ruleset_version: str = RULESET_VERSION,
    ) -> None:
        self._registry = registry
        self._ruleset_version = ruleset_version

    @property
    def ruleset_version(self) -> str:
        """The ruleset version stamped onto every result this engine emits."""
        return self._ruleset_version

    def run(self, ctx: ValidationContext) -> ValidationResult:
        """Evaluate all rules in ``id`` order and collect their issues.

        Issues are sorted deterministically by ``(code, field or "",
        message)`` so the result depends only on the context and the
        ruleset version -- never on registration order.
        """
        issues: list[ValidationIssue] = []
        for rule in self._registry.freeze():
            issues.extend(rule.evaluate(ctx))
        issues.sort(key=lambda issue: (issue.code, issue.field or "", issue.message))
        return ValidationResult(
            passed=not issues,
            issues=issues,
            ruleset_version=self._ruleset_version,
        )
