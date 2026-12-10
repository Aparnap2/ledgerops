"use client";

import Link from "next/link";
import { useState } from "react";

import { useSession } from "@/components/AuthGate";
import DocumentUploadDialog from "@/components/DocumentUploadDialog";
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
import { useClientOptions, useDocuments } from "@/lib/api/hooks";

const STATUSES = [
  "RECEIVED",
  "CLASSIFYING",
  "EXTRACTING",
  "VALIDATING",
  "REVIEW_REQUIRED",
  "APPROVED",
  "EXPORTED",
  "REJECTED",
  "FAILED",
  "ARCHIVED",
] as const;

const DOCUMENT_TYPES = [
  "PURCHASE_INVOICE",
  "SALES_INVOICE",
  "CREDIT_NOTE",
  "DEBIT_NOTE",
  "RECEIPT",
  "BANK_STATEMENT",
  "EXPENSE_BILL",
  "PURCHASE_ORDER",
  "DELIVERY_NOTE",
] as const;

const selectClass =
  "w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40";

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export default function DocumentsPage() {
  const session = useSession();
  const canUpload = session.tenant.permissions.includes("upload_documents");
  const [uploadOpen, setUploadOpen] = useState(false);
  const [clientId, setClientId] = useState("");
  const [status, setStatus] = useState("");
  const [documentType, setDocumentType] = useState("");
  const [receivedFrom, setReceivedFrom] = useState("");
  const [receivedTo, setReceivedTo] = useState("");

  const clientsQuery = useClientOptions();
  const clients = clientsQuery.data?.items ?? [];

  const query = useDocuments({
    clientId: clientId || undefined,
    status: status || undefined,
    documentType: documentType || undefined,
    receivedFrom: receivedFrom ? `${receivedFrom}T00:00:00Z` : undefined,
    receivedTo: receivedTo ? `${receivedTo}T23:59:59Z` : undefined,
  });
  const documents = query.data?.pages.flatMap((page) => page.items) ?? [];
  const filtering = Boolean(clientId || status || documentType || receivedFrom || receivedTo);
  const nextPageFailed = query.isError && query.data !== undefined;

  const clientName = (id: string | null) => {
    if (!id) return "—";
    return clients.find((c) => c.id === id)?.legal_name ?? id.slice(0, 8);
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-white">Document inbox</h1>
          <p className="mt-1 text-sm text-slate-400">
            Uploaded documents and their processing status.
          </p>
        </div>
        {canUpload ? (
          <PrimaryButton onClick={() => setUploadOpen(true)}>Upload document</PrimaryButton>
        ) : null}
      </div>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="space-y-1.5">
          <label htmlFor="filter-client" className="block text-sm font-medium text-slate-200">
            Client
          </label>
          <select
            id="filter-client"
            value={clientId}
            onChange={(e) => setClientId(e.target.value)}
            className={selectClass}
          >
            <option value="">All clients</option>
            {clients.map((client) => (
              <option key={client.id} value={client.id}>
                {client.display_name ?? client.legal_name}
              </option>
            ))}
          </select>
        </div>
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
          <label htmlFor="filter-type" className="block text-sm font-medium text-slate-200">
            Document type
          </label>
          <select
            id="filter-type"
            value={documentType}
            onChange={(e) => setDocumentType(e.target.value)}
            className={selectClass}
          >
            <option value="">Any type</option>
            {DOCUMENT_TYPES.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div className="space-y-1.5">
            <label htmlFor="filter-from" className="block text-sm font-medium text-slate-200">
              Received from
            </label>
            <input
              id="filter-from"
              type="date"
              value={receivedFrom}
              onChange={(e) => setReceivedFrom(e.target.value)}
              className={selectClass}
            />
          </div>
          <div className="space-y-1.5">
            <label htmlFor="filter-to" className="block text-sm font-medium text-slate-200">
              Received to
            </label>
            <input
              id="filter-to"
              type="date"
              value={receivedTo}
              onChange={(e) => setReceivedTo(e.target.value)}
              className={selectClass}
            />
          </div>
        </div>
      </div>

      {query.isPending ? (
        <LoadingState label="Loading documents…" />
      ) : query.isError && !query.data ? (
        <div className="space-y-4">
          <ErrorAlert
            message={errorMessage(query.error, "Could not load documents.")}
            requestId={isApiError(query.error) ? query.error.requestId : null}
          />
          <GhostButton onClick={() => query.refetch()}>Try again</GhostButton>
        </div>
      ) : documents.length === 0 ? (
        filtering ? (
          <EmptyState
            title="No documents match these filters"
            description="Try a different client, status, type or date range."
          />
        ) : (
          <EmptyState
            title="No documents yet"
            description="Upload a document to see it here with its processing status."
          ></EmptyState>
        )
      ) : (
        <>
          <p aria-live="polite" className="text-sm text-slate-400">
            Showing {documents.length} document{documents.length === 1 ? "" : "s"}
          </p>
          <div className="overflow-x-auto rounded-xl border border-slate-800">
            <table className="w-full text-left text-sm">
              <caption className="sr-only">Uploaded documents</caption>
              <thead className="bg-slate-900 text-slate-400">
                <tr>
                  <th scope="col" className="px-4 py-3 font-medium">
                    File
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Client
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Type
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Status
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Received
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Size
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800 bg-slate-900/40">
                {documents.map((document) => (
                  <tr key={document.id}>
                    <td className="px-4 py-3">
                      <Link
                        href={`/documents/${document.id}`}
                        className="font-medium text-slate-100 hover:text-emerald-200 focus:outline-none focus:ring-2 focus:ring-emerald-300 rounded"
                      >
                        {document.original_filename}
                      </Link>
                      <span className="block font-mono text-xs text-slate-500">
                        {document.sha256.slice(0, 12)}…
                      </span>
                    </td>
                    <td className="px-4 py-3 text-slate-300">{clientName(document.client_id)}</td>
                    <td className="px-4 py-3 text-slate-300">{document.document_type ?? "—"}</td>
                    <td className="px-4 py-3">
                      <StatusBadge status={document.status} />
                    </td>
                    <td className="px-4 py-3 text-slate-400">
                      {formatDateTime(document.received_at)}
                    </td>
                    <td className="px-4 py-3 text-slate-400">
                      {formatBytes(document.file_size_bytes)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {nextPageFailed ? (
            <div className="space-y-3">
              <ErrorAlert
                message={errorMessage(query.error, "Could not load more documents.")}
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
              {query.isFetchingNextPage ? "Loading…" : "Load more documents"}
            </GhostButton>
          ) : null}
        </>
      )}

      <DocumentUploadDialog open={uploadOpen} onClose={() => setUploadOpen(false)} />
    </div>
  );
}
