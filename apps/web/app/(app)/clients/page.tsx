"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { useSession } from "@/components/AuthGate";
import {
  EmptyState,
  ErrorAlert,
  formatDateTime,
  GhostButton,
  LoadingState,
  StatusBadge,
} from "@/components/ui";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useClients } from "@/lib/api/hooks";

const PRIMARY_LINK =
  "inline-flex rounded-lg bg-emerald-400 px-4 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-emerald-300 focus:outline-none focus:ring-2 focus:ring-emerald-200";

export default function ClientsPage() {
  const session = useSession();
  const canManage = session.tenant.permissions.includes("manage_clients");
  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const query = useClients(search);

  // Initialise from ?q= and keep the URL in sync (debounced), so the filter
  // survives navigation and browser back/forward.
  useEffect(() => {
    const initial = new URLSearchParams(window.location.search).get("q") ?? "";
    setSearchInput(initial);
    setSearch(initial.trim());
    // Mount-only initialisation from the URL.
  }, []);

  useEffect(() => {
    const timer = setTimeout(() => {
      const trimmed = searchInput.trim();
      setSearch(trimmed);
      const url = new URL(window.location.href);
      if (trimmed) url.searchParams.set("q", trimmed);
      else url.searchParams.delete("q");
      window.history.replaceState(null, "", url);
    }, 300);
    return () => clearTimeout(timer);
  }, [searchInput]);

  const clients = query.data?.pages.flatMap((page) => page.items) ?? [];
  const searching = search.length > 0;
  const nextPageFailed = query.isError && query.data !== undefined;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-white">Clients</h1>
          <p className="mt-1 text-sm text-slate-400">Organisations your firm keeps books for.</p>
        </div>
        {canManage ? (
          <Link href="/clients/new" className={PRIMARY_LINK}>
            New client
          </Link>
        ) : null}
      </div>

      <div className="max-w-md">
        <label htmlFor="client-filter" className="block text-sm font-medium text-slate-200">
          Search clients
        </label>
        <input
          id="client-filter"
          type="search"
          value={searchInput}
          onChange={(event) => setSearchInput(event.target.value)}
          placeholder="Name, GSTIN or email"
          className="mt-1.5 w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-400 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40"
        />
      </div>

      {query.isPending ? (
        <LoadingState label="Loading clients…" />
      ) : query.isError && !query.data ? (
        <div className="space-y-4">
          <ErrorAlert
            message={errorMessage(query.error, "Could not load clients.")}
            requestId={isApiError(query.error) ? query.error.requestId : null}
          />
          <GhostButton onClick={() => query.refetch()}>Try again</GhostButton>
        </div>
      ) : clients.length === 0 ? (
        searching ? (
          <EmptyState
            title="No clients match your search"
            description="Try a different name, GSTIN or email."
          >
            <GhostButton
              onClick={() => {
                setSearchInput("");
              }}
            >
              Clear search
            </GhostButton>
          </EmptyState>
        ) : (
          <EmptyState
            title="No clients yet"
            description="Create your first client to start organising accounting periods."
          >
            {canManage ? (
              <Link href="/clients/new" className={PRIMARY_LINK}>
                Create client
              </Link>
            ) : null}
          </EmptyState>
        )
      ) : (
        <>
          <p aria-live="polite" className="text-sm text-slate-400">
            Showing {clients.length} client{clients.length === 1 ? "" : "s"}
            {searching ? ` matching “${search}”` : ""}
          </p>
          <ul className="divide-y divide-slate-800 rounded-xl border border-slate-800 bg-slate-900/60">
            {clients.map((client) => (
              <li key={client.id}>
                <Link
                  href={`/clients/${client.id}`}
                  aria-label={`${client.display_name ?? client.legal_name} (${client.status})`}
                  className="block px-5 py-4 transition hover:bg-slate-800/60 focus:outline-none focus:ring-2 focus:ring-inset focus:ring-emerald-300"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="font-medium text-slate-100">
                      {client.display_name ?? client.legal_name}
                    </p>
                    <StatusBadge status={client.status} />
                  </div>
                  <p className="mt-1 text-sm text-slate-400">
                    {client.display_name ? `${client.legal_name} · ` : ""}
                    {client.gstin ? `GSTIN ${client.gstin} · ` : ""}
                    {client.email ?? ""}
                  </p>
                  <p className="mt-1 text-xs text-slate-400">
                    Created {formatDateTime(client.created_at)}
                  </p>
                </Link>
              </li>
            ))}
          </ul>
          {nextPageFailed ? (
            <div className="space-y-3">
              <ErrorAlert
                message={errorMessage(query.error, "Could not load more clients.")}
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
              {query.isFetchingNextPage ? "Loading…" : "Load more clients"}
            </GhostButton>
          ) : null}
        </>
      )}
    </div>
  );
}
