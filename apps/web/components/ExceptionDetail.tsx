"use client";

import Link from "next/link";
import { useState } from "react";
import { SeverityBadge } from "@/app/(app)/exceptions/page";
import { useSession } from "@/components/AuthGate";
import {
  ErrorAlert,
  formatDateTime,
  GhostButton,
  PrimaryButton,
  StatusBadge,
} from "@/components/ui";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useException, useExceptionActions, useMembers } from "@/lib/api/hooks";

const selectClass =
  "w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40";

function DetailRow({ term, children }: { term: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-3 gap-4 py-3 sm:grid-cols-4">
      <dt className="text-sm font-medium text-slate-400">{term}</dt>
      <dd className="col-span-2 break-words text-sm text-slate-100 sm:col-span-3">{children}</dd>
    </div>
  );
}

function Skeleton() {
  return (
    <div role="status" aria-busy="true" className="space-y-6">
      <p className="text-sm text-slate-400">Loading exception…</p>
      <div className="animate-pulse space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <div className="h-5 w-1/3 rounded bg-slate-800" />
        <div className="h-4 w-2/3 rounded bg-slate-800" />
        <div className="h-4 w-1/2 rounded bg-slate-800" />
      </div>
    </div>
  );
}

export default function ExceptionDetail({ exceptionId }: { exceptionId: string }) {
  const session = useSession();
  const query = useException(exceptionId);
  const membersQuery = useMembers();
  const actions = useExceptionActions(exceptionId);
  const [note, setNote] = useState("");
  const [assigneeId, setAssigneeId] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);

  if (query.isPending) return <Skeleton />;

  if (query.isError) {
    const notFound = isApiError(query.error) && query.error.status === 404;
    return (
      <div className="space-y-4">
        <ErrorAlert
          message={
            notFound
              ? "This exception does not exist in your firm."
              : errorMessage(query.error, "Could not load this exception.")
          }
          requestId={isApiError(query.error) ? query.error.requestId : null}
        />
        <div className="flex gap-3">
          <GhostButton onClick={() => query.refetch()}>Try again</GhostButton>
          <Link
            href="/exceptions"
            className="inline-flex items-center rounded-lg border border-slate-700 px-4 py-2.5 text-sm text-slate-200 hover:border-slate-500 hover:text-white focus:outline-none focus:ring-2 focus:ring-emerald-300"
          >
            Back to exceptions
          </Link>
        </div>
      </div>
    );
  }

  const exception = query.data;
  const canManageUsers = session.tenant.permissions.includes("manage_users");
  const isAssignee = exception.assignee_id === session.user.id;
  const isManager = ["OWNER", "ADMIN", "OPERATIONS_MANAGER"].includes(session.tenant.role);
  const canAct = isAssignee || isManager || exception.assignee_id === null;
  const busy =
    actions.resolve.isPending ||
    actions.dismiss.isPending ||
    actions.reopen.isPending ||
    actions.assign.isPending ||
    actions.transition.isPending;

  const run = (fn: (v: string) => unknown, value: string) => {
    setActionError(null);
    fn(value);
  };

  const onActionError = (error: unknown) => setActionError(errorMessage(error, "Action failed."));

  return (
    <div className="space-y-8">
      <div>
        <Link
          href="/exceptions"
          className="text-sm text-emerald-300 hover:text-emerald-200 focus:outline-none focus:ring-2 focus:ring-emerald-300 rounded"
        >
          ← All exceptions
        </Link>
        <div className="mt-2 flex flex-wrap items-center gap-3">
          <h1 className="text-2xl font-semibold tracking-tight text-white">{exception.code}</h1>
          <SeverityBadge severity={exception.severity} />
          <StatusBadge status={exception.status} />
        </div>
        <p className="mt-1 text-sm text-slate-400">{exception.message}</p>
      </div>

      {actionError ? <ErrorAlert message={actionError} /> : null}

      <section
        aria-labelledby="exception-details-heading"
        className="rounded-xl border border-slate-800 bg-slate-900/60 px-5"
      >
        <h2 id="exception-details-heading" className="pt-4 text-base font-semibold text-slate-100">
          Exception information
        </h2>
        <dl className="divide-y divide-slate-800 pb-2">
          <DetailRow term="Field">{exception.field ?? "—"}</DetailRow>
          <DetailRow term="Document">
            <Link
              href={`/documents/${exception.document_id}`}
              className="text-emerald-300 hover:text-emerald-200 focus:outline-none focus:ring-2 focus:ring-emerald-300 rounded"
            >
              {exception.document_id.slice(0, 8)}…
            </Link>
          </DetailRow>
          <DetailRow term="Assignee">
            {exception.assignee_id ? exception.assignee_id.slice(0, 8) : "Unassigned"}
          </DetailRow>
          <DetailRow term="Resolution note">{exception.resolution_note ?? "—"}</DetailRow>
          <DetailRow term="Created">{formatDateTime(exception.created_at)}</DetailRow>
          <DetailRow term="Evidence">
            <pre className="overflow-x-auto rounded-lg bg-slate-950/70 p-3 font-mono text-xs text-slate-300">
              {JSON.stringify(exception.evidence, null, 2)}
            </pre>
          </DetailRow>
        </dl>
      </section>

      {(exception.status === "OPEN" ||
        exception.status === "IN_PROGRESS" ||
        exception.status === "WAITING_FOR_CLIENT") && (
        <section
          aria-labelledby="exception-actions-heading"
          className="rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-4"
        >
          <h2 id="exception-actions-heading" className="text-base font-semibold text-slate-100">
            Resolve or update
          </h2>
          {!canAct ? (
            <p className="mt-2 text-sm text-slate-400">
              This exception is assigned to someone else. A manager can reassign it.
            </p>
          ) : (
            <>
              <div className="mt-4 space-y-1.5">
                <label
                  htmlFor="resolution-note"
                  className="block text-sm font-medium text-slate-200"
                >
                  Resolution note{" "}
                  <span aria-hidden="true" className="text-emerald-300">
                    *
                  </span>
                  <span className="sr-only">(required)</span>
                </label>
                <textarea
                  id="resolution-note"
                  rows={3}
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  className="w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-400 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40"
                  placeholder="Why is this resolved or dismissed?"
                />
              </div>
              <div className="mt-4 flex flex-wrap gap-3">
                <PrimaryButton
                  disabled={busy || note.trim().length === 0}
                  onClick={() =>
                    run((v) => actions.resolve.mutate(v, { onError: onActionError }), note)
                  }
                >
                  {actions.resolve.isPending ? "Resolving…" : "Resolve"}
                </PrimaryButton>
                <GhostButton
                  disabled={busy || note.trim().length === 0 || exception.severity === "CRITICAL"}
                  title={
                    exception.severity === "CRITICAL"
                      ? "Critical exceptions cannot be dismissed"
                      : undefined
                  }
                  onClick={() =>
                    run((v) => actions.dismiss.mutate(v, { onError: onActionError }), note)
                  }
                >
                  {actions.dismiss.isPending ? "Dismissing…" : "Dismiss"}
                </GhostButton>
                {exception.status === "OPEN" ? (
                  <GhostButton
                    disabled={busy}
                    onClick={() =>
                      actions.transition.mutate("IN_PROGRESS", { onError: onActionError })
                    }
                  >
                    Start work
                  </GhostButton>
                ) : null}
                {exception.status === "IN_PROGRESS" ? (
                  <GhostButton
                    disabled={busy}
                    onClick={() =>
                      actions.transition.mutate("WAITING_FOR_CLIENT", {
                        onError: onActionError,
                      })
                    }
                  >
                    Wait for client
                  </GhostButton>
                ) : null}
                {exception.status === "WAITING_FOR_CLIENT" ? (
                  <GhostButton
                    disabled={busy}
                    onClick={() =>
                      actions.transition.mutate("IN_PROGRESS", { onError: onActionError })
                    }
                  >
                    Resume work
                  </GhostButton>
                ) : null}
              </div>
              {exception.severity === "CRITICAL" ? (
                <p className="mt-2 text-xs text-slate-400">
                  Critical exceptions cannot be dismissed; resolve them with a note.
                </p>
              ) : null}
            </>
          )}

          {canManageUsers || isAssignee ? (
            <div className="mt-6 flex flex-wrap items-end gap-3">
              <div className="min-w-56 flex-1 space-y-1.5">
                <label htmlFor="reassign" className="block text-sm font-medium text-slate-200">
                  Reassign to
                </label>
                <select
                  id="reassign"
                  value={assigneeId}
                  onChange={(e) => setAssigneeId(e.target.value)}
                  className={selectClass}
                >
                  <option value="">Select team member</option>
                  {(membersQuery.data ?? [])
                    .filter((m) => m.status === "ACTIVE")
                    .map((member) => (
                      <option key={member.membership_id} value={member.user_id}>
                        {member.full_name} ({member.email}) — {member.role}
                      </option>
                    ))}
                </select>
              </div>
              <GhostButton
                disabled={busy || !assigneeId}
                onClick={() =>
                  run((v) => actions.assign.mutate(v, { onError: onActionError }), assigneeId)
                }
              >
                {actions.assign.isPending ? "Assigning…" : "Reassign"}
              </GhostButton>
            </div>
          ) : null}
        </section>
      )}

      {(exception.status === "RESOLVED" || exception.status === "DISMISSED") && (
        <section className="rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-4">
          <h2 className="text-base font-semibold text-slate-100">Closed</h2>
          <p className="mt-2 text-sm text-slate-400">
            {exception.resolution_note ?? "No resolution note recorded."}
          </p>
          <div className="mt-3">
            <GhostButton
              disabled={busy}
              onClick={() => actions.reopen.mutate(note || undefined, { onError: onActionError })}
            >
              {actions.reopen.isPending ? "Reopening…" : "Reopen"}
            </GhostButton>
          </div>
        </section>
      )}

      <section aria-labelledby="audit-trail-heading">
        <h2 id="audit-trail-heading" className="text-lg font-semibold text-slate-100">
          Audit trail
        </h2>
        {exception.audit_trail.length === 0 ? (
          <p className="mt-2 text-sm text-slate-400">No audit events recorded.</p>
        ) : (
          <ol className="mt-3 space-y-2">
            {exception.audit_trail.map((entry) => (
              <li
                key={`${entry.created_at}|${entry.action}|${JSON.stringify(entry.after_data)}`}
                className="rounded-xl border border-slate-800 bg-slate-900/60 px-4 py-3 text-sm"
              >
                <span className="font-medium text-slate-100">{entry.action}</span>{" "}
                <span className="text-slate-400">
                  · {entry.actor_type} · {formatDateTime(entry.created_at)}
                </span>
                <span className="mt-1 block font-mono text-xs text-slate-500">
                  {JSON.stringify(entry.after_data)}
                </span>
              </li>
            ))}
          </ol>
        )}
      </section>
    </div>
  );
}
