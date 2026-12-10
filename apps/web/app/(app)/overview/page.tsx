"use client";

import Link from "next/link";

import { useSession } from "@/components/AuthGate";

function permissionLabel(permission: string): string {
  const words = permission.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export default function OverviewPage() {
  const session = useSession();
  const canManageClients = session.tenant.permissions.includes("manage_clients");

  return (
    <div className="space-y-8">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-white">Overview</h1>
        <p className="mt-2 text-sm text-slate-400">
          Signed in as {session.user.full_name} ({session.user.email}) with the{" "}
          {session.tenant.role} role.
        </p>
      </div>

      <section
        aria-labelledby="firm-heading"
        className="rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-4"
      >
        <h2 id="firm-heading" className="text-base font-semibold text-slate-100">
          {session.tenant.tenant.name}
        </h2>
        <p className="mt-1 text-sm text-slate-400">
          Firm slug: {session.tenant.tenant.slug} · Role: {session.tenant.role}
        </p>
        <div className="mt-4 flex flex-wrap gap-2">
          <Link
            href="/clients"
            className="inline-flex rounded-lg bg-emerald-400 px-4 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-emerald-300 focus:outline-none focus:ring-2 focus:ring-emerald-200"
          >
            View clients
          </Link>
          {canManageClients ? (
            <Link
              href="/clients/new"
              className="inline-flex rounded-lg border border-slate-700 px-4 py-2 text-sm text-slate-200 transition hover:border-slate-500 hover:text-white focus:outline-none focus:ring-2 focus:ring-emerald-300"
            >
              New client
            </Link>
          ) : null}
        </div>
      </section>

      <section aria-labelledby="access-heading">
        <h2 id="access-heading" className="text-lg font-semibold text-slate-100">
          Your access
        </h2>
        {session.tenant.permissions.length === 0 ? (
          <p className="mt-2 text-sm text-slate-400">No permissions are granted to this role.</p>
        ) : (
          <ul className="mt-3 flex flex-wrap gap-2" aria-label="Permissions for your role">
            {session.tenant.permissions.map((permission) => (
              <li
                key={permission}
                className="rounded-full border border-slate-700 bg-slate-900 px-3 py-1 text-xs text-slate-200"
              >
                {permissionLabel(permission)}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
