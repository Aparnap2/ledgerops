"""Deterministic validation rules VAL-001..VAL-010 (SOP-004, T-3.2).

Importing this package is the registry wiring point only: ``register_all``
adds the ten frozen rules to a :class:`RuleRegistry`, and
``build_default_engine`` assembles a ready-to-run :class:`ValidationEngine`.
The engine itself lives in ``backend.validation.engine`` (T-3.1).
"""

from backend.validation.engine import ValidationEngine
from backend.validation.registry import RuleRegistry
from backend.validation.rules.arithmetic import (
    GrandTotalRule,
    LineTotalsRule,
    TaxReconciliationRule,
)
from backend.validation.rules.dates import DateValidityRule, PeriodPlausibilityRule
from backend.validation.rules.duplicate import DuplicateCandidateRule
from backend.validation.rules.gstin import GstinFormatRule
from backend.validation.rules.required import RequiredFieldsRule
from backend.validation.rules.supplier import SupplierMatchRule
from backend.validation.rules.supporting import SupportingDocumentRule

__all__ = [
    "DateValidityRule",
    "DuplicateCandidateRule",
    "GrandTotalRule",
    "GstinFormatRule",
    "LineTotalsRule",
    "PeriodPlausibilityRule",
    "RequiredFieldsRule",
    "SupplierMatchRule",
    "SupportingDocumentRule",
    "TaxReconciliationRule",
    "build_default_engine",
    "register_all",
]


def register_all(registry: RuleRegistry) -> None:
    """Register VAL-001..VAL-010 (all version 1) into ``registry``."""
    registry.register(RequiredFieldsRule())
    registry.register(DateValidityRule())
    registry.register(PeriodPlausibilityRule())
    registry.register(GstinFormatRule())
    registry.register(SupplierMatchRule())
    registry.register(LineTotalsRule())
    registry.register(TaxReconciliationRule())
    registry.register(GrandTotalRule())
    registry.register(DuplicateCandidateRule())
    registry.register(SupportingDocumentRule())


def build_default_engine() -> ValidationEngine:
    """Return a :class:`ValidationEngine` with VAL-001..VAL-010 registered."""
    registry = RuleRegistry()
    register_all(registry)
    return ValidationEngine(registry)
