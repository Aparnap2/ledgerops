"use client";

import { useState } from "react";

import { useSession } from "@/components/AuthGate";
import DocumentPicker from "@/components/DocumentPicker";
import {
  EmptyState,
  ErrorAlert,
  formatDateTime,
  GhostButton,
  LoadingState,
  PrimaryButton,
  StatusBadge,
} from "@/components/ui";
import { errorMessage, isApiError } from "@/lib/api/errors";
import {
  useChecklist,
  useChecklists,
  useClientOptions,
  useCreateFollowUp,
  useDocuments,
  useFollowUp,
  useFollowUpActions,
  useFollowUps,
} from "@/lib/api/hooks";

const STATUSES = [
  "DRAFT",
  "APPROVED",
  "SENT",
  "DELIVERED",
  "RESPONDED",
  "CLOSED",
  "SEND_FAILED",
] as const;

const selectClass =
  "w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40 disabled:opacity-60";
const inputClass =
  "w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-400 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40";

function payloadString(payload: Record<string, unknown>, key: string): string | null {
  const value = payload[key];
  return typeof value === "string" && value.length > 0 ? value : null;
}

function FollowUpDetailPanel({
  followUpId,
  clientName,
}: {
  followUpId: string;
  clientName: (id: string) => string;
}) {
  const session = useSession();
  const permissions = session.tenant.permissions;
  const canReview = permissions.includes("review_documents");
  const canApprove = permissions.includes("approve_documents");

  const query = useFollowUp(followUpId);
  const actions = useFollowUpActions(followUpId);

  const [actionError, setActionError] = useState<string | null>(null);
  const [showDelivery, setShowDelivery] = useState(false);
  const [showResponse, setShowResponse] = useState(false);
  const [showClose, setShowClose] = useState(false);
  const [deliveryProviderId, setDeliveryProviderId] = useState("");
  const [responseProviderId, setResponseProviderId] = useState("");
  const [responseDocumentId, setResponseDocumentId] = useState("");
  const [closeDocumentId, setCloseDocumentId] = useState("");

  const followUp = query.data;
  const documentsQuery = useDocuments({ clientId: followUp?.client_id ?? "" });
  const documents = documentsQuery.data?.pages.flatMap((page) => page.items) ?? [];

  if (query.isPending) return <LoadingState label="Loading follow-up…" />;
  if (query.isError || !followUp) {
    return (
      <div className="space-y-4">
        <ErrorAlert
          message={errorMessage(query.error, "Could not load this follow-up.")}
          requestId={isApiError(query.error) ? query.error.requestId : null}
        />
        <GhostButton onClick={() => query.refetch()}>Try again</GhostButton>
      </div>
    );
  }

  const busy =
    actions.approve.isPending ||
    actions.send.isPending ||
    actions.delivery.isPending ||
    actions.response.isPending ||
    actions.close.isPending;

  const onError = (error: unknown) => {
    setActionError(
      errorMessage(error, "That action failed. Check the follow-up status and try again."),
    );
  };
  const run = (fn: () => void) => {
    setActionError(null);
    fn();
  };

  const canApproveAction = canApprove && followUp.status === "DRAFT";
  const canSend =
    canApprove && (followUp.status === "APPROVED" || followUp.status === "SEND_FAILED");
  const canDelivery = canReview && followUp.status === "SENT";
  const canResponse = canReview && (followUp.status === "SENT" || followUp.status === "DELIVERED");
  const canClose =
    canReview && ["APPROVED", "SENT", "DELIVERED", "RESPONDED"].includes(followUp.status);

  return (
    <section
      aria-labelledby="follow-up-detail-heading"
      className="space-y-5 rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2
            id="follow-up-detail-heading"
            className="flex flex-wrap items-center gap-2 text-base font-semibold text-slate-100"
          >
            {followUp.subject} <StatusBadge status={followUp.status} />
          </h2>
          <p className="mt-1 text-sm text-slate-400">
            {clientName(followUp.client_id)} · {followUp.channel} · Created{" "}
            {formatDateTime(followUp.created_at)}
          </p>
        </div>
        <GhostButton onClick={() => query.refetch()}>Refresh</GhostButton>
      </div>

      {actionError ? <ErrorAlert message={actionError} /> : null}

      <p className="whitespace-pre-wrap rounded-lg bg-slate-950/70 p-3 text-sm text-slate-200">
        {followUp.body}
      </p>

      <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
        <div>
          <dt className="text-slate-400">Approved at</dt>
          <dd className="text-slate-100">
            {followUp.approved_at ? formatDateTime(followUp.approved_at) : "—"}
          </dd>
        </div>
        <div>
          <dt className="text-slate-400">Sent at</dt>
          <dd className="text-slate-100">
            {followUp.sent_at ? formatDateTime(followUp.sent_at) : "—"}
          </dd>
        </div>
        <div>
          <dt className="text-slate-400">Delivered at</dt>
          <dd className="text-slate-100">
            {followUp.delivered_at ? formatDateTime(followUp.delivered_at) : "—"}
          </dd>
        </div>
        <div>
          <dt className="text-slate-400">Responded at</dt>
          <dd className="text-slate-100">
            {followUp.responded_at ? formatDateTime(followUp.responded_at) : "—"}
          </dd>
        </div>
        <div>
          <dt className="text-slate-400">Closed at</dt>
          <dd className="text-slate-100">
            {followUp.closed_at ? formatDateTime(followUp.closed_at) : "—"}
          </dd>
        </div>
        <div>
          <dt className="text-slate-400">Closed by document</dt>
          <dd className="break-all font-mono text-xs text-slate-100">
            {followUp.closed_by_document_id ?? "—"}
          </dd>
        </div>
      </dl>

      <div className="space-y-3">
        <h3 className="text-sm font-semibold text-slate-100">Actions</h3>
        <div className="flex flex-wrap gap-2">
          {canApproveAction ? (
            <PrimaryButton
              disabled={busy}
              onClick={() => run(() => actions.approve.mutate(undefined, { onError }))}
            >
              {actions.approve.isPending ? "Approving…" : "Approve"}
            </PrimaryButton>
          ) : null}
          {canSend ? (
            <PrimaryButton
              disabled={busy}
              onClick={() => run(() => actions.send.mutate(undefined, { onError }))}
            >
              {actions.send.isPending ? "Sending…" : "Send"}
            </PrimaryButton>
          ) : null}
          {canDelivery ? (
            <GhostButton
              disabled={busy}
              aria-expanded={showDelivery}
              onClick={() => {
                setShowDelivery((open) => !open);
                setShowResponse(false);
                setShowClose(false);
              }}
            >
              Record delivery
            </GhostButton>
          ) : null}
          {canResponse ? (
            <GhostButton
              disabled={busy}
              aria-expanded={showResponse}
              onClick={() => {
                setShowResponse((open) => !open);
                setShowDelivery(false);
                setShowClose(false);
              }}
            >
              Record response
            </GhostButton>
          ) : null}
          {canClose ? (
            <GhostButton
              disabled={busy}
              aria-expanded={showClose}
              onClick={() => {
                setShowClose((open) => !open);
                setShowDelivery(false);
                setShowResponse(false);
              }}
            >
              Close follow-up
            </GhostButton>
          ) : null}
        </div>
        {!canApproveAction && !canSend && !canDelivery && !canResponse && !canClose ? (
          <p className="text-sm text-slate-400">
            No actions are available for this status with your permissions.
          </p>
        ) : null}

        {showDelivery ? (
          <form
            className="space-y-2 rounded-lg border border-slate-800 bg-slate-950/50 p-3"
            onSubmit={(event) => {
              event.preventDefault();
              if (!deliveryProviderId.trim()) return;
              run(() =>
                actions.delivery.mutate(deliveryProviderId.trim(), {
                  onSuccess: () => {
                    setShowDelivery(false);
                    setDeliveryProviderId("");
                  },
                  onError,
                }),
              );
            }}
          >
            <label
              htmlFor="delivery-provider-id"
              className="block text-sm font-medium text-slate-200"
            >
              Provider message ID
            </label>
            <input
              id="delivery-provider-id"
              value={deliveryProviderId}
              onChange={(event) => setDeliveryProviderId(event.target.value)}
              placeholder="Provider message id for delivery"
              className={inputClass}
            />
            <PrimaryButton type="submit" disabled={busy || !deliveryProviderId.trim()}>
              Submit delivery
            </PrimaryButton>
          </form>
        ) : null}

        {showResponse ? (
          <form
            className="space-y-3 rounded-lg border border-slate-800 bg-slate-950/50 p-3"
            onSubmit={(event) => {
              event.preventDefault();
              if (!responseProviderId.trim()) return;
              run(() =>
                actions.response.mutate(
                  {
                    providerMessageId: responseProviderId.trim(),
                    documentId: responseDocumentId || null,
                  },
                  {
                    onSuccess: () => {
                      setShowResponse(false);
                      setResponseProviderId("");
                      setResponseDocumentId("");
                    },
                    onError,
                  },
                ),
              );
            }}
          >
            <div className="space-y-1.5">
              <label
                htmlFor="response-provider-id"
                className="block text-sm font-medium text-slate-200"
              >
                Response provider message ID
              </label>
              <input
                id="response-provider-id"
                value={responseProviderId}
                onChange={(event) => setResponseProviderId(event.target.value)}
                placeholder="Provider message id for response"
                className={inputClass}
              />
            </div>
            {documents.length > 0 ? (
              <DocumentPicker
                id="response-document"
                label="Response document (optional)"
                documents={documents}
                value={responseDocumentId}
                onChange={setResponseDocumentId}
                emptyOptionLabel="No document"
              />
            ) : (
              <p className="text-sm text-slate-400">No documents for this client to attach.</p>
            )}
            <PrimaryButton type="submit" disabled={busy || !responseProviderId.trim()}>
              Submit response
            </PrimaryButton>
          </form>
        ) : null}

        {showClose ? (
          <form
            className="space-y-3 rounded-lg border border-slate-800 bg-slate-950/50 p-3"
            onSubmit={(event) => {
              event.preventDefault();
              if (!closeDocumentId) return;
              run(() =>
                actions.close.mutate(closeDocumentId, {
                  onSuccess: () => {
                    setShowClose(false);
                    setCloseDocumentId("");
                  },
                  onError,
                }),
              );
            }}
          >
            {documentsQuery.isPending ? (
              <p className="text-sm text-slate-400">Loading documents…</p>
            ) : documents.length === 0 ? (
              <p className="text-sm text-slate-400">
                No documents for this client yet — upload one before closing.
              </p>
            ) : (
              <DocumentPicker
                id="closing-document"
                label="Closing document"
                documents={documents}
                value={closeDocumentId}
                onChange={setCloseDocumentId}
              />
            )}
            <PrimaryButton type="submit" disabled={busy || !closeDocumentId}>
              Submit close
            </PrimaryButton>
          </form>
        ) : null}
      </div>

      <div className="space-y-3">
        <h3 className="text-sm font-semibold text-slate-100">Status timeline</h3>
        {(followUp.events?.length ?? 0) === 0 ? (
          <p className="text-sm text-slate-400">No events recorded yet.</p>
        ) : (
          <ol className="space-y-2">
            {followUp.events?.map((event) => {
              const providerId =
                event.provider_message_id ?? payloadString(event.payload, "provider_message_id");
              const documentId = payloadString(event.payload, "document_id");
              return (
                <li
                  key={event.id}
                  className="rounded-lg border border-slate-800 bg-slate-950/50 px-4 py-3 text-sm"
                >
                  <span className="font-medium text-slate-100">{event.event_type}</span>{" "}
                  <span className="text-slate-400">· {formatDateTime(event.created_at)}</span>
                  {providerId ? (
                    <span className="mt-1 block break-all font-mono text-xs text-slate-400">
                      Provider message ID: {providerId}
                    </span>
                  ) : null}
                  {documentId ? (
                    <span className="mt-1 block break-all font-mono text-xs text-slate-400">
                      Document: {documentId}
                    </span>
                  ) : null}
                </li>
              );
            })}
          </ol>
        )}
      </div>
    </section>
  );
}

export default function FollowUpsPage() {
  const session = useSession();
  const canReview = session.tenant.permissions.includes("review_documents");

  const [statusFilter, setStatusFilter] = useState("");
  const [selectedFollowUpId, setSelectedFollowUpId] = useState("");

  const [createClientId, setCreateClientId] = useState("");
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [createChecklistId, setCreateChecklistId] = useState("");
  const [createChecklistItemId, setCreateChecklistItemId] = useState("");
  const [createError, setCreateError] = useState<string | null>(null);
  const [createRequestId, setCreateRequestId] = useState<string | null>(null);
  const [createdMessage, setCreatedMessage] = useState<string | null>(null);

  const clientsQuery = useClientOptions();
  const clients = clientsQuery.data?.items ?? [];
  const query = useFollowUps({ status: statusFilter || undefined });
  const followUps = query.data?.items ?? [];

  const createChecklistsQuery = useChecklists({ clientId: createClientId || undefined });
  const createChecklists = createClientId ? (createChecklistsQuery.data?.items ?? []) : [];
  const createChecklistDetailQuery = useChecklist(createChecklistId);
  const createChecklistItems = createChecklistDetailQuery.data?.items ?? [];

  const createFollowUp = useCreateFollowUp();

  const clientName = (id: string) =>
    clients.find((client) => client.id === id)?.legal_name ?? id.slice(0, 8);

  const chipClass = (active: boolean) =>
    `rounded-full border px-3 py-1.5 text-sm font-medium focus:outline-none focus:ring-2 focus:ring-emerald-300 ${
      active
        ? "border-emerald-400 bg-emerald-400 text-slate-950"
        : "border-slate-700 bg-slate-900 text-slate-200 hover:border-slate-500 hover:text-white"
    }`;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-white">Follow-ups</h1>
        <p className="mt-1 text-sm text-slate-400">
          Missing-document requests to clients, from draft to closure.
        </p>
      </div>

      {canReview ? (
        <section
          aria-labelledby="create-follow-up-heading"
          className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-4"
        >
          <h2 id="create-follow-up-heading" className="text-base font-semibold text-slate-100">
            Create draft
          </h2>
          {createdMessage ? (
            <p role="status" className="text-sm text-emerald-300">
              {createdMessage}
            </p>
          ) : null}
          {createError ? <ErrorAlert message={createError} requestId={createRequestId} /> : null}
          <form
            className="space-y-4"
            onSubmit={(event) => {
              event.preventDefault();
              setCreateError(null);
              setCreateRequestId(null);
              setCreatedMessage(null);
              createFollowUp.mutate(
                {
                  client_id: createClientId,
                  checklist_id: createChecklistId || null,
                  checklist_item_id: createChecklistItemId || null,
                  subject,
                  body,
                  channel: "EMAIL",
                },
                {
                  onSuccess: (created) => {
                    setCreatedMessage(`Draft created: ${created.subject}`);
                    setSubject("");
                    setBody("");
                    setCreateChecklistId("");
                    setCreateChecklistItemId("");
                    setSelectedFollowUpId(created.id);
                  },
                  onError: (error) => {
                    setCreateError(errorMessage(error, "Could not create this follow-up."));
                    setCreateRequestId(isApiError(error) ? error.requestId : null);
                  },
                },
              );
            }}
          >
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-1.5">
                <label
                  htmlFor="follow-up-client"
                  className="block text-sm font-medium text-slate-200"
                >
                  Client
                </label>
                <select
                  id="follow-up-client"
                  value={createClientId}
                  disabled={clientsQuery.isPending}
                  onChange={(event) => {
                    setCreateClientId(event.target.value);
                    setCreateChecklistId("");
                    setCreateChecklistItemId("");
                  }}
                  className={selectClass}
                >
                  <option value="">
                    {clientsQuery.isPending ? "Loading clients…" : "Select a client"}
                  </option>
                  {clients.map((client) => (
                    <option key={client.id} value={client.id}>
                      {client.display_name ?? client.legal_name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="space-y-1.5">
                <label
                  htmlFor="follow-up-subject"
                  className="block text-sm font-medium text-slate-200"
                >
                  Subject
                </label>
                <input
                  id="follow-up-subject"
                  value={subject}
                  onChange={(event) => setSubject(event.target.value)}
                  placeholder="e.g. April bank statements needed"
                  className={inputClass}
                />
              </div>
            </div>
            <div className="space-y-1.5">
              <label htmlFor="follow-up-body" className="block text-sm font-medium text-slate-200">
                Body
              </label>
              <textarea
                id="follow-up-body"
                rows={4}
                value={body}
                onChange={(event) => setBody(event.target.value)}
                placeholder="Please send the missing documents listed above."
                className={inputClass}
              />
            </div>
            {createClientId ? (
              <div className="grid gap-4 sm:grid-cols-2">
                <div className="space-y-1.5">
                  <label
                    htmlFor="follow-up-checklist"
                    className="block text-sm font-medium text-slate-200"
                  >
                    Checklist (optional)
                  </label>
                  <select
                    id="follow-up-checklist"
                    value={createChecklistId}
                    disabled={createChecklistsQuery.isPending}
                    onChange={(event) => {
                      setCreateChecklistId(event.target.value);
                      setCreateChecklistItemId("");
                    }}
                    className={selectClass}
                  >
                    <option value="">No checklist</option>
                    {createChecklists.map((checklist) => (
                      <option key={checklist.id} value={checklist.id}>
                        {clientName(checklist.client_id)} — {checklist.id.slice(0, 8)}… (
                        {checklist.readiness.mandatory_satisfied}/
                        {checklist.readiness.mandatory_total} mandatory)
                      </option>
                    ))}
                  </select>
                </div>
                {createChecklistId ? (
                  <div className="space-y-1.5">
                    <label
                      htmlFor="follow-up-checklist-item"
                      className="block text-sm font-medium text-slate-200"
                    >
                      Checklist item (optional)
                    </label>
                    <select
                      id="follow-up-checklist-item"
                      value={createChecklistItemId}
                      disabled={createChecklistDetailQuery.isPending}
                      onChange={(event) => setCreateChecklistItemId(event.target.value)}
                      className={selectClass}
                    >
                      <option value="">No specific item</option>
                      {createChecklistItems.map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.name}
                        </option>
                      ))}
                    </select>
                  </div>
                ) : null}
              </div>
            ) : null}
            <PrimaryButton
              type="submit"
              disabled={
                createFollowUp.isPending || !createClientId || !subject.trim() || !body.trim()
              }
            >
              {createFollowUp.isPending ? "Creating draft…" : "Create draft"}
            </PrimaryButton>
          </form>
        </section>
      ) : (
        <p className="text-sm text-slate-400">
          Your role cannot draft follow-ups. You can still view existing ones.
        </p>
      )}

      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          aria-pressed={statusFilter === ""}
          onClick={() => setStatusFilter("")}
          className={chipClass(statusFilter === "")}
        >
          All
        </button>
        {STATUSES.map((status) => (
          <button
            key={status}
            type="button"
            aria-pressed={statusFilter === status}
            onClick={() => setStatusFilter(status)}
            className={chipClass(statusFilter === status)}
          >
            {status}
          </button>
        ))}
      </div>

      {query.isPending ? (
        <LoadingState label="Loading follow-ups…" />
      ) : query.isError ? (
        <div className="space-y-4">
          <ErrorAlert
            message={errorMessage(query.error, "Could not load follow-ups.")}
            requestId={isApiError(query.error) ? query.error.requestId : null}
          />
          <GhostButton onClick={() => query.refetch()}>Try again</GhostButton>
        </div>
      ) : followUps.length === 0 ? (
        statusFilter ? (
          <EmptyState
            title="No follow-ups with this status"
            description="Try a different status filter."
          />
        ) : (
          <EmptyState
            title="No follow-ups yet"
            description="Create a draft above to request missing documents from a client."
          />
        )
      ) : (
        <>
          <p aria-live="polite" className="text-sm text-slate-400">
            Showing {followUps.length} follow-up{followUps.length === 1 ? "" : "s"}
          </p>
          <ul className="divide-y divide-slate-800 rounded-xl border border-slate-800 bg-slate-900/60">
            {followUps.map((followUp) => (
              <li key={followUp.id} className="px-5 py-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 space-y-1">
                    <p className="flex flex-wrap items-center gap-2 font-medium text-slate-100">
                      {followUp.subject} <StatusBadge status={followUp.status} />
                    </p>
                    <p className="text-sm text-slate-400">
                      {clientName(followUp.client_id)} · {followUp.channel} · Created{" "}
                      {formatDateTime(followUp.created_at)}
                      {followUp.sent_at ? ` · Sent ${formatDateTime(followUp.sent_at)}` : ""}
                    </p>
                  </div>
                  <GhostButton
                    aria-label={`View follow-up ${followUp.subject}`}
                    aria-expanded={selectedFollowUpId === followUp.id}
                    onClick={() => setSelectedFollowUpId(followUp.id)}
                  >
                    View
                  </GhostButton>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}

      {selectedFollowUpId ? (
        <FollowUpDetailPanel
          key={selectedFollowUpId}
          followUpId={selectedFollowUpId}
          clientName={clientName}
        />
      ) : null}
    </div>
  );
}
