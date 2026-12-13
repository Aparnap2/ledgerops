import type { Metadata } from "next";
import LoginForm from "@/components/LoginForm";

import { safeNextPath } from "@/lib/auth/redirect";

export const metadata: Metadata = { title: "Sign in" };

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ next?: string }>;
}) {
  const { next } = await searchParams;
  return (
    <main className="mx-auto flex min-h-screen w-full max-w-md flex-col justify-center px-6 py-10">
      <p className="mb-6 text-xs font-semibold uppercase tracking-[0.2em] text-emerald-400">
        LedgerOps
      </p>
      <LoginForm next={safeNextPath(next)} />
    </main>
  );
}
