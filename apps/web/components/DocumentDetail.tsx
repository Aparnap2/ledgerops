"use client";

import Link from "next/link";
import { ErrorAlert, formatDateTime, GhostButton, StatusBadge } from "@/components/ui";
import { apiBaseUrl } from "@/lib/api/client";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useClientOptions, useDocument } from "@/lib/api/hooks";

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
      <p className="text-sm text-slate-400">Loading document…</p>
      <div className="animate-pulse space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <div className="h-5 w-1/3 rounded bg-slate-800" />
        <div className="h-4 w-2/3 rounded bg-slate-800" />
        <div className="h-4 w-1/2 rounded bg-slate-800" />
        <div className="h-4 w-3/4 rounded bg-slate-800" />
      </div>
    </div>
  );
}

export default function DocumentDetail({ documentId }: { documentId: string }) {
  const clientsQuery = useClientOptions();
  const query = useDocument(documentId);

  if (query.isPending) return <Skeleton />;

  if (query.isError) {
    const notFound = isApiError(query.error) && query.error.status === 404;
    return (
      <div className="space-y-4">
        <ErrorAlert
          message={
            notFound
              ? "This document does not exist in your firm."
              : errorMessage(query.error, "Could not load this document.")
          }
          requestId={isApiError(query.error) ? query.error.requestId : null}
        />
        <div className="flex gap-3">
          <GhostButton onClick={() => query.refetch()}>Try again</GhostButton>
          <Link
            href="/documents"
            className="inline-flex items-center rounded-lg border border-slate-700 px-4 py-2.5 text-sm text-slate-200 hover:border-slate-500 hover:text-white focus:outline-none focus:ring-2 focus:ring-emerald-300"
          >
            Back to inbox
          </Link>
        </div>
      </div>
    );
  }

  const document = query.data;
  const clientName = document.client_id
    ? (clientsQuery.data?.items.find((c) => c.id === document.client_id)?.legal_name ??
      document.client_id)
    : "—";
  const run = document.latest_run;

  return (
    <div className="space-y-8">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <Link
            href="/documents"
            className="text-sm text-emerald-300 hover:text-emerald-200 focus:outline-none focus:ring-2 focus:ring-emerald-300 rounded"
          >
            ← Document inbox
          </Link>
          <h1 className="mt-2 break-words text-2xl font-semibold tracking-tight text-white">
            {document.original_filename}
          </h1>
        </div>
        <a
          href={`${apiBaseUrl}/api/documents/${document.id}/download`}
          className="inline-flex items-center justify-center rounded-lg bg-emerald-400 px-4 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-emerald-300 focus:outline-none focus:ring-2 focus:ring-emerald-200"
        >
          Download
        </a>
      </div>

      <section
        aria-labelledby="document-details-heading"
        className="rounded-xl border border-slate-800 bg-slate-900/60 px-5"
      >
        <h2 id="document-details-heading" className="pt-4 text-base font-semibold text-slate-100">
          Document information
        </h2>
        <dl className="divide-y divide-slate-800 pb-2">
          <DetailRow term="Status">
            <StatusBadge status={document.status} />
          </DetailRow>
          <DetailRow term="Client">{clientName}</DetailRow>
          <DetailRow term="Document type">{document.document_type ?? "—"}</DetailRow>
          <DetailRow term="MIME type">{document.mime_type}</DetailRow>
          <DetailRow term="SHA-256">
            <span className="font-mono text-xs sm:text-sm">{document.sha256}</span>
          </DetailRow>
          <DetailRow term="Size">{document.file_size_bytes} bytes</DetailRow>
          <DetailRow term="Source">{document.source_channel}</DetailRow>
          <DetailRow term="Received">{formatDateTime(document.received_at)}</DetailRow>
        </dl>
      </section>

      <section aria-labelledby="versions-heading">
        <h2 id="versions-heading" className="text-lg font-semibold text-slate-100">
          Versions
        </h2>
        <ol className="mt-3 space-y-2">
          {document.versions.map((version) => (
            <li
              key={version.id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-900/60 px-4 py-3 text-sm"
            >
              <span className="font-medium text-slate-100">v{version.version_number}</span>
              <span className="font-mono text-xs text-slate-400">
                {version.sha256.slice(0, 16)}…
              </span>
              <span className="text-slate-400">{formatDateTime(version.created_at)}</span>
            </li>
          ))}
        </ol>
      </section>

      <section aria-labelledby="run-heading">
        <h2 id="run-heading" className="text-lg font-semibold text-slate-100">
          Latest processing run
        </h2>
        {run ? (
          <div className="mt-3 rounded-xl border border-slate-800 bg-slate-900/60 px-5">
            <dl className="divide-y divide-slate-800">
              <DetailRow term="Status">
                <StatusBadge status={run.status} />
              </DetailRow>
              <DetailRow term="Correlation ID">
                <span className="font-mono text-xs sm:text-sm">{run.correlation_id ?? "—"}</span>
              </DetailRow>
              <DetailRow term="Created">{formatDateTime(run.created_at)}</DetailRow>
              {run.error_type ? (
                <DetailRow term="Error">
                  {run.error_type}
                  {run.error_message ? `: ${run.error_message}` : ""}
                </DetailRow>
              ) : null}
            </dl>
          </div>
        ) : (
          <p className="mt-3 text-sm text-slate-400">No processing runs yet.</p>
        )}
      </section>
    </div>
  );
}
