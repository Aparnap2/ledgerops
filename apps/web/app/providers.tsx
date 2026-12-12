"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { type ReactNode, useEffect, useState } from "react";

import { api } from "@/lib/api/client";
import { loginUrl } from "@/lib/auth/redirect";

/**
 * App-wide providers. Also wires the API client's session-expired handler:
 * when refresh fails, cached authenticated state is dropped and the user is
 * sent to login (full navigation so no stale protected UI can linger).
 */
export default function Providers({ children }: { children: ReactNode }) {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: { retry: 1, staleTime: 30_000, refetchOnWindowFocus: false },
        },
      }),
  );

  useEffect(() => {
    api.setSessionExpiredHandler(() => {
      // Already on the login page: nothing to clear or redirect. (Clearing
      // here would reset the login page's own session probe into a loop.)
      if (window.location.pathname === "/login") return;
      queryClient.clear();
      const next = `${window.location.pathname}${window.location.search}`;
      window.location.href = loginUrl(next);
    });
    return () => api.setSessionExpiredHandler(null);
  }, [queryClient]);

  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
}
