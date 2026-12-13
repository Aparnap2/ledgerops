"use client";

import type { DocumentOut } from "@/lib/api/hooks";

const selectClass =
  "w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40 disabled:opacity-60";

/**
 * Document select for evidence / closing pickers. Labels are plain text (no
 * required-marker suffix) so E2E label locators stay stable; callers pass a
 * distinct label per picker.
 */
export default function DocumentPicker({
  id,
  label,
  documents,
  value,
  onChange,
  disabled,
  emptyOptionLabel = "Select a document",
}: {
  id: string;
  label: string;
  documents: DocumentOut[];
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  emptyOptionLabel?: string;
}) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block text-sm font-medium text-slate-200">
        {label}
      </label>
      <select
        id={id}
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
        className={selectClass}
      >
        <option value="">{emptyOptionLabel}</option>
        {documents.map((document) => (
          <option key={document.id} value={document.id}>
            {document.original_filename}
            {document.document_type ? ` (${document.document_type})` : ""}
          </option>
        ))}
      </select>
    </div>
  );
}
