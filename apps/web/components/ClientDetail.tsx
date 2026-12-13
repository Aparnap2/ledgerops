"use client";

import Link from "next/link";
import { useState } from "react";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useClient, useCreatePeriod, usePeriods } from "@/lib/api/hooks";
import { fieldErrors, type PeriodFormValues, periodFormSchema } from "@/lib/validation";
import { useSession } from "./AuthGate";
import {
  EmptyState,
  ErrorAlert,
  formatDateTime,
  GhostButton,
  LoadingState,
  PrimaryButton,
  StatusBadge,
  TextField,
  ValidationSummary,
} from "./ui";

function DetailRow({ term, children }: { term: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-3 gap-4 py-3 sm:grid-cols-4">
      <dt className="text-sm font-medium text-slate-400">{term}</dt>
      <dd className="col-span-2 text-sm text-slate-100 sm:col-span-3">{children}</dd>
    </div>
  );
}

export default function ClientDetail({ clientId }: { clientId: string }) {
  const session = useSession();
  const canManage = session.tenant.permissions.includes("manage_clients");
  const client = useClient(clientId);
  const periods = usePeriods(clientId);
  const createPeriod = useCreatePeriod(clientId);

  const [periodValues, setPeriodValues] = useState<PeriodFormValues>({
    period_start: "",
    period_end: "",
  });
  const [periodErrors, setPeriodErrors] = useState<Record<string, string>>({});
  const [periodServerError, setPeriodServerError] = useState<string | null>(null);
  const [periodKey, setPeriodKey] = useState(() => crypto.randomUUID());
  const [periodAttempts, setPeriodAttempts] = useState(0);
  const [periodSuccess, setPeriodSuccess] = useState<string | null>(null);
  const [periodRequestId, setPeriodRequestId] = useState<string | null>(null);

  if (client.isPending) return <LoadingState label="Loading client…" />;
  if (client.isError) {
    const notFound = isApiError(client.error) && client.error.status === 404;
    return (
      <div className="space-y-4">
        <ErrorAlert
          message={
            notFound
              ? "This client does not exist in your firm."
              : errorMessage(client.error, "Could not load this client.")
          }
          requestId={isApiError(client.error) ? client.error.requestId : null}
        />
        <div className="flex gap-3">
          <GhostButton onClick={() => client.refetch()}>Try again</GhostButton>
          <Link
            href="/clients"
            className="inline-flex items-center rounded-lg border border-slate-700 px-4 py-2.5 text-sm text-slate-200 hover:border-slate-500 hover:text-white focus:outline-none focus:ring-2 focus:ring-emerald-300"
          >
            Back to clients
          </Link>
        </div>
      </div>
    );
  }

  const record = client.data;
  const periodItems = periods.data?.pages.flatMap((page) => page.items) ?? [];

  const handlePeriodSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    setPeriodServerError(null);
    setPeriodSuccess(null);
    setPeriodRequestId(null);
    const parsed = periodFormSchema.safeParse(periodValues);
    if (!parsed.success) {
      setPeriodErrors(fieldErrors(parsed.error));
      setPeriodAttempts((a) => a + 1);
      return;
    }
    setPeriodErrors({});
    createPeriod.mutate(
      { payload: parsed.data, key: periodKey },
      {
        onSuccess: () => {
          setPeriodValues({ period_start: "", period_end: "" });
          setPeriodKey(crypto.randomUUID());
          setPeriodSuccess("Accounting period created.");
        },
        onError: (error) => {
          setPeriodServerError(errorMessage(error, "Could not create the accounting period."));
          setPeriodRequestId(isApiError(error) ? error.requestId : null);
          if (isApiError(error) && error.code === "IDEMPOTENCY_KEY_REUSED") {
            setPeriodKey(crypto.randomUUID());
          }
        },
      },
    );
  };

  return (
    <div className="space-y-8">
      <div>
        <Link
          href="/clients"
          className="text-sm text-emerald-300 hover:text-emerald-200 focus:outline-none focus:ring-2 focus:ring-emerald-300 rounded"
        >
          ← All clients
        </Link>
        <h1 className="mt-2 text-2xl font-semibold tracking-tight text-white">
          {record.display_name ?? record.legal_name}
        </h1>
        {record.display_name ? (
          <p className="mt-1 text-sm text-slate-400">{record.legal_name}</p>
        ) : null}
      </div>

      <section
        aria-labelledby="client-details-heading"
        className="rounded-xl border border-slate-800 bg-slate-900/60 px-5"
      >
        <h2 id="client-details-heading" className="pt-4 text-base font-semibold text-slate-100">
          Client information
        </h2>
        <dl className="divide-y divide-slate-800 pb-2">
          <DetailRow term="Status">
            <StatusBadge status={record.status} />
          </DetailRow>
          <DetailRow term="Legal name">{record.legal_name}</DetailRow>
          <DetailRow term="Display name">{record.display_name ?? "—"}</DetailRow>
          <DetailRow term="GSTIN">{record.gstin ?? "—"}</DetailRow>
          <DetailRow term="Email">{record.email ?? "—"}</DetailRow>
          <DetailRow term="Created">{formatDateTime(record.created_at)}</DetailRow>
          <DetailRow term="Updated">{formatDateTime(record.updated_at)}</DetailRow>
        </dl>
      </section>

      <section aria-labelledby="periods-heading">
        <h2 id="periods-heading" className="text-lg font-semibold text-slate-100">
          Accounting periods
        </h2>
        <div className="mt-4 space-y-4">
          {periods.isPending ? (
            <LoadingState label="Loading accounting periods…" />
          ) : periods.isError ? (
            <div className="space-y-3">
              <ErrorAlert
                message={errorMessage(periods.error, "Could not load accounting periods.")}
                requestId={isApiError(periods.error) ? periods.error.requestId : null}
              />
              <GhostButton onClick={() => periods.refetch()}>Try again</GhostButton>
            </div>
          ) : periodItems.length === 0 ? (
            <EmptyState
              title="No accounting periods yet"
              description="Periods define the months your firm can book for this client."
            />
          ) : (
            <>
              <div className="overflow-x-auto rounded-xl border border-slate-800">
                <table className="w-full text-left text-sm">
                  <caption className="sr-only">Accounting periods for {record.legal_name}</caption>
                  <thead className="bg-slate-900 text-slate-400">
                    <tr>
                      <th scope="col" className="px-4 py-3 font-medium">
                        Period
                      </th>
                      <th scope="col" className="px-4 py-3 font-medium">
                        Status
                      </th>
                      <th scope="col" className="px-4 py-3 font-medium">
                        Created
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800 bg-slate-900/40">
                    {periodItems.map((period) => (
                      <tr key={period.id}>
                        <td className="px-4 py-3 text-slate-100">
                          {period.period_start} → {period.period_end}
                        </td>
                        <td className="px-4 py-3">
                          <StatusBadge status={period.status} />
                        </td>
                        <td className="px-4 py-3 text-slate-400">
                          {formatDateTime(period.created_at)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {periods.hasNextPage ? (
                <GhostButton
                  onClick={() => periods.fetchNextPage()}
                  disabled={periods.isFetchingNextPage}
                  aria-busy={periods.isFetchingNextPage || undefined}
                >
                  {periods.isFetchingNextPage ? "Loading…" : "Load more periods"}
                </GhostButton>
              ) : null}
            </>
          )}

          {canManage && periods.isSuccess ? (
            <form
              onSubmit={handlePeriodSubmit}
              noValidate
              className="rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-4"
            >
              <h3 className="text-sm font-semibold text-slate-100">Create accounting period</h3>
              {periodServerError ? (
                <div className="mt-3">
                  <ErrorAlert message={periodServerError} requestId={periodRequestId} />
                </div>
              ) : null}
              {periodSuccess ? (
                <p role="status" className="mt-3 text-sm text-emerald-300">
                  {periodSuccess}
                </p>
              ) : null}
              {periodAttempts > 0 ? (
                <div className="mt-3">
                  <ValidationSummary
                    key={periodAttempts}
                    items={[
                      ...(periodErrors.period_start
                        ? [
                            {
                              href: "#period-start",
                              label: "Period start",
                              message: periodErrors.period_start,
                            },
                          ]
                        : []),
                      ...(periodErrors.period_end
                        ? [
                            {
                              href: "#period-end",
                              label: "Period end",
                              message: periodErrors.period_end,
                            },
                          ]
                        : []),
                    ]}
                  />
                </div>
              ) : null}
              <div className="mt-4 grid gap-4 sm:grid-cols-2">
                <TextField
                  id="period-start"
                  label="Period start"
                  type="date"
                  value={periodValues.period_start}
                  error={periodErrors.period_start}
                  onChange={(e) => {
                    setPeriodValues((v) => ({ ...v, period_start: e.target.value }));
                    setPeriodErrors((errs) =>
                      Object.fromEntries(
                        Object.entries(errs).filter(([k]) => k !== "period_start"),
                      ),
                    );
                  }}
                  required
                />
                <TextField
                  id="period-end"
                  label="Period end"
                  type="date"
                  value={periodValues.period_end}
                  error={periodErrors.period_end}
                  onChange={(e) => {
                    setPeriodValues((v) => ({ ...v, period_end: e.target.value }));
                    setPeriodErrors((errs) =>
                      Object.fromEntries(Object.entries(errs).filter(([k]) => k !== "period_end")),
                    );
                  }}
                  required
                />
              </div>
              <div className="mt-4">
                <PrimaryButton type="submit" disabled={createPeriod.isPending}>
                  {createPeriod.isPending ? "Creating…" : "Create period"}
                </PrimaryButton>
              </div>
            </form>
          ) : null}
        </div>
      </section>
    </div>
  );
}
