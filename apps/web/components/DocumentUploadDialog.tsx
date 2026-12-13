"use client";

import { useEffect, useRef, useState } from "react";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useClientOptions, usePeriods, useUploadDocument } from "@/lib/api/hooks";
import {
  ACCEPTED_EXTENSIONS,
  documentUploadSchema,
  fieldErrors,
  validateUploadFile,
} from "@/lib/validation";
import { ErrorAlert, PrimaryButton, ValidationSummary } from "./ui";

const MAX_BYTES = 25 * 1024 * 1024;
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
];

const selectClass =
  "w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40 disabled:opacity-60";

export default function DocumentUploadDialog({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const clientsQuery = useClientOptions();
  const upload = useUploadDocument();

  const [clientId, setClientId] = useState("");
  const [periodId, setPeriodId] = useState("");
  const [documentType, setDocumentType] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [serverError, setServerError] = useState<string | null>(null);
  const [requestId, setRequestId] = useState<string | null>(null);
  const [attempts, setAttempts] = useState(0);

  const periodsQuery = usePeriods(clientId || "none");
  const periods = periodsQuery.data?.pages.flatMap((page) => page.items) ?? [];
  const clients = clientsQuery.data?.items ?? [];

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);

  const reset = () => {
    setClientId("");
    setPeriodId("");
    setDocumentType("");
    setFile(null);
    setErrors({});
    setServerError(null);
    setRequestId(null);
  };

  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    setServerError(null);
    setRequestId(null);

    const parsed = documentUploadSchema.safeParse({
      client_id: clientId,
      period_id: periodId || undefined,
      document_type: documentType || undefined,
    });
    const nextErrors: Record<string, string> = parsed.success ? {} : fieldErrors(parsed.error);
    if (!file) {
      nextErrors.file = "Choose a file to upload";
    } else {
      const fileProblem = validateUploadFile(file.name, file.size, MAX_BYTES);
      if (fileProblem) nextErrors.file = fileProblem;
    }
    if (Object.keys(nextErrors).length > 0 || !parsed.success) {
      setErrors(nextErrors);
      setAttempts((a) => a + 1);
      return;
    }
    setErrors({});
    if (!file) return; // unreachable: validated above

    const formData = new FormData();
    formData.append("file", file);
    formData.append("client_id", parsed.data.client_id);
    if (parsed.data.period_id) formData.append("period_id", parsed.data.period_id);
    if (parsed.data.document_type) formData.append("document_type", parsed.data.document_type);

    upload.mutate(formData, {
      onSuccess: () => {
        reset();
        onClose();
      },
      onError: (error) => {
        setServerError(errorMessage(error, "Upload failed. Please try again."));
        setRequestId(isApiError(error) ? error.requestId : null);
      },
    });
  };

  const clearField = (field: string) =>
    setErrors((e) => Object.fromEntries(Object.entries(e).filter(([k]) => k !== field)));

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby="upload-dialog-title"
      onCancel={onClose}
      className="w-full max-w-lg rounded-xl border border-slate-700 bg-slate-900 p-6 text-slate-100 backdrop:bg-slate-950/70"
    >
      <form onSubmit={handleSubmit} noValidate className="space-y-5">
        <div>
          <h2 id="upload-dialog-title" className="text-lg font-semibold text-white">
            Upload document
          </h2>
          <p className="mt-1 text-sm text-slate-400">
            Files are stored privately, hashed, and queued for processing.
          </p>
        </div>

        {serverError ? <ErrorAlert message={serverError} requestId={requestId} /> : null}
        {attempts > 0 ? (
          <ValidationSummary
            key={attempts}
            items={[
              ...(errors.client_id
                ? [{ href: "#upload-client", label: "Client", message: errors.client_id }]
                : []),
              ...(errors.file
                ? [{ href: "#upload-file", label: "File", message: errors.file }]
                : []),
            ]}
          />
        ) : null}

        <div className="space-y-1.5">
          <label htmlFor="upload-client" className="block text-sm font-medium text-slate-200">
            Client{" "}
            <span aria-hidden="true" className="text-emerald-300">
              *
            </span>
            <span className="sr-only">(required)</span>
          </label>
          <select
            id="upload-client"
            required
            value={clientId}
            disabled={clientsQuery.isPending}
            onChange={(event) => {
              setClientId(event.target.value);
              setPeriodId("");
              clearField("client_id");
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
          {errors.client_id ? <p className="text-sm text-red-300">{errors.client_id}</p> : null}
        </div>

        <div className="space-y-1.5">
          <label htmlFor="upload-period" className="block text-sm font-medium text-slate-200">
            Accounting period (optional)
          </label>
          <select
            id="upload-period"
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
          <label htmlFor="upload-type" className="block text-sm font-medium text-slate-200">
            Document type (optional)
          </label>
          <select
            id="upload-type"
            value={documentType}
            onChange={(event) => setDocumentType(event.target.value)}
            className={selectClass}
          >
            <option value="">Auto-detect later</option>
            {DOCUMENT_TYPES.map((type) => (
              <option key={type} value={type}>
                {type}
              </option>
            ))}
          </select>
        </div>

        <div className="space-y-1.5">
          <label htmlFor="upload-file" className="block text-sm font-medium text-slate-200">
            Document file{" "}
            <span aria-hidden="true" className="text-emerald-300">
              *
            </span>
            <span className="sr-only">(required)</span>
          </label>
          <input
            id="upload-file"
            type="file"
            required
            accept={ACCEPTED_EXTENSIONS.map((ext) => `.${ext}`).join(",")}
            onChange={(event) => {
              setFile(event.target.files?.[0] ?? null);
              clearField("file");
            }}
            className="w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 file:mr-3 file:rounded-md file:border-0 file:bg-slate-800 file:px-3 file:py-1.5 file:text-sm file:text-slate-100 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40"
          />
          <p className="text-xs text-slate-400">
            Accepted: {ACCEPTED_EXTENSIONS.join(", ")} · up to 25 MB. The real content type is
            verified server-side.
          </p>
          {errors.file ? <p className="text-sm text-red-300">{errors.file}</p> : null}
        </div>

        <div className="flex flex-wrap gap-3">
          <PrimaryButton type="submit" disabled={upload.isPending}>
            {upload.isPending ? "Uploading…" : "Upload"}
          </PrimaryButton>
          <button
            type="button"
            onClick={onClose}
            className="inline-flex items-center justify-center rounded-lg border border-slate-700 px-4 py-2.5 text-sm font-medium text-slate-200 transition hover:border-slate-500 hover:text-white focus:outline-none focus:ring-2 focus:ring-emerald-300"
          >
            Cancel
          </button>
        </div>
      </form>
    </dialog>
  );
}
