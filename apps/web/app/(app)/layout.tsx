import type { ReactNode } from "react";
import AppShell from "@/components/AppShell";
import AuthGate from "@/components/AuthGate";

export default function ProtectedLayout({ children }: { children: ReactNode }) {
  return (
    <AuthGate>
      <AppShell>{children}</AppShell>
    </AuthGate>
  );
}
