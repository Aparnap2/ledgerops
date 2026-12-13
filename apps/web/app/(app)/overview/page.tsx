"use client";

import { useSession } from "@/components/AuthGate";
import { EmptyState, ErrorAlert, formatDateTime, GhostButton, LoadingState } from "@/components/ui";
import { errorMessage, isApiError } from "@/lib/api/errors";
import {
  type ClientReadinessSummary,
  useClientOptions,
  useDashboardSummary,
} from "@/lib/api/hooks";

function formatPercent(fraction: number | null): string {
  if (fraction === null) return "No mandatory items";
  return `${Math.round(fraction * 100)}%`;
}

function formatDurationSeconds(seconds: number | null): string {
  if (seconds === null) return "—";
  return `${seconds.toFixed(1)}s`;
}

function KpiCard({ label, value, hint }: { label: string; value: number; hint?: string }) {
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-4">
      <dt className="text-sm text-slate-400">{label}</dt>
      <dd className="mt-1 text-3xl font-semibold tracking-tight text-white">{value}</dd>
      {hint ? <p className="mt-1 text-xs text-slate-500">{hint}</p> : null}
    </div>
  );
}

function CountRows({ entries }: { entries: [string, number][] }) {
  return (
    <dl className="divide-y divide-slate-800">
      {entries.map(([label, count]) => (
        <div key={label} className="flex items-center justify-between px-5 py-2.5 text-sm">
          <dt className="text-slate-300">{label}</dt>
          <dd className="font-medium text-slate-100">{count}</dd>
        </div>
      ))}
    </dl>
  );
}

function ReadinessRow({
  readiness,
  clientName,
}: {
  readiness: ClientReadinessSummary;
  clientName: string;
}) {
  const percent = readiness.percent_satisfied === null ? 0 : readiness.percent_satisfied * 100;
  const label = formatPercent(readiness.percent_satisfied);
  return (
    <li className="px-5 py-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <p className="font-medium text-slate-100">{clientName}</p>
        <p className="text-sm text-slate-400">
          {readiness.mandatory_satisfied} of {readiness.mandatory_total} mandatory satisfied
        </p>
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium text-slate-100">{label}</span>
        <span className="text-slate-500">
          {readiness.mandatory_satisfied}/{readiness.mandatory_total} mandatory items
        </span>
      </div>
      <div
        role="progressbar"
        aria-label={`Readiness for ${clientName}`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(percent)}
        aria-valuetext={label}
        className="mt-2 h-2.5 w-full overflow-hidden rounded-full bg-slate-800"
      >
        <div className="h-full rounded-full bg-emerald-400" style={{ width: `${percent}%` }} />
      </div>
    </li>
  );
}

export default function OverviewPage() {
  const session = useSession();
  const query = useDashboardSummary();
  const clientsQuery = useClientOptions();
  const clients = clientsQuery.data?.items ?? [];

  const clientName = (clientId: string) =>
    clients.find((client) => client.id === clientId)?.display_name ??
    clients.find((client) => client.id === clientId)?.legal_name ??
    clientId.slice(0, 8);

  const summary = query.data;
  const forbidden = query.isError && isApiError(query.error) && query.error.status === 403;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-white">Overview</h1>
        <p className="mt-1 text-sm text-slate-400">
          {session.tenant.tenant.name} · {session.tenant.role} · Signed in as{" "}
          {session.user.full_name} ({session.user.email})
        </p>
        {summary ? (
          <p className="mt-1 text-xs text-slate-500">
            Summary generated {formatDateTime(summary.generated_at)}
          </p>
        ) : null}
      </div>

      {query.isPending ? (
        <LoadingState label="Loading dashboard…" />
      ) : query.isError || !summary ? (
        forbidden ? (
          <EmptyState
            title="Dashboard unavailable for your role"
            description="The dashboard requires the review documents permission, which your role does not have. Ask a firm admin if you need access."
          />
        ) : (
          <div className="space-y-4">
            <ErrorAlert
              message={errorMessage(query.error, "Could not load the dashboard summary.")}
              requestId={isApiError(query.error) ? query.error.requestId : null}
            />
            <GhostButton onClick={() => query.refetch()}>Try again</GhostButton>
          </div>
        )
      ) : (
        <>
          <dl className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <KpiCard label="Total documents" value={summary.documents.total} />
            <KpiCard
              label="Awaiting review"
              value={summary.awaiting_review}
              hint="Documents in REVIEW_REQUIRED"
            />
            <KpiCard
              label="Open exceptions"
              value={summary.open_exceptions.total}
              hint="Not resolved or dismissed"
            />
            <KpiCard
              label="Overdue tasks"
              value={summary.overdue_tasks}
              hint="Past due, not done"
            />
          </dl>

          <div className="grid gap-6 lg:grid-cols-2">
            <section
              aria-labelledby="documents-by-status-heading"
              className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/60"
            >
              <h2
                id="documents-by-status-heading"
                className="border-b border-slate-800 px-5 py-3 text-base font-semibold text-slate-100"
              >
                Documents by status
              </h2>
              <CountRows entries={Object.entries(summary.documents.by_status)} />
              {summary.documents.total === 0 ? (
                <p className="px-5 py-4 text-sm text-slate-400">
                  No documents have been received for this firm yet.
                </p>
              ) : null}
            </section>

            <section
              aria-labelledby="open-exceptions-heading"
              className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/60"
            >
              <h2
                id="open-exceptions-heading"
                className="border-b border-slate-800 px-5 py-3 text-base font-semibold text-slate-100"
              >
                Open exceptions by severity
              </h2>
              <CountRows entries={Object.entries(summary.open_exceptions.by_severity)} />
              {summary.open_exceptions.total === 0 ? (
                <p className="px-5 py-4 text-sm text-slate-400">
                  No open exceptions — everything raised so far is resolved or dismissed.
                </p>
              ) : null}
            </section>
          </div>

          <section
            aria-labelledby="client-readiness-heading"
            className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/60"
          >
            <h2
              id="client-readiness-heading"
              className="border-b border-slate-800 px-5 py-3 text-base font-semibold text-slate-100"
            >
              Client readiness
            </h2>
            {summary.client_readiness.length === 0 ? (
              <p className="px-5 py-4 text-sm text-slate-400">
                No client checklists yet, so there is no readiness to report.
              </p>
            ) : (
              <ul className="divide-y divide-slate-800">
                {summary.client_readiness.map((readiness) => (
                  <ReadinessRow
                    key={readiness.client_id}
                    readiness={readiness}
                    clientName={clientName(readiness.client_id)}
                  />
                ))}
              </ul>
            )}
          </section>

          <section
            aria-labelledby="processing-heading"
            className="rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-4"
          >
            <h2 id="processing-heading" className="text-base font-semibold text-slate-100">
              Processing
            </h2>
            <dl className="mt-3 grid gap-x-6 gap-y-3 text-sm sm:grid-cols-3">
              <div>
                <dt className="text-slate-400">Succeeded runs</dt>
                <dd className="mt-0.5 font-medium text-slate-100">
                  {summary.processing.runs_succeeded}
                </dd>
              </div>
              <div>
                <dt className="text-slate-400">Average duration</dt>
                <dd className="mt-0.5 font-medium text-slate-100">
                  {formatDurationSeconds(summary.processing.avg_duration_seconds)}
                </dd>
              </div>
              <div>
                <dt className="text-slate-400">P95 duration</dt>
                <dd className="mt-0.5 font-medium text-slate-100">
                  {formatDurationSeconds(summary.processing.p95_duration_seconds)}
                </dd>
              </div>
            </dl>
            {summary.processing.runs_succeeded === 0 ? (
              <p className="mt-3 text-sm text-slate-400">
                No succeeded processing runs yet, so there is no duration to report.
              </p>
            ) : null}
          </section>
        </>
      )}
    </div>
  );
}
