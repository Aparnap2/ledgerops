"""Rule registry and the frozen context types every rule evaluates against.

This module is part of the deterministic-validation core (SOP-004, T-3.1):
it must stay free of any LLM/provider imports so validation can run -- and
be tested -- without a model in the loop. Rules register against a
:class:`RuleRegistry`; ordering is always by ``(id, version)`` so the
registration order can never leak into engine output.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

from contracts.extraction.models import (
    DocumentType,
    EvidencedInvoiceExtraction,
    InvoiceExtraction,
    ValidationIssue,
)

__all__ = [
    "RULESET_VERSION",
    "RuleRegistry",
    "SupplierMaster",
    "ValidationConfig",
    "ValidationContext",
    "ValidationRule",
]

RULESET_VERSION = "rules/v1"
"""Frozen identifier stamped on every :class:`ValidationResult` by default."""


@dataclass(frozen=True)
class SupplierMaster:
    """Configured supplier identity a rule can compare an extraction against."""

    name: str | None
    gstin: str | None


@dataclass(frozen=True)
class ValidationConfig:
    """Tolerances and toggles shared by the deterministic rules."""

    amount_tolerance: Decimal = Decimal("0.01")
    tax_rate_tolerance: Decimal = Decimal("0.01")
    gstin_checksum: bool = True


@dataclass(frozen=True)
class ValidationContext:
    """Everything a rule may inspect for one validation run.

    ``duplicate_candidates`` is consumed by VAL-009 in T-3.2; it is carried
    here from the start so the context shape is frozen before rules land.
    """

    extraction: InvoiceExtraction
    evidenced: EvidencedInvoiceExtraction | None = None
    document_type: DocumentType | None = None
    received_at: datetime | None = None
    period_start: date | None = None
    period_end: date | None = None
    supplier_master: SupplierMaster | None = None
    duplicate_candidates: tuple[dict[str, Any], ...] = ()
    has_supporting_document: bool = False
    require_supporting_document: bool = False
    config: ValidationConfig = field(default_factory=ValidationConfig)


@runtime_checkable
class ValidationRule(Protocol):
    """A single deterministic validation rule (SOP-004)."""

    id: str
    version: int

    def evaluate(self, ctx: ValidationContext) -> list[ValidationIssue]:
        """Return every issue this rule finds in ``ctx`` (possibly empty)."""
        ...


class RuleRegistry:
    """In-memory registry of rules keyed by ``(id, version)``."""

    def __init__(self) -> None:
        self._rules: dict[tuple[str, int], ValidationRule] = {}

    def register(self, rule: ValidationRule) -> None:
        """Add ``rule``; raise ``ValueError`` if ``(id, version)`` is taken."""
        key = (rule.id, rule.version)
        if key in self._rules:
            raise ValueError(f"duplicate rule registration: {rule.id} v{rule.version}")
        self._rules[key] = rule

    def get(self, rule_id: str, version: int) -> ValidationRule | None:
        """Return the rule registered as ``(rule_id, version)``, if any."""
        return self._rules.get((rule_id, version))

    def rules(self) -> tuple[ValidationRule, ...]:
        """Return all registered rules sorted by ``(id, version)``."""
        return tuple(sorted(self._rules.values(), key=lambda rule: (rule.id, rule.version)))

    def freeze(self) -> tuple[ValidationRule, ...]:
        """Return an immutable snapshot of the rules sorted by ``id``.

        The secondary ``version`` key keeps the snapshot fully deterministic
        when several versions of one rule are registered. Later registrations
        do not affect the returned tuple.
        """
        return self.rules()
