# LedgerOps ROI Model

_Purpose: the exact formulas as implemented, so pilot numbers can be
recomputed by hand. Code: `backend/application/metrics/roi.py` (pure
Decimal functions), persistence `backend/application/metrics/snapshots.py`,
endpoint `POST/GET /api/metrics/snapshots` (`apps/api/routes/metrics.py`).
Spec basis: §14.2/§14.3. Worked examples are the hand-computed cases in
`tests/unit/test_roi_metrics.py`._

## Inputs (`RoiInputs`, frozen dataclass)

Minutes are `Decimal` (floats/bools rejected); money/counts are
non-negative `int` cents/counts (negatives, NaN/inf rejected).

`baseline_minutes_per_doc`, `pilot_minutes_per_doc`, `monthly_volume`,
`labor_cents_per_hour`, `recurring_software_cost_cents`,
`implementation_cost_cents=0`, `avoided_rework_cents=0`,
`overtime_avoided_cents=0`.

## Formulas (as implemented in `compute_roi`)

```
minutes_saved_per_doc              = baseline − pilot
capacity_hours_released_per_month  = monthly_volume × minutes_saved / 60     (§14.3 Time Released = N×(Tb−Tp)/60)
capacity_value_cents               = capacity_hours × labor_cents_per_hour   (rounded to nearest cent)
cash_savings_cents                 = avoided_rework + overtime_avoided − recurring
monthly_benefit_cents              = capacity_value + avoided_rework − recurring   (§14.3; overtime NOT in benefit)
roi_percent                        = monthly_benefit / recurring × 100      (None when recurring = 0)
payback_months                     = implementation_cost / monthly_benefit  (None when benefit ≤ 0)
```

**Capacity vs cash separation is structural:** `capacity_value_cents` and
`cash_savings_cents` are always distinct keys. Released hours are valued
at the labor rate as redeployed-capacity value; cash only counts avoided
rework + avoided overtime − recurring software cost. Spec §14.3 is
followed exactly for the benefit figure, so overtime appears in cash
savings only, never double-counted in benefit.

**Quantization (ROUND_HALF_UP):** capacity hours to 4 dp; capacity value
derived from those *quantized* hours, then to nearest cent; `roi_percent`
and `payback_months` to 2 dp. Negative zero normalized to positive zero.
Outputs are `Decimal` for minutes/hours/percent/payback, `int` cents for
money; `to_jsonable` renders Decimals as strings (never binary floats) for
storage/API JSON.

**Undefined cases:** recurring cost 0 → `roi_percent = None` (undefined,
not 0/inf). Benefit ≤ 0 → `payback_months = None` (never recovered, even
at implementation cost 0; benefit > 0 with cost 0 → `0.00`). **Nil
volume is not an error:** `monthly_volume = 0` → hours/capacity 0, cash =
avoided sums − recurring, ROI/payback computed from that (typically
negative) benefit; nothing divides by volume.

**Slower-than-baseline** pilot times flow through as negatives (negative
minutes/hours/capacity/benefit) — the model does not clamp to zero.

## Worked examples (from `tests/unit/test_roi_metrics.py`)

Base inputs: Tb=`30`, Tp=`12`, N=`1000`, labor=`6000`¢/h,
recurring=`50000`¢, implementation=`200000`¢, rework=`10000`¢,
overtime=`5000`¢.

| Case | minutes_saved | hours/mo | capacity_value¢ | cash¢ | benefit¢ | roi% | payback |
|---|---|---|---|---|---|---|---|
| (a) worked example | 18 | 300.0000 | 1,800,000 | −35,000 | 1,760,000 | 3520.00 | 0.11 |
| (b) N=0 (nil volume) | 18 | 0.0000 | 0 | −35,000 | −40,000 | −80.00 | None |
| (c) Tp>Tb (12 vs 30 swapped) | −18 | −300.0000 | −1,800,000 | −35,000 | −1,840,000 | −3680.00 | None |
| (d) recurring=0, impl=0 | 18 | 300.0000 | 1,800,000 | 15,000 | 1,810,000 | None | 0.00 |
| fractional: 1 doc × 1 min, recurring=0 | 1 | 0.0167 | 100 (0.0167×6000=100.2→100) | — | — | — | — |

## Snapshot persistence

`metric_snapshots` (migration `0028`) freezes per tenant+period:
`metrics` (dashboard summary JSON), `roi` (JSON-safe outputs),
`baseline` (ROI inputs verbatim, decimal strings). Creation writes a
`metric_snapshot.created` audit event in the caller's transaction.

**Consistency:** the dashboard summary is several aggregate queries
(`backend/application/metrics/dashboard.py`). Snapshot creation reads it
through a dedicated **REPEATABLE READ** transaction
(`snapshots._get_summary_repeatable_read`: short-lived engine,
`SET TRANSACTION ISOLATION LEVEL REPEATABLE READ` first, tenant RLS
context set) so all queries observe one DB snapshot; the frozen row is
then inserted in the caller's transaction. The live
`GET /api/dashboard/summary` stays READ COMMITTED — point-in-time
display, not a frozen record (D1 follow-up fix, `5e740ea`).

Dashboard semantics the snapshot captures: document counts by every
status (0-filled), `awaiting_review` = `REVIEW_REQUIRED` count, open
exceptions = not RESOLVED/DISMISSED by severity, overdue tasks = not
DONE/CANCELLED with `due_at` in the past, client readiness over mandatory
template items (satisfied = RECEIVED/UNDER_REVIEW/ACCEPTED/WAIVED;
`percent_satisfied = round(satisfied/total, 4)` or null), processing
stats over SUCCEEDED runs with both timestamps (nearest-rank p95).

## What this model is not

It does not measure extraction accuracy, routing accuracy, exception/
rework rates, throughput, SLA adherence or cost-per-document (spec
§14.2 core metrics) by itself — those are pilot measurements (see
[PILOT_PLAN.md](PILOT_PLAN.md)) whose *time* inputs feed this model.
Hours released must never be reported as cash saved.
