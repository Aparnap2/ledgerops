"use client";

/** Authenticated application shell: §11.2 navigation with M0-real sections. */

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { type ReactNode, useId, useState } from "react";

import { errorMessage } from "@/lib/api/errors";
import { useLogout, useSelectTenant } from "@/lib/api/hooks";
import { useSession } from "./AuthGate";
import { ErrorAlert } from "./ui";

interface NavItem {
  label: string;
  href?: string;
  milestone?: string;
}

const NAV: { section: string; items: NavItem[] }[] = [
  {
    section: "Workspace",
    items: [
      { label: "Overview", href: "/overview" },
      { label: "Clients", href: "/clients" },
    ],
  },
  {
    section: "Operations",
    items: [
      { label: "Document Inbox", href: "/documents" },
      { label: "Checklists", href: "/checklists" },
      { label: "Exceptions", href: "/exceptions" },
      { label: "My Tasks", milestone: "M1" },
      { label: "Follow-ups", href: "/follow-ups" },
      { label: "Approvals", milestone: "M1" },
    ],
  },
  {
    section: "Reporting",
    items: [
      { label: "Processing Performance", milestone: "Later" },
      { label: "Client Readiness", milestone: "Later" },
      { label: "ROI Report", milestone: "Later" },
    ],
  },
  {
    section: "Settings",
    items: [
      { label: "Users & Roles", milestone: "Later" },
      { label: "Document Types", milestone: "M1" },
      { label: "Validation Rules", milestone: "M1" },
      { label: "Integrations", milestone: "Later" },
      { label: "Audit Log", milestone: "Later" },
    ],
  },
];

function isActive(pathname: string, href: string): boolean {
  return pathname === href || pathname.startsWith(`${href}/`);
}

function TenantPicker() {
  const session = useSession();
  const router = useRouter();
  const selectTenant = useSelectTenant();
  const selectId = useId();
  const [switchError, setSwitchError] = useState<string | null>(null);

  if (session.tenants.length <= 1) {
    return (
      <div>
        <p className="truncate text-sm font-semibold text-slate-100">
          {session.tenant.tenant.name}
        </p>
        <p className="text-xs text-slate-400">
          {session.tenant.tenant.slug} · {session.tenant.role}
        </p>
      </div>
    );
  }

  return (
    <div>
      <label htmlFor={selectId} className="sr-only">
        Active firm
      </label>
      <select
        id={selectId}
        className="w-full rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-sm text-slate-100 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/40"
        value={session.tenant.tenant.id}
        disabled={selectTenant.isPending}
        aria-busy={selectTenant.isPending || undefined}
        onChange={(event) => {
          setSwitchError(null);
          selectTenant.mutate(event.target.value, {
            onSuccess: () => router.push("/clients"),
            onError: (error) => setSwitchError(errorMessage(error, "Could not switch firm.")),
          });
        }}
      >
        {session.tenants.map((tenant) => (
          <option key={tenant.id} value={tenant.id}>
            {tenant.name} ({tenant.role})
          </option>
        ))}
      </select>
      {selectTenant.isPending ? (
        <p role="status" className="mt-1 text-xs text-slate-400">
          Switching firm…
        </p>
      ) : null}
      {switchError ? (
        <div className="mt-2">
          <ErrorAlert message={switchError} />
        </div>
      ) : null}
    </div>
  );
}

function NavList({ pathname, mobile = false }: { pathname: string; mobile?: boolean }) {
  const linkClass = (active: boolean) =>
    `block rounded-lg px-2 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-emerald-300 ${
      mobile ? "focus:ring-inset" : ""
    } ${
      active
        ? "bg-emerald-600/20 font-medium text-emerald-200"
        : "text-slate-300 hover:bg-slate-800 hover:text-white"
    }`;

  const groups = mobile ? [{ section: "All", items: NAV.flatMap((g) => g.items) }] : NAV;

  return (
    <>
      {groups.map((group) => (
        <div key={group.section} className={mobile ? "contents" : ""}>
          {mobile ? null : (
            <p className="px-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              {group.section}
            </p>
          )}
          <ul
            className={`mt-1.5 space-y-0.5 ${mobile ? "flex gap-2 space-y-0" : ""}`}
            aria-label={mobile ? undefined : group.section}
          >
            {group.items.map((item) =>
              item.href ? (
                <li key={item.label} className="shrink-0">
                  <Link
                    href={item.href}
                    aria-current={isActive(pathname, item.href) ? "page" : undefined}
                    className={linkClass(isActive(pathname, item.href))}
                  >
                    {item.label}
                  </Link>
                </li>
              ) : (
                <li key={item.label} className="shrink-0">
                  <span className="flex items-center justify-between gap-2 rounded-lg px-2 py-2.5 text-sm text-slate-500">
                    {item.label}
                    <span className="sr-only">
                      (coming in {item.milestone ?? "a later milestone"})
                    </span>
                    <span
                      aria-hidden="true"
                      className="text-[10px] uppercase tracking-wide text-slate-400"
                    >
                      {item.milestone}
                    </span>
                  </span>
                </li>
              ),
            )}
          </ul>
        </div>
      ))}
    </>
  );
}

export default function AppShell({ children }: { children: ReactNode }) {
  const session = useSession();
  const pathname = usePathname() ?? "/";
  const router = useRouter();
  const logout = useLogout();

  const handleLogout = () => {
    logout.mutate(undefined, {
      onSettled: () => router.replace("/login"),
    });
  };

  const signOutButton = (className: string) => (
    <button type="button" onClick={handleLogout} disabled={logout.isPending} className={className}>
      {logout.isPending ? "Signing out…" : "Sign out"}
    </button>
  );

  return (
    <div className="min-h-screen lg:flex">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-4 focus:z-50 focus:rounded-lg focus:bg-emerald-400 focus:px-4 focus:py-2 focus:text-sm focus:font-semibold focus:text-slate-950"
      >
        Skip to main content
      </a>

      {/* Desktop sidebar */}
      <aside
        aria-label="Workspace"
        className="sticky top-0 hidden h-screen w-64 shrink-0 flex-col border-r border-slate-800 bg-slate-900/60 px-4 py-5 lg:flex"
      >
        <p className="px-2 text-xs font-semibold uppercase tracking-[0.2em] text-emerald-400">
          LedgerOps
        </p>
        <div className="mt-4 px-2">
          <TenantPicker />
        </div>
        <nav aria-label="Primary" className="mt-6 flex-1 space-y-5 overflow-y-auto">
          <NavList pathname={pathname} />
        </nav>
        <div className="border-t border-slate-800 pt-4">
          <p className="truncate px-2 text-sm text-slate-200">{session.user.full_name}</p>
          <p className="truncate px-2 text-xs text-slate-400">{session.user.email}</p>
          {signOutButton(
            "mt-3 w-full rounded-lg border border-slate-700 px-3 py-2.5 text-sm text-slate-200 transition hover:border-slate-500 hover:text-white focus:outline-none focus:ring-2 focus:ring-emerald-300 disabled:opacity-60",
          )}
        </div>
      </aside>

      <div className="min-w-0 flex-1">
        {/* Mobile top bar + primary nav */}
        <header className="border-b border-slate-800 bg-slate-900/60 px-4 py-3 lg:hidden">
          <div className="flex items-center justify-between gap-3">
            <p className="text-xs font-semibold uppercase tracking-[0.2em] text-emerald-400">
              LedgerOps
            </p>
            {signOutButton(
              "rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-200 focus:outline-none focus:ring-2 focus:ring-emerald-300 disabled:opacity-60",
            )}
          </div>
          <div className="mt-3 flex items-center justify-between gap-3">
            <div className="min-w-0 flex-1">
              <TenantPicker />
            </div>
          </div>
          <nav aria-label="Workspace sections" className="mt-3 overflow-x-auto">
            <NavList pathname={pathname} mobile />
          </nav>
        </header>
        <main
          id="main-content"
          tabIndex={-1}
          className="mx-auto w-full max-w-5xl px-4 py-6 focus:outline-none sm:px-6 sm:py-8"
        >
          {children}
        </main>
      </div>
    </div>
  );
}
