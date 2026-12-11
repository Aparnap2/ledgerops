"use client";

import { useMemo, useState } from "react";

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
  type ChecklistItemOut,
  type ChecklistItemStatus,
  type ChecklistOut,
  type ReadinessOut,
  useChecklist,
  useChecklists,
  useChecklistTemplates,
  useClientOptions,
  useDocuments,
  useInstantiateChecklist,
  useLinkChecklistEvidence,
  usePatchChecklistItem,
  usePeriods,
  useUnlinkChecklistEvidence,
} from "@/lib/api/hooks";

const selectClass =
  "w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40 disabled:opacity-60";
const inputClass =
  "w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-400 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40";

function percentLabel(readiness: ReadinessOut): string {
  if (readiness.percent_satisfied === null) return "No mandatory items";
  return `${Math.round(readiness.percent_satisfied * 100)}% satisfied`;
}

function ReadinessBar({ readiness }: { readiness: ReadinessOut }) {
  const percent = readiness.percent_satisfied === null ? 0 : readiness.percent_satisfied * 100;
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium text-slate-100">{percentLabel(readiness)}</span>
        <span className="text-slate-400">
          {readiness.mandatory_satisfied} of {readiness.mandatory_total} mandatory satisfied
        </span>
        {readiness.waived_count > 0 ? (
          <span className="text-slate-400">· {readiness.waived_count} waived</span>
        ) : null}
      </div>
      <div
        role="progressbar"
        aria-label="Mandatory items satisfied"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(percent)}
        aria-valuetext={percentLabel(readiness)}
        className="h-2.5 w-full overflow-hidden rounded-full bg-slate-800"
      >
        <div className="h-full rounded-full bg-emerald-400" style={{ width: `${percent}%` }} />
      </div>
      {readiness.mandatory_missing.length > 0 ? (
        <p className="text-sm text-slate-400">
          Missing mandatory:{" "}
          {readiness.mandatory_missing.map((missing, index) => (
            <span key={missing.item_id}>
              {index > 0 ? ", " : ""}
              <span className="inline-flex items-center rounded-full border border-amber-500/40 bg-amber-950/60 px-2 py-0.5 text-xs font-medium text-amber-300">
                {missing.name}
              </span>
            </span>
          ))}
        </p>
      ) : readiness.mandatory_total > 0 ? (
        <p className="text-sm text-emerald-300">All mandatory items satisfied</p>
      ) : null}
    </div>
  );
}

interface ItemRowProps {
  checklistId: string;
  item: ChecklistItemOut;
  clientId: string;
  canReview: boolean;
  canApprove: boolean;
  canLink: boolean;
}

function ChecklistItemRow({
  checklistId,
  item,
  clientId,
  canReview,
  canApprove,
  canLink,
}: ItemRowProps) {
  const patch = usePatchChecklistItem(checklistId);
  const linkEvidence = useLinkChecklistEvidence(checklistId);
  const unlinkEvidence = useUnlinkChecklistEvidence(checklistId);
  const documentsQuery = useDocuments({ clientId });
  const documents = documentsQuery.data?.pages.flatMap((page) => page.items) ?? [];

  const [actionError, setActionError] = useState<string | null>(null);
  const [waiveOpen, setWaiveOpen] = useState(false);
  const [waiveReason, setWaiveReason] = useState("");
  const [linkOpen, setLinkOpen] = useState(false);
  const [documentId, setDocumentId] = useState("");

  const busy = patch.isPending || linkEvidence.isPending || unlinkEvidence.isPending;

  const onError = (error: unknown) => {
    setActionError(errorMessage(error, "Could not update this item."));
  };

  const patchStatus = (status: ChecklistItemStatus, waiveReasonValue?: string) => {
    setActionError(null);
    patch.mutate(
      { itemId: item.id, status, waiveReason: waiveReasonValue },
      {
        onSuccess: () => {
          setWaiveOpen(false);
          setWaiveReason("");
        },
        onError,
      },
    );
  };

  const isMissing = ["NOT_REQUESTED", "REQUESTED", "REJECTED"].includes(item.status);

  return (
    <tr>
      <td className="px-4 py-3">
        <span className="font-medium text-slate-100">{item.name}</span>
        {item.condition ? (
          <span className="block text-xs text-slate-500">{item.condition}</span>
        ) : null}
        {item.document_types.length > 0 ? (
          <span className="block text-xs text-slate-500">{item.document_types.join(", ")}</span>
        ) : null}
        {item.waived_reason ? (
          <span className="block text-xs text-slate-400">Waived: {item.waived_reason}</span>
        ) : null}
        {actionError ? (
          <span className="mt-1 block text-xs text-red-300">{actionError}</span>
        ) : null}
      </td>
      <td className="px-4 py-3">
        {item.required ? (
          <span className="inline-flex items-center rounded-full border border-emerald-500/40 bg-emerald-950/60 px-2 py-0.5 text-xs font-medium text-emerald-300">
            Required
          </span>
        ) : (
          <span className="text-slate-400">Optional</span>
        )}
      </td>
      <td className="px-4 py-3">
        <StatusBadge status={item.status} />
      </td>
      <td className="px-4 py-3 text-slate-300">
        <span>{item.evidence?.length ?? 0} linked</span>
        {(item.evidence?.length ?? 0) > 0 ? (
          <span className="mt-1 block space-y-1">
            {item.evidence?.map((link) => (
              <span key={link.id} className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-xs text-slate-400">
                  {documents.find((d) => d.id === link.document_id)?.original_filename ??
                    `${link.document_id.slice(0, 8)}…`}
                </span>
                {canReview ? (
                  <button
                    type="button"
                    disabled={busy}
                    aria-label={`Unlink evidence ${link.document_id} from ${item.name}`}
                    onClick={() => {
                      setActionError(null);
                      unlinkEvidence.mutate({ itemId: item.id, evidenceId: link.id }, { onError });
                    }}
                    className="text-xs text-emerald-300 underline hover:text-emerald-200 focus:outline-none focus:ring-2 focus:ring-emerald-300 rounded disabled:opacity-60"
                  >
                    Unlink
                  </button>
                ) : null}
              </span>
            ))}
          </span>
        ) : null}
      </td>
      <td className="px-4 py-3">
        <div className="flex flex-wrap gap-2">
          {canReview && isMissing ? (
            <GhostButton
              disabled={busy}
              aria-label={`Mark ${item.name} received`}
              onClick={() => patchStatus("RECEIVED")}
            >
              Mark received
            </GhostButton>
          ) : null}
          {canReview && item.status === "RECEIVED" ? (
            <GhostButton
              disabled={busy}
              aria-label={`Mark ${item.name} under review`}
              onClick={() => patchStatus("UNDER_REVIEW")}
            >
              Mark under review
            </GhostButton>
          ) : null}
          {canReview && item.status === "UNDER_REVIEW" ? (
            <>
              <PrimaryButton
                disabled={busy}
                aria-label={`Accept ${item.name}`}
                onClick={() => patchStatus("ACCEPTED")}
              >
                Accept
              </PrimaryButton>
              <GhostButton
                disabled={busy}
                aria-label={`Reject ${item.name}`}
                onClick={() => patchStatus("REJECTED")}
              >
                Reject
              </GhostButton>
            </>
          ) : null}
          {canApprove && item.status !== "WAIVED" && item.status !== "ACCEPTED" ? (
            <GhostButton
              disabled={busy}
              aria-label={`Waive ${item.name}`}
              onClick={() => setWaiveOpen((open) => !open)}
              aria-expanded={waiveOpen}
            >
              Waive
            </GhostButton>
          ) : null}
          {canLink ? (
            <GhostButton
              disabled={documentsQuery.isPending}
              aria-label={`Link evidence for ${item.name}`}
              onClick={() => setLinkOpen((open) => !open)}
              aria-expanded={linkOpen}
            >
              Link evidence
            </GhostButton>
          ) : null}
        </div>

        {waiveOpen ? (
          <form
            className="mt-3 space-y-2"
            onSubmit={(event) => {
              event.preventDefault();
              if (waiveReason.trim()) patchStatus("WAIVED", waiveReason.trim());
            }}
          >
            <label
              htmlFor={`waive-reason-${item.id}`}
              className="block text-sm font-medium text-slate-200"
            >
              Waive reason for {item.name}
            </label>
            <input
              id={`waive-reason-${item.id}`}
              value={waiveReason}
              onChange={(event) => setWaiveReason(event.target.value)}
              placeholder="Why is this item waived?"
              className={inputClass}
            />
            <div className="flex gap-2">
              <PrimaryButton type="submit" disabled={busy || waiveReason.trim().length === 0}>
                Confirm waive
              </PrimaryButton>
              <GhostButton type="button" onClick={() => setWaiveOpen(false)}>
                Cancel
              </GhostButton>
            </div>
          </form>
        ) : null}

        {linkOpen ? (
          <form
            className="mt-3 space-y-2"
            onSubmit={(event) => {
              event.preventDefault();
              if (!documentId) return;
              setActionError(null);
              linkEvidence.mutate(
                { itemId: item.id, documentId },
                {
                  onSuccess: () => {
                    setLinkOpen(false);
                    setDocumentId("");
                  },
                  onError,
                },
              );
            }}
          >
            {documentsQuery.isError ? (
              <p className="text-sm text-red-300">Could not load documents for this client.</p>
            ) : documents.length === 0 ? (
              <p className="text-sm text-slate-400">No documents for this client yet.</p>
            ) : (
              <DocumentPicker
                id={`evidence-document-${item.id}`}
                label={`Document for ${item.name}`}
                documents={documents}
                value={documentId}
                onChange={setDocumentId}
              />
            )}
            <div className="flex gap-2">
              <PrimaryButton type="submit" disabled={busy || !documentId}>
                Link document
              </PrimaryButton>
              <GhostButton type="button" onClick={() => setLinkOpen(false)}>
                Cancel
              </GhostButton>
            </div>
          </form>
        ) : null}
      </td>
    </tr>
  );
}

export default function ChecklistsPage() {
  const session = useSession();
  const permissions = session.tenant.permissions;
  const canManage = permissions.includes("manage_clients");
  // Backend: PATCH item + unlink require review_documents; evidence link
  // allows review_documents or upload_documents.
  const canReview = permissions.includes("review_documents");
  const canApprove = permissions.includes("approve_documents");
  const canLink =
    permissions.includes("review_documents") || permissions.includes("upload_documents");

  const [clientId, setClientId] = useState("");
  const [periodId, setPeriodId] = useState("");
  const [templateId, setTemplateId] = useState("");
  const [selectedChecklistId, setSelectedChecklistId] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionRequestId, setActionRequestId] = useState<string | null>(null);

  const clientsQuery = useClientOptions();
  const clients = clientsQuery.data?.items ?? [];
  const templatesQuery = useChecklistTemplates();
  const templates = templatesQuery.data?.items ?? [];
  const periodsQuery = usePeriods(clientId || "none");
  const periods = periodsQuery.data?.pages.flatMap((page) => page.items) ?? [];

  const listQuery = useChecklists({ clientId: clientId || undefined });
  const instances: ChecklistOut[] = listQuery.data?.items ?? [];
  const detailQuery = useChecklist(selectedChecklistId);
  const detail = detailQuery.data;
  const instantiate = useInstantiateChecklist(clientId);

  const clientName = (id: string) =>
    clients.find((client) => client.id === id)?.legal_name ?? id.slice(0, 8);
  const templateName = (id: string) =>
    templates.find((template) => template.id === id)?.name ?? id.slice(0, 8);

  const selectedTemplate = useMemo(
    () => templates.find((template) => template.id === templateId),
    [templates, templateId],
  );

  const onInstantiateError = (error: unknown) => {
    setActionError(errorMessage(error, "Could not instantiate checklist."));
    setActionRequestId(isApiError(error) ? error.requestId : null);
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-white">Checklists</h1>
        <p className="mt-1 text-sm text-slate-400">
          Period checklists for client documents, with mandatory-item readiness.
        </p>
      </div>

      {actionError ? <ErrorAlert message={actionError} requestId={actionRequestId} /> : null}

      <section
        aria-labelledby="instantiate-heading"
        className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-4"
      >
        <h2 id="instantiate-heading" className="text-base font-semibold text-slate-100">
          Start a checklist
        </h2>
        <div className="grid gap-4 sm:grid-cols-3">
          <div className="space-y-1.5">
            <label htmlFor="checklist-client" className="block text-sm font-medium text-slate-200">
              Client
            </label>
            <select
              id="checklist-client"
              value={clientId}
              disabled={clientsQuery.isPending}
              onChange={(event) => {
                setClientId(event.target.value);
                setPeriodId("");
                setSelectedChecklistId("");
              }}
              className={selectClass}
            >
              <option value="">
                {clientsQuery.isPending ? "Loading clients…" : "All clients"}
              </option>
              {clients.map((client) => (
                <option key={client.id} value={client.id}>
                  {client.display_name ?? client.legal_name}
                </option>
              ))}
            </select>
          </div>
          <div className="space-y-1.5">
            <label htmlFor="checklist-period" className="block text-sm font-medium text-slate-200">
              Accounting period
            </label>
            <select
              id="checklist-period"
              value={periodId}
              disabled={!clientId || periodsQuery.isPending}
              onChange={(event) => setPeriodId(event.target.value)}
              className={selectClass}
            >
              <option value="">No period</option>
              {periods.map((period) => (
                <option key={period.id} value={period.id}>
                  {period.period_start} → {period.period_end} ({period.status})
                </option>
              ))}
            </select>
          </div>
          <div className="space-y-1.5">
            <label
              htmlFor="checklist-template"
              className="block text-sm font-medium text-slate-200"
            >
              Checklist template
            </label>
            <select
              id="checklist-template"
              value={templateId}
              disabled={templatesQuery.isPending}
              onChange={(event) => setTemplateId(event.target.value)}
              className={selectClass}
            >
              <option value="">
                {templatesQuery.isPending ? "Loading templates…" : "Select a template"}
              </option>
              {templates.map((template) => (
                <option key={template.id} value={template.id}>
                  {template.name} ({template.items?.length ?? 0} items)
                </option>
              ))}
            </select>
          </div>
        </div>
        {selectedTemplate ? (
          <p className="text-sm text-slate-400">
            {selectedTemplate.items?.length ?? 0} items:{" "}
            {selectedTemplate.items?.map((item) => item.name).join(", ") || "none"}
          </p>
        ) : null}
        {templatesQuery.isError ? (
          <ErrorAlert
            message={errorMessage(templatesQuery.error, "Could not load checklist templates.")}
            requestId={isApiError(templatesQuery.error) ? templatesQuery.error.requestId : null}
          />
        ) : null}
        {canManage ? (
          <PrimaryButton
            disabled={!clientId || !templateId || instantiate.isPending}
            onClick={() => {
              setActionError(null);
              setActionRequestId(null);
              instantiate.mutate(
                { template_id: templateId, period_id: periodId || null },
                {
                  onSuccess: (created) => setSelectedChecklistId(created.id),
                  onError: onInstantiateError,
                },
              );
            }}
          >
            {instantiate.isPending ? "Starting checklist…" : "Instantiate checklist"}
          </PrimaryButton>
        ) : (
          <p className="text-sm text-slate-400">
            Your role cannot start checklists. You can still open and review existing ones.
          </p>
        )}
      </section>

      {listQuery.isPending ? (
        <LoadingState label="Loading checklists…" />
      ) : listQuery.isError ? (
        <div className="space-y-4">
          <ErrorAlert
            message={errorMessage(listQuery.error, "Could not load checklists.")}
            requestId={isApiError(listQuery.error) ? listQuery.error.requestId : null}
          />
          <GhostButton onClick={() => listQuery.refetch()}>Try again</GhostButton>
        </div>
      ) : instances.length === 0 ? (
        <EmptyState
          title="No checklists yet"
          description="Select a client and template above to start the first period checklist."
        />
      ) : (
        <section aria-labelledby="instances-heading" className="space-y-3">
          <h2 id="instances-heading" className="text-base font-semibold text-slate-100">
            Checklist instances
          </h2>
          <ul className="divide-y divide-slate-800 rounded-xl border border-slate-800 bg-slate-900/60">
            {instances.map((instance) => (
              <li key={instance.id} className="px-5 py-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 space-y-1">
                    <p className="font-medium text-slate-100">
                      {clientName(instance.client_id)} — {templateName(instance.template_id)}
                    </p>
                    <p className="text-sm text-slate-400">
                      {percentLabel(instance.readiness)} · {instance.readiness.mandatory_satisfied}/
                      {instance.readiness.mandatory_total} mandatory
                      {instance.period_id ? "" : " · No period"} · Created{" "}
                      {formatDateTime(instance.created_at)}
                    </p>
                    <ReadinessBar readiness={instance.readiness} />
                  </div>
                  <GhostButton
                    aria-label={`Open checklist for ${clientName(instance.client_id)}`}
                    aria-expanded={selectedChecklistId === instance.id}
                    onClick={() => setSelectedChecklistId(instance.id)}
                  >
                    Open checklist
                  </GhostButton>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      {selectedChecklistId ? (
        detailQuery.isPending ? (
          <LoadingState label="Loading checklist detail…" />
        ) : detailQuery.isError ? (
          <div className="space-y-4">
            <ErrorAlert
              message={errorMessage(detailQuery.error, "Could not load this checklist.")}
              requestId={isApiError(detailQuery.error) ? detailQuery.error.requestId : null}
            />
            <GhostButton onClick={() => detailQuery.refetch()}>Try again</GhostButton>
          </div>
        ) : detail ? (
          <section
            aria-labelledby="checklist-detail-heading"
            className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-4"
          >
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2
                  id="checklist-detail-heading"
                  className="text-base font-semibold text-slate-100"
                >
                  Checklist detail
                </h2>
                <p className="mt-1 text-sm text-slate-400">
                  {clientName(detail.client_id)} — {templateName(detail.template_id)}
                  {detail.period_id ? "" : " · No period"} · Created{" "}
                  {formatDateTime(detail.created_at)}
                </p>
              </div>
              <GhostButton onClick={() => detailQuery.refetch()}>Refresh</GhostButton>
            </div>
            <ReadinessBar readiness={detail.readiness} />
            {(detail.items?.length ?? 0) === 0 ? (
              <EmptyState
                title="No items in this checklist"
                description="This template has no items, so there is nothing to track."
              />
            ) : (
              <div className="overflow-x-auto rounded-lg border border-slate-800">
                <table className="w-full text-left text-sm">
                  <caption className="sr-only">Checklist items</caption>
                  <thead className="bg-slate-900 text-slate-400">
                    <tr>
                      <th scope="col" className="px-4 py-3 font-medium">
                        Item
                      </th>
                      <th scope="col" className="px-4 py-3 font-medium">
                        Requirement
                      </th>
                      <th scope="col" className="px-4 py-3 font-medium">
                        Status
                      </th>
                      <th scope="col" className="px-4 py-3 font-medium">
                        Evidence
                      </th>
                      <th scope="col" className="px-4 py-3 font-medium">
                        Actions
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800 bg-slate-900/40">
                    {detail.items?.map((item) => (
                      <ChecklistItemRow
                        key={item.id}
                        checklistId={detail.id}
                        item={item}
                        clientId={detail.client_id}
                        canReview={canReview}
                        canApprove={canApprove}
                        canLink={canLink}
                      />
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        ) : null
      ) : null}
    </div>
  );
}
