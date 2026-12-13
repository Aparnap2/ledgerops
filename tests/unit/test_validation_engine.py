"""Rules-engine core tests (T-3.1): registry, determinism, tolerances.

Synthetic rules are defined here; the real VAL-001..VAL-010 rules land in
T-3.2. Expected values (ruleset version, tolerances, sort order) are
hand-written literals, never derived from the implementation constants.
"""

import subprocess
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pytest
from contracts.extraction.models import (
    InvoiceExtraction,
    Money,
    ValidationIssue,
)

from backend.validation import (
    RULESET_VERSION,
    RuleRegistry,
    SupplierMaster,
    ValidationConfig,
    ValidationContext,
    ValidationEngine,
    ValidationRule,
)

pytestmark = pytest.mark.unit


@dataclass(frozen=True)
class StubRule:
    """Synthetic rule that always returns its canned issues."""

    id: str
    version: int
    issues: tuple[ValidationIssue, ...] = ()

    def evaluate(self, ctx: ValidationContext) -> list[ValidationIssue]:
        return list(self.issues)


class AmountToleranceRule:
    """Synthetic rule: grand total must sit within ``ctx.config`` tolerance."""

    id: str = "VAL-900"
    version: int = 1

    def evaluate(self, ctx: ValidationContext) -> list[ValidationIssue]:
        grand_total = ctx.extraction.grand_total
        if grand_total is None:
            return []
        difference = abs(grand_total.amount - Decimal("100.00"))
        if difference > ctx.config.amount_tolerance:
            return [
                ValidationIssue(
                    code="AMOUNT_OUT_OF_TOLERANCE",
                    severity="HIGH",
                    field="grand_total",
                    message="grand total differs from expected by more than tolerance",
                    evidence={
                        "difference": str(difference),
                        "tolerance": str(ctx.config.amount_tolerance),
                    },
                )
            ]
        return []


def _issue(code: str, field: str | None, message: str) -> ValidationIssue:
    return ValidationIssue(code=code, severity="HIGH", field=field, message=message)


def _context(
    extraction: InvoiceExtraction | None = None,
    config: ValidationConfig | None = None,
) -> ValidationContext:
    return ValidationContext(
        extraction=extraction if extraction is not None else InvoiceExtraction(),
        config=config if config is not None else ValidationConfig(),
    )


def _registry_with(*rules: StubRule) -> RuleRegistry:
    registry = RuleRegistry()
    for rule in rules:
        registry.register(rule)
    return registry


def _determinism_rules() -> tuple[StubRule, StubRule, StubRule]:
    return (
        StubRule(
            "VAL-003",
            1,
            (_issue("ZZZ_LAST", "grand_total", "grand total mismatch"),),
        ),
        StubRule(
            "VAL-001",
            1,
            (
                _issue("AAA_FIRST", None, "missing invoice number"),
                _issue("AAA_FIRST", "invoice_number", "second message"),
                _issue("AAA_FIRST", "invoice_number", "first message"),
            ),
        ),
        StubRule(
            "VAL-002",
            1,
            (_issue("MMM_MIDDLE", "taxes", "tax discrepancy"),),
        ),
    )


# --- Registry ---------------------------------------------------------------


def test_registry_rejects_duplicate_id_and_version() -> None:
    registry = _registry_with(StubRule("VAL-001", 1))

    with pytest.raises(ValueError, match=r"VAL-001"):
        registry.register(StubRule("VAL-001", 1))


def test_registry_allows_same_id_with_different_version() -> None:
    rule_v1 = StubRule("VAL-001", 1)
    rule_v2 = StubRule("VAL-001", 2)
    registry = _registry_with(rule_v1, rule_v2)

    assert registry.get("VAL-001", 1) is rule_v1
    assert registry.get("VAL-001", 2) is rule_v2
    assert registry.get("VAL-001", 3) is None
    assert registry.get("VAL-999", 1) is None
    assert [rule.version for rule in registry.rules()] == [1, 2]


def test_registry_rules_sorted_independent_of_registration_order() -> None:
    rule_a = StubRule("VAL-001", 1)
    rule_b = StubRule("VAL-002", 1)
    rule_c = StubRule("VAL-003", 1)

    forward = _registry_with(rule_a, rule_b, rule_c)
    reverse = _registry_with(rule_c, rule_b, rule_a)

    assert [rule.id for rule in forward.rules()] == ["VAL-001", "VAL-002", "VAL-003"]
    assert reverse.rules() == forward.rules()


def test_registry_freeze_returns_sorted_snapshot() -> None:
    registry = _registry_with(StubRule("VAL-002", 1), StubRule("VAL-001", 2))
    snapshot = registry.freeze()

    assert [(rule.id, rule.version) for rule in snapshot] == [("VAL-001", 2), ("VAL-002", 1)]

    registry.register(StubRule("VAL-003", 1))
    assert [(rule.id, rule.version) for rule in snapshot] == [("VAL-001", 2), ("VAL-002", 1)]


def test_stub_rule_satisfies_validation_rule_protocol() -> None:
    assert isinstance(StubRule("VAL-001", 1), ValidationRule)
    assert isinstance(AmountToleranceRule(), ValidationRule)


# --- Context / config defaults ----------------------------------------------


def test_validation_config_defaults_are_frozen_tolerances() -> None:
    config = ValidationConfig()

    assert config.amount_tolerance == Decimal("0.01")
    assert config.tax_rate_tolerance == Decimal("0.01")
    assert config.gstin_checksum is True


def test_validation_context_defaults() -> None:
    ctx = _context()
    supplier = SupplierMaster(name="Acme Traders", gstin="29ABCDE1234F1Z5")

    assert ctx.evidenced is None
    assert ctx.document_type is None
    assert ctx.received_at is None
    assert ctx.period_start is None
    assert ctx.period_end is None
    assert ctx.supplier_master is None
    assert ctx.duplicate_candidates == ()
    assert ctx.has_supporting_document is False
    assert ctx.require_supporting_document is False
    assert ctx.config == ValidationConfig()
    assert supplier.name == "Acme Traders"
    assert supplier.gstin == "29ABCDE1234F1Z5"


# --- Engine -----------------------------------------------------------------


def test_empty_registry_passes_with_no_issues() -> None:
    result = ValidationEngine(RuleRegistry()).run(_context())

    assert result.passed is True
    assert result.issues == []
    assert result.ruleset_version == "rules/v1"


def test_engine_determinism_across_registration_orders() -> None:
    rule_a, rule_b, rule_c = _determinism_rules()
    engine_forward = ValidationEngine(_registry_with(rule_a, rule_b, rule_c))
    engine_reverse = ValidationEngine(_registry_with(rule_c, rule_b, rule_a))
    ctx = _context()

    result_forward = engine_forward.run(ctx)
    result_reverse = engine_reverse.run(ctx)
    result_repeat = engine_forward.run(ctx)

    assert result_forward.passed is False
    assert result_forward.model_dump_json().encode() == result_reverse.model_dump_json().encode()
    assert result_forward.model_dump_json().encode() == result_repeat.model_dump_json().encode()


def test_engine_issues_sorted_by_code_field_then_message() -> None:
    rule_a, rule_b, rule_c = _determinism_rules()
    result = ValidationEngine(_registry_with(rule_c, rule_a, rule_b)).run(_context())

    keys = [(issue.code, issue.field or "", issue.message) for issue in result.issues]
    assert keys == sorted(keys)
    assert keys == [
        ("AAA_FIRST", "", "missing invoice number"),
        ("AAA_FIRST", "invoice_number", "first message"),
        ("AAA_FIRST", "invoice_number", "second message"),
        ("MMM_MIDDLE", "taxes", "tax discrepancy"),
        ("ZZZ_LAST", "grand_total", "grand total mismatch"),
    ]


def test_ruleset_version_is_frozen_by_default_and_customisable() -> None:
    ctx = _context()

    default = ValidationEngine(RuleRegistry()).run(ctx)
    custom_engine = ValidationEngine(RuleRegistry(), ruleset_version="rules/custom")
    custom = custom_engine.run(ctx)

    assert RULESET_VERSION == "rules/v1"
    assert default.ruleset_version == "rules/v1"
    assert custom.ruleset_version == "rules/custom"
    assert custom_engine.ruleset_version == "rules/custom"


# --- Tolerance boundary (synthetic rule over ctx.config) ---------------------


@pytest.mark.parametrize(
    ("amount", "tolerance", "expected_passed"),
    [
        (Decimal("100.00"), Decimal("0.01"), True),
        (Decimal("100.01"), Decimal("0.01"), True),
        (Decimal("100.02"), Decimal("0.01"), False),
        (Decimal("99.99"), Decimal("0.01"), True),
        (Decimal("99.98"), Decimal("0.01"), False),
        (Decimal("100.02"), Decimal("0.05"), True),
        (Decimal("100.06"), Decimal("0.05"), False),
    ],
)
def test_amount_tolerance_boundary(
    amount: Decimal, tolerance: Decimal, expected_passed: bool
) -> None:
    registry = RuleRegistry()
    registry.register(AmountToleranceRule())
    extraction = InvoiceExtraction(grand_total=Money(amount=amount))
    ctx = _context(
        extraction=extraction,
        config=ValidationConfig(amount_tolerance=tolerance),
    )

    result = ValidationEngine(registry).run(ctx)

    assert result.passed is expected_passed
    if expected_passed:
        assert result.issues == []
    else:
        assert [issue.code for issue in result.issues] == ["AMOUNT_OUT_OF_TOLERANCE"]


# --- No LLM/provider imports --------------------------------------------------


def test_engine_import_does_not_load_llm_provider_modules() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import backend.validation.engine, sys; "
            "assert not any('infrastructure.ai' in m for m in sys.modules)",
        ],
        cwd=repo_root,
        shell=False,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert completed.returncode == 0, completed.stderr
