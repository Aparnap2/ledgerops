"""ROI calculations (T-5.2, spec §14.2/§14.3).

Pure Decimal math — no floats anywhere in this module. Inputs are a
frozen dataclass of per-document minutes (``Decimal``) and integer-cent
amounts; ``compute_roi`` reduces them to a plain ``dict``.

Representation (frozen):

- ``compute_roi`` returns ``dict[str, Decimal | int | None]``:
  ``Decimal`` for ``minutes_saved_per_doc`` (spec §14.2 "Time saved =
  Baseline time - pilot time"), ``capacity_hours_released_per_month``
  (§14.3 ``Time Released = N x (Tb - Tp) / 60``), ``roi_percent`` and
  ``payback_months``; ``int`` cents for ``capacity_value_cents``,
  ``cash_savings_cents`` and ``monthly_benefit_cents``; ``None`` where a
  figure is undefined (see below).
- ``to_jsonable`` (alias ``roi_to_jsonable``) converts that dict into
  the JSON-safe form stored in the ``roi`` JSONB column and returned by
  the API: Decimals become strings (money/decimal strings, never binary
  floats), ints stay ints, ``None`` stays ``None``.
- Quantization: capacity hours to 4 decimal places (ROUND_HALF_UP);
  ``capacity_value_cents`` to the nearest cent (ROUND_HALF_UP) derived
  from those quantized hours; ``roi_percent`` and ``payback_months``
  to 2 decimal places (ROUND_HALF_UP). Negative zeroes are normalized
  to positive zero.
- ``roi_percent`` is ``None`` when the recurring cost is 0 (division
  by zero is undefined, not 0 or infinity).
- ``payback_months`` is ``None`` when the monthly benefit is <= 0 —
  the implementation cost is never recovered, even when it is 0.
  Otherwise it is ``implementation_cost_cents / monthly_benefit_cents``
  at 2dp, so an implementation cost of 0 yields ``Decimal("0.00")``.
- Nil volume (``monthly_volume == 0``) is not an error and nothing
  divides by volume: hours and capacity value are 0, cash savings are
  ``avoided_rework + overtime_avoided - recurring``, and ROI/payback
  are computed from that (typically negative) benefit.

Capacity is not cash (spec §14.3: "Hours released are not
automatically cash savings"): ``capacity_value_cents`` values the
redeployed hours at the labor rate, while ``cash_savings_cents`` only
counts avoided rework and avoided overtime minus the recurring
software cost. The two are always separate keys. ``monthly_benefit_cents``
follows §14.3 exactly — ``Redeployed Labor Value + Avoided Rework Cost
- Recurring Software Cost`` — so overtime avoided is in cash savings
only, never in the benefit figure.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

__all__ = [
    "RoiInputs",
    "compute_roi",
    "inputs_to_jsonable",
    "roi_to_jsonable",
    "to_jsonable",
]

_HOURS_QUANTUM = Decimal("0.0001")
_PERCENT_QUANTUM = Decimal("0.01")
_PAYBACK_QUANTUM = Decimal("0.01")
_CENT_QUANTUM = Decimal("1")


def _coerce_minutes(name: str, value: object) -> Decimal:
    """Return ``value`` as a finite, non-negative ``Decimal`` of minutes."""
    if isinstance(value, bool):
        raise TypeError(f"{name} must be a Decimal number of minutes, not a boolean")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        raise TypeError(
            f"{name} must be a Decimal (decimal string on the wire), not a float: {value!r}"
        )
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be a Decimal number of minutes, got {type(value).__name__}")
    if not value.is_finite():
        raise ValueError(f"{name} must be finite, got {value}")
    if value < 0:
        raise ValueError(f"{name} must be >= 0, got {value}")
    return value


def _coerce_cents(name: str, value: object) -> int:
    """Return ``value`` as a non-negative ``int`` (count or cents)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, got {type(value).__name__}")
    if value < 0:
        raise ValueError(f"{name} must be >= 0, got {value}")
    return value


@dataclass(frozen=True)
class RoiInputs:
    """Baseline/pilot ROI inputs. Minutes are Decimals; money is int cents."""

    baseline_minutes_per_doc: Decimal
    pilot_minutes_per_doc: Decimal
    monthly_volume: int
    labor_cents_per_hour: int
    recurring_software_cost_cents: int
    implementation_cost_cents: int = 0
    avoided_rework_cents: int = 0
    overtime_avoided_cents: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "baseline_minutes_per_doc",
            _coerce_minutes("baseline_minutes_per_doc", self.baseline_minutes_per_doc),
        )
        object.__setattr__(
            self,
            "pilot_minutes_per_doc",
            _coerce_minutes("pilot_minutes_per_doc", self.pilot_minutes_per_doc),
        )
        object.__setattr__(
            self, "monthly_volume", _coerce_cents("monthly_volume", self.monthly_volume)
        )
        object.__setattr__(
            self,
            "labor_cents_per_hour",
            _coerce_cents("labor_cents_per_hour", self.labor_cents_per_hour),
        )
        object.__setattr__(
            self,
            "recurring_software_cost_cents",
            _coerce_cents("recurring_software_cost_cents", self.recurring_software_cost_cents),
        )
        object.__setattr__(
            self,
            "implementation_cost_cents",
            _coerce_cents("implementation_cost_cents", self.implementation_cost_cents),
        )
        object.__setattr__(
            self,
            "avoided_rework_cents",
            _coerce_cents("avoided_rework_cents", self.avoided_rework_cents),
        )
        object.__setattr__(
            self,
            "overtime_avoided_cents",
            _coerce_cents("overtime_avoided_cents", self.overtime_avoided_cents),
        )


def _quantize(value: Decimal, quantum: Decimal) -> Decimal:
    quantized = value.quantize(quantum, rounding=ROUND_HALF_UP)
    return abs(quantized) if quantized == 0 else quantized


def compute_roi(inputs: RoiInputs) -> dict[str, Decimal | int | None]:
    """Compute the §14.3 ROI figures from ``inputs`` (pure, Decimal-exact).

    Returns the dict documented in the module docstring: Decimal
    minutes/hours/percent/payback, int cents for capacity value, cash
    savings and monthly benefit, ``None`` for an undefined ROI percent
    (recurring cost 0) or payback (benefit <= 0).
    """
    minutes_saved = inputs.baseline_minutes_per_doc - inputs.pilot_minutes_per_doc
    capacity_hours = _quantize(
        Decimal(inputs.monthly_volume) * minutes_saved / Decimal(60), _HOURS_QUANTUM
    )
    capacity_value_cents = int(
        (capacity_hours * Decimal(inputs.labor_cents_per_hour)).quantize(
            _CENT_QUANTUM, rounding=ROUND_HALF_UP
        )
    )
    cash_savings_cents = (
        inputs.avoided_rework_cents
        + inputs.overtime_avoided_cents
        - inputs.recurring_software_cost_cents
    )
    monthly_benefit_cents = (
        capacity_value_cents + inputs.avoided_rework_cents - inputs.recurring_software_cost_cents
    )
    roi_percent: Decimal | None
    if inputs.recurring_software_cost_cents == 0:
        roi_percent = None
    else:
        roi_percent = _quantize(
            Decimal(monthly_benefit_cents)
            * Decimal(100)
            / Decimal(inputs.recurring_software_cost_cents),
            _PERCENT_QUANTUM,
        )
    payback_months: Decimal | None
    if monthly_benefit_cents <= 0:
        payback_months = None
    else:
        payback_months = _quantize(
            Decimal(inputs.implementation_cost_cents) / Decimal(monthly_benefit_cents),
            _PAYBACK_QUANTUM,
        )
    result: dict[str, Decimal | int | None] = {
        "minutes_saved_per_doc": minutes_saved,
        "capacity_hours_released_per_month": capacity_hours,
        "capacity_value_cents": capacity_value_cents,
        "cash_savings_cents": cash_savings_cents,
        "monthly_benefit_cents": monthly_benefit_cents,
        "roi_percent": roi_percent,
        "payback_months": payback_months,
    }
    return result


def to_jsonable(roi: Mapping[str, Decimal | int | None]) -> dict[str, str | int | None]:
    """Convert a ``compute_roi`` dict into its JSON-safe stored form."""
    return {key: str(value) if isinstance(value, Decimal) else value for key, value in roi.items()}


roi_to_jsonable = to_jsonable


def inputs_to_jsonable(inputs: RoiInputs) -> dict[str, str | int]:
    """Serialize ROI inputs verbatim (decimal strings, int cents/counts)."""
    return {
        "baseline_minutes_per_doc": str(inputs.baseline_minutes_per_doc),
        "pilot_minutes_per_doc": str(inputs.pilot_minutes_per_doc),
        "monthly_volume": inputs.monthly_volume,
        "labor_cents_per_hour": inputs.labor_cents_per_hour,
        "recurring_software_cost_cents": inputs.recurring_software_cost_cents,
        "implementation_cost_cents": inputs.implementation_cost_cents,
        "avoided_rework_cents": inputs.avoided_rework_cents,
        "overtime_avoided_cents": inputs.overtime_avoided_cents,
    }
