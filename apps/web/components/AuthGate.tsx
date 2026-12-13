"use client";

/**
 * Route guard for authenticated areas.
 *
 * Tokens are httpOnly, so the browser cannot inspect them; this guard instead
 * asks the API who the caller is (`/api/auth/me`) and which firm is in context
 * (`/api/auth/tenant`). Both answers come from the server on every mount. If
 * no firm is selected on the access token (fresh login, or a refreshed token
 * issued before tenant selection), the first membership is selected
 * server-side — the choice is never trusted from client input.
 */

import { useRouter } from "next/navigation";
import { createContext, type ReactNode, useContext, useEffect, useRef } from "react";
import { isApiError } from "@/lib/api/errors";
import type { TenantSelection, TenantSummary, UserOut } from "@/lib/api/hooks";
import { useLogout, useMe, useSelectTenant, useTenant, useTenants } from "@/lib/api/hooks";
import { loginUrl } from "@/lib/auth/redirect";
import { ErrorAlert, GhostButton, LoadingState } from "./ui";

export interface SessionValue {
  user: UserOut;
  tenant: TenantSelection;
  tenants: TenantSummary[];
}

const SessionContext = createContext<SessionValue | null>(null);

export function useSession(): SessionValue {
  const value = useContext(SessionContext);
  if (!value) throw new Error("useSession must be used inside AuthGate");
  return value;
}

function currentPath(): string {
  return `${window.location.pathname}${window.location.search}`;
}

export default function AuthGate({ children }: { children: ReactNode }) {
  const router = useRouter();
  const me = useMe();
  const tenantQuery = useTenant(me.isSuccess);
  const tenantsQuery = useTenants(me.isSuccess);
  const selectTenant = useSelectTenant();
  const logout = useLogout();
  const selectAttempted = useRef(false);

  // Unauthenticated (refresh also failed) -> login with a safe return path.
  useEffect(() => {
    if (me.isError) router.replace(loginUrl(currentPath()));
  }, [me.isError, router]);

  // A valid session whose membership was revoked/suspended must fail closed.
  useEffect(() => {
    if (!tenantQuery.isError || !isApiError(tenantQuery.error)) return;
    const code = tenantQuery.error.code;
    if (code === "TENANT_REQUIRED") {
      if (!tenantsQuery.isSuccess || selectAttempted.current) return;
      const first = tenantsQuery.data[0];
      selectAttempted.current = true;
      if (!first) {
        router.replace(loginUrl(currentPath()));
        return;
      }
      selectTenant.mutate(first.id, {
        onError: () => router.replace(loginUrl(currentPath())),
      });
      return;
    }
    if (code === "MEMBERSHIP_INACTIVE" || code === "ROLE_INVALID") {
      router.replace(loginUrl(currentPath()));
    }
  }, [
    tenantQuery.isError,
    tenantQuery.error,
    tenantsQuery.isSuccess,
    tenantsQuery.data,
    selectTenant,
    router,
  ]);

  // Any other tenant failure (5xx, network) is terminal: show it with a
  // retry and a sign-out path instead of spinning forever.
  const tenantError =
    tenantQuery.isError && isApiError(tenantQuery.error) ? tenantQuery.error : null;
  const HANDLED_CODES = new Set(["TENANT_REQUIRED", "MEMBERSHIP_INACTIVE", "ROLE_INVALID"]);
  if (tenantError && !HANDLED_CODES.has(tenantError.code)) {
    return (
      <main className="mx-auto w-full max-w-xl px-6 py-16">
        <div className="space-y-4">
          <h1 className="text-xl font-semibold text-white">Could not load your workspace</h1>
          <ErrorAlert message={tenantError.message} requestId={tenantError.requestId} />
          <div className="flex gap-3">
            <GhostButton
              onClick={() => {
                void tenantQuery.refetch();
                void me.refetch();
              }}
            >
              Try again
            </GhostButton>
            <GhostButton
              disabled={logout.isPending}
              onClick={() =>
                logout.mutate(undefined, { onSettled: () => router.replace("/login") })
              }
            >
              {logout.isPending ? "Signing out…" : "Sign out"}
            </GhostButton>
          </div>
        </div>
      </main>
    );
  }

  if (!me.isSuccess || !tenantQuery.isSuccess) {
    return (
      <main className="mx-auto w-full max-w-xl px-6 py-16">
        <LoadingState label="Loading your workspace…" />
      </main>
    );
  }

  const value: SessionValue = {
    user: me.data,
    tenant: tenantQuery.data,
    tenants: tenantsQuery.data ?? [],
  };
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}
