"use client";

import Link from "next/link";
import { useRef, useState } from "react";
import { SeverityBadge } from "@/app/(app)/exceptions/page";
import { useSession } from "@/components/AuthGate";
import {
  ErrorAlert,
  formatDateTime,
  GhostButton,
  PrimaryButton,
  StatusBadge,
} from "@/components/ui";
import { apiBaseUrl } from "@/lib/api/client";
import { errorMessage, isApiError } from "@/lib/api/errors";
import {
  type ReviewBundleOut,
  useCreateApproval,
  useCreateCorrection,
  useCreateExport,
  useReviewBundle,
} from "@/lib/api/hooks";

const FIELD_ORDER = [
  "supplier_name",
  "supplier_gstin",
  "buyer_name",
  "buyer_gstin",
  "invoice_number",
  "invoice_date",
  "due_date",
  "taxable_value",
  "cgst",
  "sgst",
  "igst",
  "grand_total",
] as const;

const CORRECTABLE_FIELDS = [
  "supplier_name",
  "supplier_gstin",
  "buyer_name",
  "buyer_gstin",
  "invoice_number",
  "invoice_date",
  "due_date",
  "taxable_value",
  "cgst",
  "sgst",
  "igst",
  "grand_total",
] as const;

const MONEY_FIELDS = new Set(["taxable_value", "cgst", "sgst", "igst", "grand_total"]);
const DATE_FIELDS = new Set(["invoice_date", "due_date"]);

type Evidenced = {
  value: unknown;
  page?: number | null;
  confidence?: string | null;
  source_text?: string | null;
};

function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    if (typeof record.amount === "string") {
      return `${record.amount} ${String(record.currency ?? "")}`.trim();
    }
    return JSON.stringify(value);
  }
  return String(value);
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-4">
      <h2 className="text-base font-semibold text-slate-100">{title}</h2>
      <div className="mt-3">{children}</div>
    </section>
  );
}

export default function ReviewWorkspace({ documentId }: { documentId: string }) {
  const session = useSession();
  const bundleQuery = useReviewBundle(documentId);
  const correction = useCreateCorrection(documentId);
  const approval = useCreateApproval(documentId);
  const exportMutation = useCreateExport(documentId);

  const [correctionField, setCorrectionField] = useState<string>("invoice_number");
  const [correctionValue, setCorrectionValue] = useState("");
  const [correctionError, setCorrectionError] = useState<string | null>(null);
  const correctionKey = useRef(crypto.randomUUID());
  const [comments, setComments] = useState("");
  const [decisionError, setDecisionError] = useState<string | null>(null);
  const [exportFormat, setExportFormat] = useState<"CSV" | "JSON">("CSV");
  const [exportError, setExportError] = useState<string | null>(null);
  const exportKey = useRef(crypto.randomUUID());

  if (bundleQuery.isPending) {
    return (
      <div role="status" aria-busy="true" className="space-y-4">
        <p className="text-sm text-slate-400">Loading review bundle…</p>
        <div className="grid gap-6 lg:grid-cols-2">
          <div className="animate-pulse rounded-xl border border-slate-800 bg-slate-900/60 p-5">
            <div className="h-64 rounded bg-slate-800" />
          </div>
          <div className="animate-pulse space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-5">
            <div className="h-5 w-1/3 rounded bg-slate-800" />
            <div className="h-4 w-2/3 rounded bg-slate-800" />
            <div className="h-4 w-1/2 rounded bg-slate-800" />
          </div>
        </div>
      </div>
    );
  }

  if (bundleQuery.isError) {
    const notFound = isApiError(bundleQuery.error) && bundleQuery.error.status === 404;
    return (
      <div className="space-y-4">
        <ErrorAlert
          message={
            notFound
              ? "This document does not exist in your firm."
              : errorMessage(bundleQuery.error, "Could not load the review bundle.")
          }
          requestId={isApiError(bundleQuery.error) ? bundleQuery.error.requestId : null}
        />
        <div className="flex gap-3">
          <GhostButton onClick={() => bundleQuery.refetch()}>Try again</GhostButton>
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

  const bundle: ReviewBundleOut = bundleQuery.data;
  const doc = bundle.document;
  const extraction = bundle.extraction;
  const evidenced = (extraction?.extracted_data ?? {}) as Record<string, Evidenced>;
  const latestCorrectionByField = new Map<string, (typeof bundle.corrections)[number]>();
  for (const correction of bundle.corrections) {
    if (!latestCorrectionByField.has(correction.field_name)) {
      latestCorrectionByField.set(correction.field_name, correction);
    }
  }
  const issues =
    (bundle.validation?.results as { issues?: Array<Record<string, unknown>> } | undefined)
      ?.issues ?? [];
  const canApprove = session.tenant.permissions.includes("approve_documents");
  const canExport = session.tenant.permissions.includes("export_documents");
  const busy = correction.isPending || approval.isPending || exportMutation.isPending;

  const submitCorrection = () => {
    if (!extraction) return;
    setCorrectionError(null);
    let value: unknown = correctionValue.trim();
    if (MONEY_FIELDS.has(correctionField)) {
      value = { amount: correctionValue.trim(), currency: "INR" };
    }
    correction.mutate(
      {
        extractionId: extraction.id,
        fieldName: correctionField,
        value,
        idempotencyKey: correctionKey.current,
      },
      {
        onSuccess: () => {
          setCorrectionValue("");
          correctionKey.current = crypto.randomUUID();
        },
        onError: (error) => {
          if (isApiError(error) && error.code === "STALE_EXTRACTION") {
            setCorrectionError(
              "This extraction is stale — the document changed. Reload the bundle before correcting.",
            );
          } else {
            setCorrectionError(errorMessage(error, "Correction failed."));
          }
        },
      },
    );
  };

  const submitDecision = (decision: "APPROVE" | "REJECT" | "RETURN") => {
    if (!extraction) return;
    setDecisionError(null);
    approval.mutate(
      {
        decision,
        comments: comments.trim() || undefined,
        expectedExtractionId: extraction.id,
        idempotencyKey: crypto.randomUUID(),
      },
      {
        onError: (error) => {
          if (isApiError(error) && error.status === 409) {
            setDecisionError(`${error.message} Reload the bundle to see the current version.`);
          } else {
            setDecisionError(errorMessage(error, "Decision failed."));
          }
        },
      },
    );
  };

  const submitExport = () => {
    setExportError(null);
    exportMutation.mutate(
      { format: exportFormat, idempotencyKey: exportKey.current },
      {
        onSuccess: () => {
          exportKey.current = crypto.randomUUID();
        },
        onError: (error) => setExportError(errorMessage(error, "Export failed.")),
      },
    );
  };

  const exported = exportMutation.data;

  return (
    <div className="space-y-6">
      <div>
        <Link
          href="/documents"
          className="text-sm text-emerald-300 hover:text-emerald-200 focus:outline-none focus:ring-2 focus:ring-emerald-300 rounded"
        >
          ← Document inbox
        </Link>
        <div className="mt-2 flex flex-wrap items-center gap-3">
          <h1 className="break-words text-2xl font-semibold tracking-tight text-white">
            {doc.original_filename}
          </h1>
          <StatusBadge status={doc.status} />
        </div>
        {doc.status === "VALIDATING" && bundle.validation?.result === "PASSED" ? (
          <p className="mt-1 text-sm text-emerald-300">
            Validation passed — awaiting human decision. Status VALIDATING means ready for review,
            not still processing.
          </p>
        ) : null}
        <p className="mt-1 text-sm text-slate-400">
          {bundle.client?.legal_name ?? "No client"}
          {bundle.period
            ? ` · Period ${bundle.period.period_start} → ${bundle.period.period_end}`
            : ""}
          {` · Received ${formatDateTime(doc.received_at)}`}
        </p>
      </div>

      <div className="grid items-start gap-6 lg:grid-cols-2">
        <div className="space-y-6 lg:sticky lg:top-6">
          <Section title="Document">
            <iframe
              title={`Document viewer for ${doc.original_filename}`}
              src={`${apiBaseUrl}/api/documents/${doc.id}/download?inline=true`}
              className="h-[60vh] w-full rounded-lg border border-slate-800 bg-white"
            />
            <p className="mt-3 text-xs text-slate-500">
              If the viewer does not render, use Download. Original file is preserved unchanged;
              corrections never modify it.
            </p>
            <a
              href={`${apiBaseUrl}/api/documents/${doc.id}/download`}
              className="mt-2 inline-flex text-sm text-emerald-300 hover:text-emerald-200 focus:outline-none focus:ring-2 focus:ring-emerald-300 rounded"
            >
              Download original
            </a>
          </Section>

          <Section title="Validation">
            {bundle.validation ? (
              <div className="space-y-3">
                <p className="text-sm text-slate-300">
                  <StatusBadge status={bundle.validation.result} />{" "}
                  <span className="text-slate-400">
                    ruleset {bundle.validation.rule_set_version} ·{" "}
                    {formatDateTime(bundle.validation.created_at)}
                  </span>
                </p>
                {issues.length === 0 ? (
                  <p className="text-sm text-slate-400">No validation issues.</p>
                ) : (
                  <ul className="space-y-2">
                    {issues.map((issue) => (
                      <li
                        key={`${String(issue.code)}|${String(issue.field ?? "")}|${String(issue.message)}`}
                        className="text-sm"
                      >
                        <span className="font-mono text-slate-100">{String(issue.code)}</span>{" "}
                        <span className="text-slate-400">{String(issue.message)}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            ) : (
              <p className="text-sm text-slate-400">No validation run yet.</p>
            )}
          </Section>

          <Section title="Exceptions">
            {bundle.exceptions.length === 0 ? (
              <p className="text-sm text-slate-400">No exceptions for this document.</p>
            ) : (
              <ul className="space-y-2">
                {bundle.exceptions.map((exception) => (
                  <li key={exception.id} className="flex flex-wrap items-center gap-2 text-sm">
                    <Link
                      href={`/exceptions/${exception.id}`}
                      className="font-mono text-emerald-300 hover:text-emerald-200 focus:outline-none focus:ring-2 focus:ring-emerald-300 rounded"
                    >
                      {exception.code}
                    </Link>
                    <SeverityBadge severity={exception.severity} />
                    <StatusBadge status={exception.status} />
                    <span className="text-slate-400">{exception.message}</span>
                  </li>
                ))}
              </ul>
            )}
          </Section>
        </div>

        <div className="space-y-6">
          <Section title="Extracted fields">
            {bundle.version ? (
              <p className="mb-3 text-xs text-slate-500">
                Document version v{bundle.version.version_number}
              </p>
            ) : null}
            {extraction ? (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead className="text-slate-400">
                    <tr>
                      <th scope="col" className="py-2 pr-3 font-medium">
                        Field
                      </th>
                      <th scope="col" className="py-2 pr-3 font-medium">
                        Value
                      </th>
                      <th scope="col" className="py-2 pr-3 font-medium">
                        Confidence
                      </th>
                      <th scope="col" className="py-2 font-medium">
                        Page
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800">
                    {FIELD_ORDER.filter(
                      (f) => f in evidenced || latestCorrectionByField.has(f),
                    ).map((field) => {
                      const ev = evidenced[field];
                      const correction = latestCorrectionByField.get(field);
                      const effective = correction ? correction.after_value : ev?.value;
                      return (
                        <tr key={field}>
                          <td className="py-2 pr-3 font-mono text-xs text-slate-300">{field}</td>
                          <td className="py-2 pr-3 text-slate-100">
                            {formatValue(effective)}
                            {correction ? (
                              <span className="ml-2 rounded-full border border-amber-500/40 bg-amber-950/60 px-2 py-0.5 text-[10px] font-medium text-amber-300">
                                Corrected
                              </span>
                            ) : null}
                            {correction && ev ? (
                              <span className="block text-xs text-slate-500 line-through">
                                extracted: {formatValue(ev.value)}
                              </span>
                            ) : null}
                          </td>
                          <td className="py-2 pr-3 text-slate-300">
                            {correction
                              ? "manual"
                              : ev?.confidence
                                ? `${ev.confidence} (extractor)`
                                : "—"}
                          </td>
                          <td className="py-2 text-slate-300">{ev?.page ?? "—"}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
                <p className="mt-2 text-xs text-slate-500">
                  Confidence is the extractor's self-report, not a correctness guarantee. Manual
                  corrections drop extractor confidence.
                </p>
              </div>
            ) : (
              <p className="text-sm text-slate-400">No extraction yet.</p>
            )}
          </Section>

          <Section title="Correct a field">
            {extraction ? (
              <div className="space-y-4">
                {correctionError ? <ErrorAlert message={correctionError} /> : null}
                <div className="grid gap-4 sm:grid-cols-2">
                  <div className="space-y-1.5">
                    <label
                      htmlFor="correction-field"
                      className="block text-sm font-medium text-slate-200"
                    >
                      Field
                    </label>
                    <select
                      id="correction-field"
                      value={correctionField}
                      onChange={(e) => setCorrectionField(e.target.value)}
                      className="w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40"
                    >
                      {CORRECTABLE_FIELDS.map((field) => (
                        <option key={field} value={field}>
                          {field}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="space-y-1.5">
                    <label
                      htmlFor="correction-value"
                      className="block text-sm font-medium text-slate-200"
                    >
                      Corrected value
                      {MONEY_FIELDS.has(correctionField)
                        ? " (amount, INR)"
                        : DATE_FIELDS.has(correctionField)
                          ? " (YYYY-MM-DD)"
                          : ""}
                    </label>
                    <input
                      id="correction-value"
                      value={correctionValue}
                      onChange={(e) => setCorrectionValue(e.target.value)}
                      className="w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-400 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40"
                      placeholder={
                        MONEY_FIELDS.has(correctionField) ? "118.00" : "Enter corrected value"
                      }
                    />
                  </div>
                </div>
                <PrimaryButton
                  disabled={busy || correctionValue.trim().length === 0}
                  onClick={submitCorrection}
                >
                  {correction.isPending ? "Saving…" : "Save correction"}
                </PrimaryButton>
                {bundle.corrections.length > 0 ? (
                  <div>
                    <h3 className="text-sm font-medium text-slate-300">Correction history</h3>
                    <ul className="mt-2 space-y-1.5 text-sm text-slate-400">
                      {bundle.corrections.map((c) => (
                        <li key={c.id}>
                          <span className="font-mono text-slate-200">{c.field_name}</span>:{" "}
                          {formatValue(c.before_value)} → {formatValue(c.after_value)}{" "}
                          <span className="text-slate-500">({formatDateTime(c.created_at)})</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}
              </div>
            ) : (
              <p className="text-sm text-slate-400">Corrections unlock after extraction.</p>
            )}
          </Section>

          <Section title="Human decision">
            {decisionError ? <ErrorAlert message={decisionError} /> : null}
            {doc.status === "APPROVED" || doc.status === "EXPORTED" ? (
              <p className="text-sm text-slate-300">
                Approved. Corrections applied now will return this document to review and supersede
                the approval.
              </p>
            ) : !canApprove ? (
              <p className="text-sm text-slate-400">
                Your role cannot approve documents. A senior accountant, operations manager, admin,
                or owner can.
              </p>
            ) : (
              <div className="space-y-4">
                <div className="space-y-1.5">
                  <label
                    htmlFor="decision-comments"
                    className="block text-sm font-medium text-slate-200"
                  >
                    Comments (required to reject or return)
                  </label>
                  <textarea
                    id="decision-comments"
                    rows={2}
                    value={comments}
                    onChange={(e) => setComments(e.target.value)}
                    className="w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-400 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40"
                    placeholder="Reason for the decision"
                  />
                </div>
                <div className="flex flex-wrap gap-3">
                  <PrimaryButton
                    disabled={busy || !extraction}
                    onClick={() => submitDecision("APPROVE")}
                  >
                    {approval.isPending ? "Saving…" : "Approve"}
                  </PrimaryButton>
                  <GhostButton
                    disabled={busy || !extraction || comments.trim().length === 0}
                    onClick={() => submitDecision("RETURN")}
                  >
                    Return for correction
                  </GhostButton>
                  <GhostButton
                    disabled={busy || !extraction || comments.trim().length === 0}
                    onClick={() => submitDecision("REJECT")}
                  >
                    Reject
                  </GhostButton>
                </div>
              </div>
            )}
          </Section>

          <Section title="Export">
            {exportError ? (
              <div className="mb-3">
                <ErrorAlert message={exportError} />
              </div>
            ) : null}
            {doc.status === "APPROVED" ? (
              canExport ? (
                <div className="flex flex-wrap items-end gap-3">
                  <div className="space-y-1.5">
                    <label
                      htmlFor="export-format"
                      className="block text-sm font-medium text-slate-200"
                    >
                      Format
                    </label>
                    <select
                      id="export-format"
                      value={exportFormat}
                      onChange={(e) => setExportFormat(e.target.value as "CSV" | "JSON")}
                      className="rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40"
                    >
                      <option value="CSV">CSV</option>
                      <option value="JSON">JSON</option>
                    </select>
                  </div>
                  <PrimaryButton disabled={busy} onClick={submitExport}>
                    {exportMutation.isPending ? "Exporting…" : `Export ${exportFormat}`}
                  </PrimaryButton>
                </div>
              ) : (
                <p className="text-sm text-slate-400">
                  Your role cannot export approved documents.
                </p>
              )
            ) : doc.status === "EXPORTED" ? (
              canExport ? (
                <div className="space-y-3">
                  <p className="text-sm text-slate-300">
                    Exported. Export again only if a new export job is required.
                  </p>
                  <div className="flex flex-wrap items-end gap-3">
                    <div className="space-y-1.5">
                      <label
                        htmlFor="export-format"
                        className="block text-sm font-medium text-slate-200"
                      >
                        Format
                      </label>
                      <select
                        id="export-format"
                        value={exportFormat}
                        onChange={(e) => setExportFormat(e.target.value as "CSV" | "JSON")}
                        className="rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40"
                      >
                        <option value="CSV">CSV</option>
                        <option value="JSON">JSON</option>
                      </select>
                    </div>
                    <PrimaryButton disabled={busy} onClick={submitExport}>
                      {exportMutation.isPending ? "Exporting…" : `Export ${exportFormat}`}
                    </PrimaryButton>
                  </div>
                </div>
              ) : (
                <p className="text-sm text-slate-300">Exported.</p>
              )
            ) : (
              <p className="text-sm text-slate-400">Export unlocks after approval.</p>
            )}
            {exported ? (
              <div className="mt-3 space-y-1 text-sm">
                <p className="text-xs font-medium text-slate-400">Latest export artifact:</p>
                <a
                  href={`${apiBaseUrl}/api/exports/${exported.id}/download`}
                  className="font-medium text-emerald-300 hover:text-emerald-200 focus:outline-none focus:ring-2 focus:ring-emerald-300 rounded"
                >
                  Download {exported.export_format} export
                </a>
                <p className="font-mono text-xs text-slate-500">sha256 {exported.content_hash}</p>
              </div>
            ) : null}
          </Section>

          <Section title="Audit trail">
            {bundle.audit_trail.length === 0 ? (
              <p className="text-sm text-slate-400">No audit events yet.</p>
            ) : (
              <ol className="space-y-2">
                {bundle.audit_trail.map((entry) => (
                  <li
                    key={`${entry.created_at}|${entry.action}|${JSON.stringify(entry.after_data)}`}
                    className="text-sm"
                  >
                    <span className="font-medium text-slate-100">{entry.action}</span>{" "}
                    <span className="text-slate-400">
                      · {entry.actor_type} · {formatDateTime(entry.created_at)}
                    </span>
                  </li>
                ))}
              </ol>
            )}
          </Section>
        </div>
      </div>
    </div>
  );
}
