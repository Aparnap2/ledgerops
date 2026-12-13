"""Pure ROI math (T-5.2, spec §14.2/§14.3): hand-computed worked examples."""

import json
from decimal import Decimal
from typing import Any, cast

import pytest

from backend.application.metrics.roi import (
    RoiInputs,
    compute_roi,
    inputs_to_jsonable,
    to_jsonable,
)

pytestmark = pytest.mark.unit


def _worked_inputs(**overrides: Any) -> RoiInputs:
    """Example (a) inputs with per-test overrides."""
    values: dict[str, Any] = {
        "baseline_minutes_per_doc": Decimal("30"),
        "pilot_minutes_per_doc": Decimal("12"),
        "monthly_volume": 1000,
        "labor_cents_per_hour": 6000,
        "recurring_software_cost_cents": 50000,
        "implementation_cost_cents": 200000,
        "avoided_rework_cents": 10000,
        "overtime_avoided_cents": 5000,
    }
    values.update(overrides)
    return RoiInputs(**values)


def test_worked_example_roi_and_payback() -> None:
    """(a) Tb=30, Tp=12, N=1000: 18 min saved, 300 h, benefit 1_760_000c."""
    result = compute_roi(_worked_inputs())

    assert result["minutes_saved_per_doc"] == Decimal("18")
    assert result["capacity_hours_released_per_month"] == Decimal("300.0000")
    assert result["capacity_value_cents"] == 1_800_000
    # Cash: 10_000 + 5_000 - 50_000. Capacity value is NOT cash.
    assert result["cash_savings_cents"] == -35_000
    # §14.3 benefit: 1_800_000 + 10_000 - 50_000 (overtime not in benefit).
    assert result["monthly_benefit_cents"] == 1_760_000
    # 1_760_000 / 50_000 * 100 = 3520.00; 200_000 / 1_760_000 rounds 0.11.
    assert result["roi_percent"] == Decimal("3520.00")
    assert result["payback_months"] == Decimal("0.11")


def test_nil_volume_has_no_capacity_and_negative_benefit() -> None:
    """(b) N=0: no hours/capacity, cash and benefit from avoided sums only."""
    result = compute_roi(_worked_inputs(monthly_volume=0))

    assert result["minutes_saved_per_doc"] == Decimal("18")
    assert result["capacity_hours_released_per_month"] == Decimal("0.0000")
    assert result["capacity_value_cents"] == 0
    assert result["cash_savings_cents"] == 15_000 - 50_000
    assert result["monthly_benefit_cents"] == 0 + 10_000 - 50_000
    assert result["roi_percent"] == Decimal("-80.00")
    assert result["payback_months"] is None


def test_pilot_slower_than_baseline_is_negative_throughout() -> None:
    """(c) Tp > Tb: negative saved minutes, hours, capacity and benefit."""
    result = compute_roi(
        _worked_inputs(
            baseline_minutes_per_doc=Decimal("12"),
            pilot_minutes_per_doc=Decimal("30"),
        )
    )

    assert result["minutes_saved_per_doc"] == Decimal("-18")
    assert result["capacity_hours_released_per_month"] == Decimal("-300.0000")
    assert result["capacity_value_cents"] == -1_800_000
    assert result["cash_savings_cents"] == -35_000
    assert result["monthly_benefit_cents"] == -1_840_000
    assert result["roi_percent"] == Decimal("-3680.00")
    assert result["payback_months"] is None


def test_zero_recurring_cost_roi_is_none_and_zero_implementation_pays_back_now() -> None:
    """(d) recurring=0 -> roi_percent None; implementation=0 -> payback 0.00."""
    result = compute_roi(
        _worked_inputs(recurring_software_cost_cents=0, implementation_cost_cents=0)
    )

    assert result["capacity_value_cents"] == 1_800_000
    assert result["cash_savings_cents"] == 15_000
    assert result["monthly_benefit_cents"] == 1_810_000
    assert result["roi_percent"] is None
    assert result["payback_months"] == Decimal("0.00")


def test_capacity_and_cash_are_separate_keys() -> None:
    """(e) Hours released and cash savings never share a key or a value."""
    result = compute_roi(_worked_inputs())
    jsonable = to_jsonable(result)

    for key in (
        "capacity_hours_released_per_month",
        "capacity_value_cents",
        "cash_savings_cents",
        "monthly_benefit_cents",
    ):
        assert key in result
        assert key in jsonable
    assert result["capacity_value_cents"] != result["cash_savings_cents"]
    assert jsonable["capacity_value_cents"] == 1_800_000
    assert jsonable["cash_savings_cents"] == -35_000


def test_to_jsonable_is_json_safe_decimal_strings() -> None:
    jsonable = to_jsonable(compute_roi(_worked_inputs()))

    assert jsonable == {
        "minutes_saved_per_doc": "18",
        "capacity_hours_released_per_month": "300.0000",
        "capacity_value_cents": 1_800_000,
        "cash_savings_cents": -35_000,
        "monthly_benefit_cents": 1_760_000,
        "roi_percent": "3520.00",
        "payback_months": "0.11",
    }
    assert json.loads(json.dumps(jsonable)) == jsonable
    assert all(isinstance(value, (str, int)) or value is None for value in jsonable.values())
    assert not any(isinstance(value, float) for value in jsonable.values())


def test_inputs_to_jsonable_stores_decimal_strings_verbatim() -> None:
    inputs = _worked_inputs(
        baseline_minutes_per_doc=Decimal("30.00"), pilot_minutes_per_doc=Decimal("12.50")
    )

    assert inputs_to_jsonable(inputs) == {
        "baseline_minutes_per_doc": "30.00",
        "pilot_minutes_per_doc": "12.50",
        "monthly_volume": 1000,
        "labor_cents_per_hour": 6000,
        "recurring_software_cost_cents": 50000,
        "implementation_cost_cents": 200000,
        "avoided_rework_cents": 10000,
        "overtime_avoided_cents": 5000,
    }


def test_fractional_minutes_round_hours_then_value_capacity() -> None:
    """1 doc saving 1 minute: 0.0167 h (4dp), valued then rounded to cents."""
    result = compute_roi(
        _worked_inputs(
            baseline_minutes_per_doc=Decimal("13"),
            pilot_minutes_per_doc=Decimal("12"),
            monthly_volume=1,
            recurring_software_cost_cents=0,
            implementation_cost_cents=0,
            avoided_rework_cents=0,
            overtime_avoided_cents=0,
        )
    )

    assert result["capacity_hours_released_per_month"] == Decimal("0.0167")
    # 0.0167 h * 6000c = 100.2c -> 100c nearest cent.
    assert result["capacity_value_cents"] == 100


@pytest.mark.parametrize(
    "override",
    [
        {"monthly_volume": -1},
        {"labor_cents_per_hour": -1},
        {"recurring_software_cost_cents": -1},
        {"implementation_cost_cents": -1},
        {"avoided_rework_cents": -1},
        {"overtime_avoided_cents": -1},
        {"baseline_minutes_per_doc": Decimal("-1")},
        {"pilot_minutes_per_doc": Decimal("NaN")},
    ],
)
def test_invalid_inputs_raise_value_error(override: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        _worked_inputs(**override)


def test_float_minutes_are_rejected() -> None:
    with pytest.raises(TypeError):
        _worked_inputs(baseline_minutes_per_doc=cast(Decimal, 30.0))
