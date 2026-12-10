"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { api } from "@/lib/api/client";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { loginRequest, type TenantSummary, useMe } from "@/lib/api/hooks";
import { fieldErrors, type LoginValues, loginSchema } from "@/lib/validation";
import { ErrorAlert, LoadingState, PrimaryButton, TextField, ValidationSummary } from "./ui";

export default function LoginForm({ next }: { next: string }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const me = useMe();
  const [values, setValues] = useState<LoginValues>({ email: "", password: "" });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [serverError, setServerError] = useState<string | null>(null);
  const [requestId, setRequestId] = useState<string | null>(null);
  const [attempts, setAttempts] = useState(0);

  // Already signed in (e.g. landed here after session restore): go onward.
  useEffect(() => {
    if (me.data) router.replace(next);
  }, [me.data, next, router]);

  const login = useMutation({
    mutationFn: async (submitted: LoginValues) => {
      await loginRequest(submitted.email.trim().toLowerCase(), submitted.password);
      const tenants = await api.request<TenantSummary[]>("/api/auth/tenants");
      const first = tenants[0];
      if (!first) {
        await api.request("/api/auth/logout", { method: "POST" }).catch(() => undefined);
        api.invalidateSession();
        queryClient.clear();
        throw new Error(
          "Your account is not assigned to a firm yet. Ask a firm owner to invite you.",
        );
      }
      // Server-side membership check picks the firm; the client only names
      // one of the caller's own memberships returned above.
      await api.request("/api/auth/tenant", {
        method: "POST",
        body: JSON.stringify({ tenant_id: first.id }),
      });
    },
    onSuccess: async () => {
      await queryClient.invalidateQueries();
      router.replace(next);
    },
    onError: (error) => {
      setServerError(errorMessage(error, "Sign-in failed. Please try again."));
      setRequestId(isApiError(error) ? error.requestId : null);
    },
  });

  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    setServerError(null);
    setRequestId(null);
    const parsed = loginSchema.safeParse(values);
    if (!parsed.success) {
      setErrors(fieldErrors(parsed.error));
      setAttempts((a) => a + 1);
      return;
    }
    setErrors({});
    login.mutate(parsed.data);
  };

  if (me.isPending) return <LoadingState label="Checking your session…" />;

  return (
    <form onSubmit={handleSubmit} noValidate className="space-y-5">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-white">Sign in to LedgerOps</h1>
        <p className="mt-2 text-sm text-slate-400">
          Use your firm account to manage clients and accounting periods.
        </p>
      </div>
      {serverError ? <ErrorAlert message={serverError} requestId={requestId} /> : null}
      {attempts > 0 ? (
        <ValidationSummary
          key={attempts}
          items={[
            ...(errors.email ? [{ href: "#email", label: "Email", message: errors.email }] : []),
            ...(errors.password
              ? [{ href: "#password", label: "Password", message: errors.password }]
              : []),
          ]}
        />
      ) : null}
      <TextField
        id="email"
        label="Email"
        type="email"
        autoComplete="username"
        placeholder="you@firm.example"
        value={values.email}
        error={errors.email}
        onChange={(event) => {
          setValues((v) => ({ ...v, email: event.target.value }));
          setErrors((e) => Object.fromEntries(Object.entries(e).filter(([k]) => k !== "email")));
        }}
        required
      />
      <TextField
        id="password"
        label="Password"
        type="password"
        autoComplete="current-password"
        value={values.password}
        error={errors.password}
        onChange={(event) => {
          setValues((v) => ({ ...v, password: event.target.value }));
          setErrors((e) => Object.fromEntries(Object.entries(e).filter(([k]) => k !== "password")));
        }}
        required
      />
      <PrimaryButton type="submit" className="w-full" disabled={login.isPending}>
        {login.isPending ? "Signing in…" : "Sign in"}
      </PrimaryButton>
    </form>
  );
}
