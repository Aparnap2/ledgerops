"use client";

import Link from "next/link";
import { useMemo, useState } from "react";

import { useSession } from "@/components/AuthGate";
import {
  EmptyState,
  ErrorAlert,
  formatDateTime,
  GhostButton,
  LoadingState,
  StatusBadge,
} from "@/components/ui";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useExceptions } from "@/lib/api/hooks";

const STATUSES = ["OPEN", "IN_PROGRESS", "WAITING_FOR_CLIENT", "RESOLVED", "DISMISSED"] as const;
const SEVERITIES = ["CRITICAL", "HIGH", "MEDIUM", "LOW"] as const;
const AGES = [
  { label: "Any age", days: null },
  { label: "Last 24 hours", days: 1 },
  { label: "Last 7 days", days: 7 },
  { label: "Last 30 days", days: 30 },
] as const;

const SEVERITY_STYLES: Record<string, string> = {
  CRITICAL: "border-red-500/50 bg-red-950/70 text-red-200",
  HIGH: "border-orange-500/40 bg-orange-950/60 text-orange-200",
  MEDIUM: "border-amber-500/40 bg-amber-950/60 text-amber-300",
  LOW: "border-slate-600 bg-slate-800/80 text-slate-300",
};

export function SeverityBadge({ severity }: { severity: string }) {
  const style = SEVERITY_STYLES[severity] ?? SEVERITY_STYLES.LOW;
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-medium ${style}`}
    >
      {severity}
    </span>
  );
}

const selectClass =
  "w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40";

function ago(iso: string): string {
  const then = new Date(iso).getTime();
  const days = Math.floor((Date.now() - then) / 86_400_000);
  if (days <= 0) return "today";
  if (days === 1) return "1d ago";
  if (days < 30) return `${days}d ago`;
  return `${Math.floor(days / 30)}mo ago`;
}

export default function ExceptionsPage() {
  const session = useSession();
  const [status, setStatus] = useState("");
  const [severity, setSeverity] = useState("");
  const [assignee, setAssignee] = useState("");
  const [ageDays, setAgeDays] = useState<number | null>(null);

  const query = useExceptions({
    status: status || undefined,
    severity: severity || undefined,
    assignee: assignee || undefined,
  });
  const all = query.data?.pages.flatMap((page) => page.items) ?? [];
  const exceptions = useMemo(() => {
    if (ageDays === null) return all;
    const cutoff = Date.now() - ageDays * 86_400_000;
    return all.filter((e) => new Date(e.created_at).getTime() >= cutoff);
  }, [all, ageDays]);
  const filtering = Boolean(status || severity || assignee || ageDays !== null);
  const nextPageFailed = query.isError && query.data !== undefined;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-white">Exceptions</h1>
        <p className="mt-1 text-sm text-slate-400">Validation issues that need a human decision.</p>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="space-y-1.5">
          <label htmlFor="filter-status" className="block text-sm font-medium text-slate-200">
            Status
          </label>
          <select
            id="filter-status"
            value={status}
            onChange={(e) => setStatus(e.target.value)}
            className={selectClass}
          >
            <option value="">Any status</option>
            {STATUSES.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
        </div>
        <div className="space-y-1.5">
          <label htmlFor="filter-severity" className="block text-sm font-medium text-slate-200">
            Severity
          </label>
          <select
            id="filter-severity"
            value={severity}
            onChange={(e) => setSeverity(e.target.value)}
            className={selectClass}
          >
            <option value="">Any severity</option>
            {SEVERITIES.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
        </div>
        <div className="space-y-1.5">
          <label htmlFor="filter-assignee" className="block text-sm font-medium text-slate-200">
            Assignee
          </label>
          <select
            id="filter-assignee"
            value={assignee}
            onChange={(e) => setAssignee(e.target.value)}
            className={selectClass}
          >
            <option value="">Anyone</option>
            <option value="unassigned">Unassigned</option>
            <option value="me">Assigned to me</option>
          </select>
        </div>
        <div className="space-y-1.5">
          <label htmlFor="filter-age" className="block text-sm font-medium text-slate-200">
            Age
          </label>
          <select
            id="filter-age"
            value={ageDays === null ? "" : String(ageDays)}
            onChange={(e) => setAgeDays(e.target.value ? Number(e.target.value) : null)}
            className={selectClass}
          >
            {AGES.map((age) => (
              <option key={age.label} value={age.days === null ? "" : age.days}>
                {age.label}
              </option>
            ))}
          </select>
        </div>
      </div>

      {query.isPending ? (
        <LoadingState label="Loading exceptions…" />
      ) : query.isError && !query.data ? (
        <div className="space-y-4">
          <ErrorAlert
            message={errorMessage(query.error, "Could not load exceptions.")}
            requestId={isApiError(query.error) ? query.error.requestId : null}
          />
          <GhostButton onClick={() => query.refetch()}>Try again</GhostButton>
        </div>
      ) : exceptions.length === 0 ? (
        filtering ? (
          <EmptyState
            title="No exceptions match these filters"
            description="Try a different status, severity, assignee or age."
          />
        ) : (
          <EmptyState
            title="No exceptions"
            description="Validation has not raised any issues for this firm yet."
          />
        )
      ) : (
        <>
          <p aria-live="polite" className="text-sm text-slate-400">
            Showing {exceptions.length} exception{exceptions.length === 1 ? "" : "s"}
            {session.user ? ` · signed in as ${session.user.email}` : ""}
          </p>
          <div className="overflow-x-auto rounded-xl border border-slate-800">
            <table className="w-full text-left text-sm">
              <caption className="sr-only">Validation exceptions</caption>
              <thead className="bg-slate-900 text-slate-400">
                <tr>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Code
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Severity
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Status
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Field
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Age
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Assignee
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800 bg-slate-900/40">
                {exceptions.map((exception) => (
                  <tr key={exception.id}>
                    <td className="px-4 py-3">
                      <Link
                        href={`/exceptions/${exception.id}`}
                        className="font-medium text-slate-100 hover:text-emerald-200 focus:outline-none focus:ring-2 focus:ring-emerald-300 rounded"
                      >
                        {exception.code}
                      </Link>
                      <span className="block max-w-xs truncate text-xs text-slate-500">
                        {exception.message}
                      </span>
                    </td>
                    <td className="px-4 py-3">
                      <SeverityBadge severity={exception.severity} />
                    </td>
                    <td className="px-4 py-3">
                      <StatusBadge status={exception.status} />
                    </td>
                    <td className="px-4 py-3 text-slate-300">{exception.field ?? "—"}</td>
                    <td className="px-4 py-3 text-slate-400">{ago(exception.created_at)}</td>
                    <td className="px-4 py-3 text-slate-300">
                      {exception.assignee_id ? exception.assignee_id.slice(0, 8) : "Unassigned"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {nextPageFailed ? (
            <div className="space-y-3">
              <ErrorAlert
                message={errorMessage(query.error, "Could not load more exceptions.")}
                requestId={isApiError(query.error) ? query.error.requestId : null}
              />
              <GhostButton onClick={() => query.fetchNextPage()}>Try loading more</GhostButton>
            </div>
          ) : query.hasNextPage ? (
            <GhostButton
              onClick={() => query.fetchNextPage()}
              disabled={query.isFetchingNextPage}
              aria-busy={query.isFetchingNextPage || undefined}
            >
              {query.isFetchingNextPage ? "Loading…" : "Load more exceptions"}
            </GhostButton>
          ) : null}
        </>
      )}
    </div>
  );
}
