"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { useSession } from "@/components/AuthGate";
import {
  EmptyState,
  ErrorAlert,
  PrimaryButton,
  TextField,
  ValidationSummary,
} from "@/components/ui";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCreateClient } from "@/lib/api/hooks";
import {
  type ClientFormValues,
  clientFormSchema,
  clientPayload,
  fieldErrors,
} from "@/lib/validation";

const EMPTY: ClientFormValues = { legal_name: "", display_name: "", gstin: "", email: "" };

export default function NewClientPage() {
  const session = useSession();
  const router = useRouter();
  const createClient = useCreateClient();
  const [values, setValues] = useState<ClientFormValues>(EMPTY);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [serverError, setServerError] = useState<string | null>(null);
  const [requestId, setRequestId] = useState<string | null>(null);
  const [attempts, setAttempts] = useState(0);
  // One idempotency key per form session: a retried submit replays safely,
  // and the created client cannot be duplicated by a double click.
  const [idempotencyKey, setIdempotencyKey] = useState(() => crypto.randomUUID());

  if (!session.tenant.permissions.includes("manage_clients")) {
    return (
      <EmptyState
        headingLevel={1}
        title="You cannot create clients"
        description="Your role does not include client management. Ask a firm owner or admin if you need access."
      >
        <Link
          href="/clients"
          className="inline-flex rounded-lg border border-slate-700 px-4 py-2 text-sm text-slate-200 hover:border-slate-500 hover:text-white focus:outline-none focus:ring-2 focus:ring-emerald-300"
        >
          Back to clients
        </Link>
      </EmptyState>
    );
  }

  const set = (field: keyof ClientFormValues) => (event: React.ChangeEvent<HTMLInputElement>) => {
    setValues((v) => ({ ...v, [field]: event.target.value }));
    setErrors((e) => Object.fromEntries(Object.entries(e).filter(([k]) => k !== field)));
  };

  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    setServerError(null);
    setRequestId(null);
    const parsed = clientFormSchema.safeParse(values);
    if (!parsed.success) {
      setErrors(fieldErrors(parsed.error));
      setAttempts((a) => a + 1);
      return;
    }
    setErrors({});
    createClient.mutate(
      { payload: clientPayload(parsed.data), key: idempotencyKey },
      {
        onSuccess: (created) => router.push(`/clients/${created.id}`),
        onError: (error) => {
          setServerError(errorMessage(error, "Could not create the client."));
          setRequestId(isApiError(error) ? error.requestId : null);
          if (isApiError(error) && error.code === "IDEMPOTENCY_KEY_REUSED") {
            setIdempotencyKey(crypto.randomUUID());
          }
        },
      },
    );
  };

  return (
    <div className="max-w-xl space-y-6">
      <div>
        <Link
          href="/clients"
          className="text-sm text-emerald-300 hover:text-emerald-200 focus:outline-none focus:ring-2 focus:ring-emerald-300 rounded"
        >
          ← All clients
        </Link>
        <h1 className="mt-2 text-2xl font-semibold tracking-tight text-white">New client</h1>
        <p className="mt-1 text-sm text-slate-400">
          Add an organisation your firm keeps books for.
        </p>
      </div>

      {serverError ? <ErrorAlert message={serverError} requestId={requestId} /> : null}
      {attempts > 0 ? (
        <ValidationSummary
          key={attempts}
          items={[
            ...(errors.legal_name
              ? [{ href: "#legal-name", label: "Legal name", message: errors.legal_name }]
              : []),
            ...(errors.display_name
              ? [
                  {
                    href: "#display-name",
                    label: "Display name",
                    message: errors.display_name,
                  },
                ]
              : []),
            ...(errors.gstin ? [{ href: "#gstin", label: "GSTIN", message: errors.gstin }] : []),
            ...(errors.email ? [{ href: "#email", label: "Email", message: errors.email }] : []),
          ]}
        />
      ) : null}

      <form onSubmit={handleSubmit} noValidate className="space-y-5">
        <TextField
          id="legal-name"
          label="Legal name"
          autoComplete="organization"
          placeholder="Acme Pvt Ltd"
          value={values.legal_name}
          error={errors.legal_name}
          onChange={set("legal_name")}
          required
        />
        <TextField
          id="display-name"
          label="Display name (optional)"
          placeholder="Acme"
          value={values.display_name}
          error={errors.display_name}
          onChange={set("display_name")}
        />
        <TextField
          id="gstin"
          label="GSTIN (optional)"
          placeholder="27ABCDE1234F1Z5"
          hint="15 letters or digits, stored upper-case."
          value={values.gstin}
          error={errors.gstin}
          onChange={set("gstin")}
        />
        <TextField
          id="email"
          label="Email (optional)"
          type="email"
          autoComplete="email"
          placeholder="accounts@acme.example"
          value={values.email}
          error={errors.email}
          onChange={set("email")}
        />
        <div className="flex gap-3">
          <PrimaryButton type="submit" disabled={createClient.isPending}>
            {createClient.isPending ? "Creating…" : "Create client"}
          </PrimaryButton>
          <Link
            href="/clients"
            className="inline-flex items-center rounded-lg border border-slate-700 px-4 py-2 text-sm text-slate-200 transition hover:border-slate-500 hover:text-white focus:outline-none focus:ring-2 focus:ring-emerald-300"
          >
            Cancel
          </Link>
        </div>
      </form>
    </div>
  );
}
