import { type InputHTMLAttributes, type ReactNode, useEffect, useRef } from "react";

const inputClass =
  "w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-400 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40 disabled:opacity-60";

export function TextField({
  id,
  label,
  error,
  hint,
  required,
  ...props
}: {
  label: string;
  error?: string;
  hint?: string;
} & InputHTMLAttributes<HTMLInputElement>) {
  const hintId = hint ? `${id}-hint` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy = [hintId, errorId].filter(Boolean).join(" ") || undefined;
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block text-sm font-medium text-slate-200">
        {label}
        {required ? (
          <>
            <span aria-hidden="true" className="text-emerald-300">
              {" "}
              *
            </span>
            <span className="sr-only">(required)</span>
          </>
        ) : null}
      </label>
      <input
        id={id}
        required={required}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy}
        className={inputClass}
        {...props}
      />
      {hint ? (
        <p id={hintId} className="text-xs text-slate-400">
          {hint}
        </p>
      ) : null}
      {error ? (
        <p id={errorId} className="text-sm text-red-300">
          {error}
        </p>
      ) : null}
    </div>
  );
}

export interface ValidationSummaryItem {
  href: string;
  label: string;
  message: string;
}

/**
 * Focused error summary rendered after a failed submit. Mounting it moves
 * focus to the summary (parents should key it by submit attempt so repeat
 * failures re-focus). Field errors stay plain text wired via aria-describedby.
 */
export function ValidationSummary({ items }: { items: ValidationSummaryItem[] }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    ref.current?.focus();
  }, []);
  if (items.length === 0) return null;
  return (
    <div
      ref={ref}
      tabIndex={-1}
      role="alert"
      className="rounded-lg border border-red-500/40 bg-red-950/60 px-4 py-3 text-sm text-red-200 focus:outline-none focus:ring-2 focus:ring-red-300"
    >
      <p className="font-medium">Please fix the following:</p>
      <ul className="mt-1.5 list-disc space-y-0.5 pl-5">
        {items.map((item) => (
          <li key={item.href}>
            <a href={item.href} className="underline decoration-red-300/60 hover:text-white">
              {item.label}: {item.message}
            </a>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function PrimaryButton({
  children,
  className = "",
  type,
  ...props
}: { children: ReactNode } & React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      type={type ?? "button"}
      {...props}
      className={`inline-flex items-center justify-center rounded-lg bg-emerald-400 px-4 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-emerald-300 focus:outline-none focus:ring-2 focus:ring-emerald-200 disabled:cursor-not-allowed disabled:opacity-60 ${className}`}
    >
      {children}
    </button>
  );
}

export function GhostButton({
  children,
  className = "",
  type,
  ...props
}: { children: ReactNode } & React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      type={type ?? "button"}
      {...props}
      className={`inline-flex items-center justify-center rounded-lg border border-slate-700 bg-slate-900 px-4 py-2.5 text-sm font-medium text-slate-200 transition hover:border-slate-500 hover:text-white focus:outline-none focus:ring-2 focus:ring-emerald-300 disabled:cursor-not-allowed disabled:opacity-60 ${className}`}
    >
      {children}
    </button>
  );
}

export function ErrorAlert({ message, requestId }: { message: string; requestId?: string | null }) {
  return (
    <div
      role="alert"
      className="rounded-lg border border-red-500/40 bg-red-950/60 px-4 py-3 text-sm text-red-200"
    >
      <p>{message}</p>
      {requestId ? <p className="mt-1 text-xs text-red-300/80">Reference: {requestId}</p> : null}
    </div>
  );
}

export function LoadingState({ label = "Loading…" }: { label?: string }) {
  return (
    <p role="status" className="py-10 text-center text-sm text-slate-400">
      {label}
    </p>
  );
}

export function EmptyState({
  title,
  description,
  headingLevel = 2,
  children,
}: {
  title: string;
  description: string;
  headingLevel?: 1 | 2 | 3;
  children?: ReactNode;
}) {
  const headingClass = "font-semibold text-slate-100";
  return (
    <div className="rounded-xl border border-dashed border-slate-700 bg-slate-900/60 px-6 py-12 text-center">
      {headingLevel === 1 ? (
        <h1 className={`${headingClass} text-base`}>{title}</h1>
      ) : headingLevel === 3 ? (
        <h3 className={`${headingClass} text-base`}>{title}</h3>
      ) : (
        <h2 className={`${headingClass} text-base`}>{title}</h2>
      )}
      <p className="mx-auto mt-2 max-w-md text-sm text-slate-400">{description}</p>
      {children ? <div className="mt-5">{children}</div> : null}
    </div>
  );
}

const STATUS_STYLES: Record<string, string> = {
  ACTIVE: "border-emerald-500/40 bg-emerald-950/60 text-emerald-300",
  OPEN: "border-emerald-500/40 bg-emerald-950/60 text-emerald-300",
  INACTIVE: "border-slate-600 bg-slate-800/80 text-slate-300",
  ARCHIVED: "border-amber-500/40 bg-amber-950/60 text-amber-300",
};

export function StatusBadge({ status }: { status: string }) {
  const style = STATUS_STYLES[status] ?? "border-slate-600 bg-slate-800/80 text-slate-300";
  const label = status
    .replaceAll("_", " ")
    .toLowerCase()
    .replace(/(^\w|\s\w)/g, (ch) => ch.toUpperCase());
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-medium ${style}`}
    >
      {label}
    </span>
  );
}

export function formatDateTime(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? value
    : new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date);
}
