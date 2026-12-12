"use client";

import { useState } from "react";

import { useSession } from "@/components/AuthGate";
import {
  EmptyState,
  ErrorAlert,
  formatDateTime,
  GhostButton,
  LoadingState,
  PrimaryButton,
} from "@/components/ui";
import { errorMessage, isApiError } from "@/lib/api/errors";
import {
  type MetricSnapshotCreateRequest,
  type MetricSnapshotOut,
  useCreateMetricSnapshot,
  useMetricSnapshot,
  useMetricSnapshots,
} from "@/lib/api/hooks";
import { formatCentsValue, formatDecimalValue, formatIntegerValue } from "@/lib/money";

const inputClass =
  "w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-400 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40 disabled:opacity-60";

const DECIMAL_INPUT_RE = /^(?:\d+(?:\.\d*)?|\.\d+)$/;
const INTEGER_INPUT_RE = /^\d+$/;

function asRecord(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function withSuffix(formatted: string, suffix: string): string {
  return formatted === "—" ? formatted : `${formatted} ${suffix}`;
}

function roiPercentLabel(snapshot: MetricSnapshotOut): string {
  const formatted = formatDecimalValue(snapshot.roi.roi_percent);
  return formatted === "—" ? "—" : `${formatted}%`;
}

function paybackLabel(snapshot: MetricSnapshotOut): string {
  return withSuffix(formatDecimalValue(snapshot.roi.payback_months), "months");
}

function DefinitionRows({ rows }: { rows: [string, string][] }) {
  return (
    <dl className="grid gap-x-6 gap-y-3 text-sm sm:grid-cols-2">
      {rows.map(([label, value]) => (
        <div key={label}>
          <dt className="text-slate-400">{label}</dt>
          <dd className="mt-0.5 font-medium text-slate-100">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function SnapshotDetail({ snapshot }: { snapshot: MetricSnapshotOut }) {
  const roi = snapshot.roi;
  const baseline = snapshot.baseline;
  const metrics = asRecord(snapshot.metrics);
  const metricDocuments = asRecord(metrics.documents);
  const metricExceptions = asRecord(metrics.open_exceptions);
  const metricProcessing = asRecord(metrics.processing);

  const metricRows: [string, string][] = [];
  if (typeof metrics.generated_at === "string") {
    metricRows.push(["Generated at", formatDateTime(metrics.generated_at)]);
  }
  if (typeof metricDocuments.total === "number") {
    metricRows.push(["Total documents", String(metricDocuments.total)]);
  }
  if (typeof metrics.awaiting_review === "number") {
    metricRows.push(["Awaiting review", String(metrics.awaiting_review)]);
  }
  if (typeof metricExceptions.total === "number") {
    metricRows.push(["Open exceptions", String(metricExceptions.total)]);
  }
  if (typeof metrics.overdue_tasks === "number") {
    metricRows.push(["Overdue tasks", String(metrics.overdue_tasks)]);
  }
  if (typeof metricProcessing.runs_succeeded === "number") {
    metricRows.push(["Succeeded processing runs", String(metricProcessing.runs_succeeded)]);
  }
  if (
    typeof metricProcessing.avg_duration_seconds === "number" ||
    metricProcessing.avg_duration_seconds === null
  ) {
    metricRows.push([
      "Average processing duration (seconds)",
      formatDecimalValue(metricProcessing.avg_duration_seconds),
    ]);
  }
  if (
    typeof metricProcessing.p95_duration_seconds === "number" ||
    metricProcessing.p95_duration_seconds === null
  ) {
    metricRows.push([
      "P95 processing duration (seconds)",
      formatDecimalValue(metricProcessing.p95_duration_seconds),
    ]);
  }

  return (
    <section
      aria-labelledby="snapshot-detail-heading"
      className="space-y-6 rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-4"
    >
      <div>
        <h2 id="snapshot-detail-heading" className="text-base font-semibold text-slate-100">
          Snapshot detail
        </h2>
        <p className="mt-1 text-sm text-slate-400">
          {snapshot.period_start} → {snapshot.period_end} · Created{" "}
          {formatDateTime(snapshot.created_at)}
        </p>
      </div>

      <div className="space-y-3">
        <h3 className="text-sm font-semibold text-slate-100">ROI summary</h3>
        <DefinitionRows
          rows={[
            ["ROI percent", roiPercentLabel(snapshot)],
            ["Payback period", paybackLabel(snapshot)],
            ["Monthly benefit", formatCentsValue(roi.monthly_benefit_cents)],
            [
              "Minutes saved per doc",
              withSuffix(formatDecimalValue(roi.minutes_saved_per_doc), "min"),
            ],
          ]}
        />
      </div>

      <div className="space-y-3 rounded-lg border border-slate-800 bg-slate-950/50 p-4">
        <h3 className="text-sm font-semibold text-slate-100">
          Capacity released (not cash savings)
        </h3>
        <p className="text-sm text-slate-400">
          Redeployed hours valued at the labor rate. Capacity is not automatically cash — it is
          reported separately from cash savings below.
        </p>
        <DefinitionRows
          rows={[
            [
              "Capacity hours released per month",
              withSuffix(formatDecimalValue(roi.capacity_hours_released_per_month), "hours"),
            ],
            ["Capacity value", formatCentsValue(roi.capacity_value_cents)],
          ]}
        />
      </div>

      <div className="space-y-3 rounded-lg border border-slate-800 bg-slate-950/50 p-4">
        <h3 className="text-sm font-semibold text-slate-100">Cash savings</h3>
        <p className="text-sm text-slate-400">
          Avoided rework and avoided overtime, minus the recurring software cost. Monthly benefit
          above combines capacity value with avoided rework (per spec §14.3) and is not cash.
        </p>
        <DefinitionRows rows={[["Cash savings", formatCentsValue(roi.cash_savings_cents)]]} />
      </div>

      <div className="space-y-3">
        <h3 className="text-sm font-semibold text-slate-100">Baseline inputs</h3>
        <DefinitionRows
          rows={[
            [
              "Baseline minutes per doc",
              withSuffix(formatDecimalValue(baseline.baseline_minutes_per_doc), "min"),
            ],
            [
              "Pilot minutes per doc",
              withSuffix(formatDecimalValue(baseline.pilot_minutes_per_doc), "min"),
            ],
            ["Monthly volume", formatIntegerValue(baseline.monthly_volume)],
            ["Labor rate", withSuffix(formatCentsValue(baseline.labor_cents_per_hour), "/ hour")],
            [
              "Recurring software cost",
              withSuffix(formatCentsValue(baseline.recurring_software_cost_cents), "/ month"),
            ],
            ["Implementation cost", formatCentsValue(baseline.implementation_cost_cents)],
            ["Avoided rework", formatCentsValue(baseline.avoided_rework_cents)],
            ["Overtime avoided", formatCentsValue(baseline.overtime_avoided_cents)],
          ]}
        />
      </div>

      <div className="space-y-3">
        <h3 className="text-sm font-semibold text-slate-100">Dashboard metrics at snapshot time</h3>
        {metricRows.length === 0 ? (
          <p className="text-sm text-slate-400">
            No dashboard metrics were frozen in this snapshot.
          </p>
        ) : (
          <DefinitionRows rows={metricRows} />
        )}
      </div>
    </section>
  );
}

export default function ReportsPage() {
  const session = useSession();
  const canManage = session.tenant.permissions.includes("manage_firm");

  const [periodStart, setPeriodStart] = useState("");
  const [periodEnd, setPeriodEnd] = useState("");
  const [baselineMinutes, setBaselineMinutes] = useState("");
  const [pilotMinutes, setPilotMinutes] = useState("");
  const [monthlyVolume, setMonthlyVolume] = useState("");
  const [laborCents, setLaborCents] = useState("");
  const [recurringCents, setRecurringCents] = useState("");
  const [implementationCents, setImplementationCents] = useState("");
  const [avoidedReworkCents, setAvoidedReworkCents] = useState("");
  const [overtimeAvoidedCents, setOvertimeAvoidedCents] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const [formRequestId, setFormRequestId] = useState<string | null>(null);
  const [createdMessage, setCreatedMessage] = useState<string | null>(null);
  const [selectedSnapshotId, setSelectedSnapshotId] = useState("");

  const listQuery = useMetricSnapshots();
  const snapshots = listQuery.data?.pages.flatMap((page) => page.items) ?? [];
  const detailQuery = useMetricSnapshot(selectedSnapshotId);
  const createSnapshot = useCreateMetricSnapshot();

  const forbidden =
    listQuery.isError && isApiError(listQuery.error) && listQuery.error.status === 403;
  const nextPageFailed = listQuery.isError && listQuery.data !== undefined;

  const validateForm = (): string | null => {
    if (!periodStart || !periodEnd) return "Period start and period end are required.";
    if (periodEnd < periodStart) return "Period end must be on or after period start.";
    if (!DECIMAL_INPUT_RE.test(baselineMinutes.trim())) {
      return "Baseline minutes per doc must be a decimal number (e.g. 12.5).";
    }
    if (!DECIMAL_INPUT_RE.test(pilotMinutes.trim())) {
      return "Pilot minutes per doc must be a decimal number (e.g. 7.25).";
    }
    if (!INTEGER_INPUT_RE.test(monthlyVolume.trim())) {
      return "Monthly volume must be a whole number of documents.";
    }
    if (!INTEGER_INPUT_RE.test(laborCents.trim())) {
      return "Labor cents per hour must be a whole number of cents.";
    }
    if (!INTEGER_INPUT_RE.test(recurringCents.trim())) {
      return "Recurring software cost cents must be a whole number of cents.";
    }
    const optionals: [string, string][] = [
      ["Implementation cost cents", implementationCents],
      ["Avoided rework cents", avoidedReworkCents],
      ["Overtime avoided cents", overtimeAvoidedCents],
    ];
    for (const [label, value] of optionals) {
      if (value.trim() && !INTEGER_INPUT_RE.test(value.trim())) {
        return `${label} must be a whole number of cents.`;
      }
    }
    return null;
  };

  const optionalCents = (value: string): number => (value.trim() ? Number(value.trim()) : 0);

  const handleCreate = () => {
    setFormError(null);
    setFormRequestId(null);
    setCreatedMessage(null);
    const validationError = validateForm();
    if (validationError) {
      setFormError(validationError);
      return;
    }
    const payload: MetricSnapshotCreateRequest = {
      period_start: periodStart,
      period_end: periodEnd,
      // Minutes travel as decimal strings verbatim — never parsed to float.
      baseline_minutes_per_doc: baselineMinutes.trim(),
      pilot_minutes_per_doc: pilotMinutes.trim(),
      monthly_volume: Number(monthlyVolume.trim()),
      labor_cents_per_hour: Number(laborCents.trim()),
      recurring_software_cost_cents: Number(recurringCents.trim()),
      implementation_cost_cents: optionalCents(implementationCents),
      avoided_rework_cents: optionalCents(avoidedReworkCents),
      overtime_avoided_cents: optionalCents(overtimeAvoidedCents),
    };
    createSnapshot.mutate(payload, {
      onSuccess: (created) => {
        setCreatedMessage(`Snapshot created for ${created.period_start} to ${created.period_end}.`);
        setSelectedSnapshotId(created.id);
      },
      onError: (error) => {
        setFormError(errorMessage(error, "Could not create this snapshot."));
        setFormRequestId(isApiError(error) ? error.requestId : null);
      },
    });
  };

  const field = (
    id: string,
    label: string,
    value: string,
    onChange: (value: string) => void,
    props: { type?: string; placeholder?: string; inputMode?: "decimal" | "numeric" } = {},
  ) => (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block text-sm font-medium text-slate-200">
        {label}
      </label>
      <input
        id={id}
        type={props.type ?? "text"}
        inputMode={props.inputMode}
        placeholder={props.placeholder}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        className={inputClass}
      />
    </div>
  );

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-white">Reports</h1>
        <p className="mt-1 text-sm text-slate-400">
          Frozen metric snapshots with baseline-vs-pilot ROI. Capacity released is reported
          separately from cash savings.
        </p>
      </div>

      {canManage ? (
        <section
          aria-labelledby="create-snapshot-heading"
          className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-4"
        >
          <h2 id="create-snapshot-heading" className="text-base font-semibold text-slate-100">
            Create snapshot
          </h2>
          {createdMessage ? (
            <p role="status" className="text-sm text-emerald-300">
              {createdMessage}
            </p>
          ) : null}
          {formError ? <ErrorAlert message={formError} requestId={formRequestId} /> : null}
          <form
            className="space-y-4"
            onSubmit={(event) => {
              event.preventDefault();
              handleCreate();
            }}
          >
            <div className="grid gap-4 sm:grid-cols-2">
              {field("snapshot-period-start", "Period start", periodStart, setPeriodStart, {
                type: "date",
              })}
              {field("snapshot-period-end", "Period end", periodEnd, setPeriodEnd, {
                type: "date",
              })}
              {field(
                "snapshot-baseline-minutes",
                "Baseline minutes per doc",
                baselineMinutes,
                setBaselineMinutes,
                { placeholder: "e.g. 12.5", inputMode: "decimal" },
              )}
              {field(
                "snapshot-pilot-minutes",
                "Pilot minutes per doc",
                pilotMinutes,
                setPilotMinutes,
                { placeholder: "e.g. 7.25", inputMode: "decimal" },
              )}
              {field("snapshot-monthly-volume", "Monthly volume", monthlyVolume, setMonthlyVolume, {
                placeholder: "Documents per month",
                inputMode: "numeric",
              })}
              {field("snapshot-labor-cents", "Labor cents per hour", laborCents, setLaborCents, {
                placeholder: "e.g. 6000",
                inputMode: "numeric",
              })}
              {field(
                "snapshot-recurring-cents",
                "Recurring software cost cents",
                recurringCents,
                setRecurringCents,
                { placeholder: "per month", inputMode: "numeric" },
              )}
            </div>
            <div className="grid gap-4 sm:grid-cols-3">
              {field(
                "snapshot-implementation-cents",
                "Implementation cost cents (optional)",
                implementationCents,
                setImplementationCents,
                { placeholder: "0", inputMode: "numeric" },
              )}
              {field(
                "snapshot-rework-cents",
                "Avoided rework cents (optional)",
                avoidedReworkCents,
                setAvoidedReworkCents,
                { placeholder: "0", inputMode: "numeric" },
              )}
              {field(
                "snapshot-overtime-cents",
                "Overtime avoided cents (optional)",
                overtimeAvoidedCents,
                setOvertimeAvoidedCents,
                { placeholder: "0", inputMode: "numeric" },
              )}
            </div>
            <p className="text-xs text-slate-500">
              Money fields are entered in cents. Minutes are sent as decimal strings so the ROI math
              stays exact.
            </p>
            <PrimaryButton type="submit" disabled={createSnapshot.isPending}>
              {createSnapshot.isPending ? "Creating snapshot…" : "Create snapshot"}
            </PrimaryButton>
          </form>
        </section>
      ) : (
        <p className="text-sm text-slate-400">
          Your role cannot create snapshots (requires the manage firm permission). You can still
          view existing snapshots if your role can review documents.
        </p>
      )}

      {listQuery.isPending ? (
        <LoadingState label="Loading snapshots…" />
      ) : listQuery.isError && !listQuery.data ? (
        forbidden ? (
          <EmptyState
            title="Reports unavailable for your role"
            description="Viewing metric snapshots requires the review documents permission, which your role does not have."
          />
        ) : (
          <div className="space-y-4">
            <ErrorAlert
              message={errorMessage(listQuery.error, "Could not load metric snapshots.")}
              requestId={isApiError(listQuery.error) ? listQuery.error.requestId : null}
            />
            <GhostButton onClick={() => listQuery.refetch()}>Try again</GhostButton>
          </div>
        )
      ) : snapshots.length === 0 ? (
        <EmptyState
          title="No snapshots yet"
          description="Create the first snapshot above to freeze the current dashboard metrics with a baseline-vs-pilot ROI."
        />
      ) : (
        <>
          <p aria-live="polite" className="text-sm text-slate-400">
            Showing {snapshots.length} snapshot{snapshots.length === 1 ? "" : "s"}
          </p>
          <ul className="divide-y divide-slate-800 rounded-xl border border-slate-800 bg-slate-900/60">
            {snapshots.map((snapshot) => (
              <li key={snapshot.id} className="px-5 py-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 space-y-1.5">
                    <p className="font-medium text-slate-100">
                      {snapshot.period_start} → {snapshot.period_end}
                    </p>
                    <p className="text-sm text-slate-400">
                      ROI {roiPercentLabel(snapshot)} · Payback {paybackLabel(snapshot)} · Cash
                      savings {formatCentsValue(snapshot.roi.cash_savings_cents)} · Capacity value{" "}
                      {formatCentsValue(snapshot.roi.capacity_value_cents)} · Created{" "}
                      {formatDateTime(snapshot.created_at)}
                    </p>
                  </div>
                  <GhostButton
                    aria-label={`View snapshot for ${snapshot.period_start} to ${snapshot.period_end}`}
                    aria-expanded={selectedSnapshotId === snapshot.id}
                    onClick={() => setSelectedSnapshotId(snapshot.id)}
                  >
                    View snapshot
                  </GhostButton>
                </div>
              </li>
            ))}
          </ul>
          {nextPageFailed ? (
            <div className="space-y-3">
              <ErrorAlert
                message={errorMessage(listQuery.error, "Could not load more snapshots.")}
                requestId={isApiError(listQuery.error) ? listQuery.error.requestId : null}
              />
              <GhostButton onClick={() => listQuery.fetchNextPage()}>Try loading more</GhostButton>
            </div>
          ) : listQuery.hasNextPage ? (
            <GhostButton
              onClick={() => listQuery.fetchNextPage()}
              disabled={listQuery.isFetchingNextPage}
              aria-busy={listQuery.isFetchingNextPage || undefined}
            >
              {listQuery.isFetchingNextPage ? "Loading…" : "Load more snapshots"}
            </GhostButton>
          ) : null}
        </>
      )}

      {selectedSnapshotId ? (
        detailQuery.isPending ? (
          <LoadingState label="Loading snapshot detail…" />
        ) : detailQuery.isError ? (
          <div className="space-y-4">
            <ErrorAlert
              message={errorMessage(detailQuery.error, "Could not load this snapshot.")}
              requestId={isApiError(detailQuery.error) ? detailQuery.error.requestId : null}
            />
            <GhostButton onClick={() => detailQuery.refetch()}>Try again</GhostButton>
          </div>
        ) : detailQuery.data ? (
          <SnapshotDetail snapshot={detailQuery.data} />
        ) : null
      ) : null}
    </div>
  );
}
