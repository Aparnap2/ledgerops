"use client";

import { useState } from "react";

import { useSession } from "@/components/AuthGate";
import { EmptyState, ErrorAlert, formatDateTime, GhostButton, LoadingState } from "@/components/ui";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { type AuditEventOut, useAuditEvents } from "@/lib/api/hooks";

const inputClass =
  "w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-400 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40 disabled:opacity-60";

function shortId(id: string | null): string {
  return id ? `${id.slice(0, 8)}…` : "—";
}

function AuditUnavailableNotice() {
  return (
    <EmptyState
      title="Audit log unavailable for your role"
      description="Your role does not have the view_audit_log permission, so the audit log cannot be shown here. The server enforces this check on every request."
    />
  );
}

export default function AuditPage() {
  const session = useSession();
  const canView = session.tenant.permissions.includes("view_audit_log");

  const [actorType, setActorType] = useState("");
  const [action, setAction] = useState("");
  const [resourceType, setResourceType] = useState("");
  const [fromTs, setFromTs] = useState("");
  const [toTs, setToTs] = useState("");
  const [selectedEventId, setSelectedEventId] = useState("");

  const query = useAuditEvents(
    {
      actorType: actorType.trim() || undefined,
      action: action.trim() || undefined,
      resourceType: resourceType.trim() || undefined,
      from: fromTs || undefined,
      to: toTs || undefined,
    },
    canView,
  );
  const events = query.data?.pages.flatMap((page) => page.items) ?? [];
  const selectedEvent: AuditEventOut | undefined = events.find(
    (event) => event.id === selectedEventId,
  );
  const filtering = Boolean(
    actorType.trim() || action.trim() || resourceType.trim() || fromTs || toTs,
  );
  const forbidden =
    canView && query.isError && isApiError(query.error) && query.error.status === 403;
  const nextPageFailed = query.isError && query.data !== undefined && !forbidden;

  const clearFilters = () => {
    setActorType("");
    setAction("");
    setResourceType("");
    setFromTs("");
    setToTs("");
    setSelectedEventId("");
  };

  const filterField = (
    id: string,
    label: string,
    value: string,
    onChange: (value: string) => void,
    props: { type?: string; placeholder?: string } = {},
  ) => (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block text-sm font-medium text-slate-200">
        {label}
      </label>
      <input
        id={id}
        type={props.type ?? "text"}
        placeholder={props.placeholder}
        value={value}
        disabled={!canView}
        onChange={(event) => {
          onChange(event.target.value);
          setSelectedEventId("");
        }}
        className={inputClass}
      />
    </div>
  );

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-white">Audit log</h1>
        <p className="mt-1 text-sm text-slate-400">
          Tenant audit events, newest first. The server enforces the view_audit_log permission.
        </p>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
        {filterField("audit-actor-type", "Actor type", actorType, setActorType, {
          placeholder: "e.g. USER",
        })}
        {filterField("audit-action", "Action", action, setAction, {
          placeholder: "e.g. client.created",
        })}
        {filterField("audit-resource-type", "Resource type", resourceType, setResourceType, {
          placeholder: "e.g. client",
        })}
        {filterField("audit-from", "From", fromTs, setFromTs, { type: "datetime-local" })}
        {filterField("audit-to", "To", toTs, setToTs, { type: "datetime-local" })}
      </div>
      {filtering ? <GhostButton onClick={clearFilters}>Clear filters</GhostButton> : null}

      {!canView || forbidden ? (
        <AuditUnavailableNotice />
      ) : query.isPending ? (
        <LoadingState label="Loading audit events…" />
      ) : query.isError && !query.data ? (
        <div className="space-y-4">
          <ErrorAlert
            message={errorMessage(query.error, "Could not load audit events.")}
            requestId={isApiError(query.error) ? query.error.requestId : null}
          />
          <GhostButton onClick={() => query.refetch()}>Try again</GhostButton>
        </div>
      ) : events.length === 0 ? (
        filtering ? (
          <EmptyState
            title="No audit events match these filters"
            description="Try a different actor type, action, resource type, or date range."
          />
        ) : (
          <EmptyState
            title="No audit events yet"
            description="Actions taken in this firm will appear here once they are recorded."
          />
        )
      ) : (
        <>
          <p aria-live="polite" className="text-sm text-slate-400">
            Showing {events.length} audit event{events.length === 1 ? "" : "s"}
          </p>
          <div className="overflow-x-auto rounded-xl border border-slate-800">
            <table className="w-full text-left text-sm">
              <caption className="sr-only">Audit events</caption>
              <thead className="bg-slate-900 text-slate-400">
                <tr>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Time
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Actor
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Action
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Resource
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Details
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800 bg-slate-900/40">
                {events.map((event) => (
                  <tr key={event.id}>
                    <td className="whitespace-nowrap px-4 py-3 text-slate-300">
                      {formatDateTime(event.created_at)}
                    </td>
                    <td className="px-4 py-3 text-slate-300">
                      {event.actor_type}
                      <span className="block font-mono text-xs text-slate-500">
                        {shortId(event.actor_id)}
                      </span>
                    </td>
                    <td className="px-4 py-3 font-medium text-slate-100">{event.action}</td>
                    <td className="px-4 py-3 text-slate-300">
                      {event.resource_type}
                      <span className="block font-mono text-xs text-slate-500">
                        {shortId(event.resource_id)}
                      </span>
                    </td>
                    <td className="px-4 py-3">
                      <GhostButton
                        aria-label={`View audit event ${event.action}`}
                        aria-expanded={selectedEventId === event.id}
                        onClick={() => setSelectedEventId(event.id)}
                      >
                        View
                      </GhostButton>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {nextPageFailed ? (
            <div className="space-y-3">
              <ErrorAlert
                message={errorMessage(query.error, "Could not load more audit events.")}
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
              {query.isFetchingNextPage ? "Loading…" : "Load more"}
            </GhostButton>
          ) : null}
        </>
      )}

      {selectedEvent ? (
        <section
          aria-labelledby="audit-event-detail-heading"
          className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-4"
        >
          <div>
            <h2 id="audit-event-detail-heading" className="text-base font-semibold text-slate-100">
              Audit event detail
            </h2>
            <p className="mt-1 text-sm text-slate-400">
              {selectedEvent.action} · {formatDateTime(selectedEvent.created_at)}
            </p>
          </div>
          <dl className="grid gap-x-6 gap-y-3 text-sm sm:grid-cols-2">
            <div>
              <dt className="text-slate-400">Actor type</dt>
              <dd className="mt-0.5 font-medium text-slate-100">{selectedEvent.actor_type}</dd>
            </div>
            <div>
              <dt className="text-slate-400">Actor ID</dt>
              <dd className="mt-0.5 break-all font-mono text-xs text-slate-100">
                {selectedEvent.actor_id ?? "—"}
              </dd>
            </div>
            <div>
              <dt className="text-slate-400">Resource type</dt>
              <dd className="mt-0.5 font-medium text-slate-100">{selectedEvent.resource_type}</dd>
            </div>
            <div>
              <dt className="text-slate-400">Resource ID</dt>
              <dd className="mt-0.5 break-all font-mono text-xs text-slate-100">
                {selectedEvent.resource_id}
              </dd>
            </div>
            <div>
              <dt className="text-slate-400">Request ID</dt>
              <dd className="mt-0.5 break-all font-mono text-xs text-slate-100">
                {selectedEvent.request_id ?? "—"}
              </dd>
            </div>
            <div>
              <dt className="text-slate-400">Correlation ID</dt>
              <dd className="mt-0.5 break-all font-mono text-xs text-slate-100">
                {selectedEvent.correlation_id ?? "—"}
              </dd>
            </div>
          </dl>
          <div className="grid gap-4 lg:grid-cols-2">
            <div>
              <h3 className="text-sm font-semibold text-slate-100">Before</h3>
              <pre className="mt-2 overflow-x-auto rounded-lg bg-slate-950/70 p-3 text-xs text-slate-300">
                {JSON.stringify(selectedEvent.before_data, null, 2) ?? "—"}
              </pre>
            </div>
            <div>
              <h3 className="text-sm font-semibold text-slate-100">After</h3>
              <pre className="mt-2 overflow-x-auto rounded-lg bg-slate-950/70 p-3 text-xs text-slate-300">
                {JSON.stringify(selectedEvent.after_data, null, 2) ?? "—"}
              </pre>
            </div>
          </div>
        </section>
      ) : null}
    </div>
  );
}
