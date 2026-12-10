"use client";

/** TanStack Query hooks bound to the generated OpenAPI types. */

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "./client";
import type { components } from "./schema";

export type UserOut = components["schemas"]["UserOut"];
export type SessionOut = components["schemas"]["SessionOut"];
export type TenantSummary = components["schemas"]["TenantSummary"];
export type TenantSelection = components["schemas"]["TenantSelection"];
export type ClientOut = components["schemas"]["ClientOut"];
export type ClientCreate = components["schemas"]["ClientCreate"];
export type PeriodOut = components["schemas"]["PeriodOut"];
export type PeriodCreate = components["schemas"]["PeriodCreate"];
type PageClient = components["schemas"]["Page_ClientOut_"];
type PagePeriod = components["schemas"]["Page_PeriodOut_"];

export const sessionKeys = {
  me: ["session", "me"] as const,
  tenants: ["session", "tenants"] as const,
  tenant: ["session", "tenant"] as const,
};

export const clientKeys = {
  lists: ["clients", "list"] as const,
  detail: (id: string) => ["clients", "detail", id] as const,
  periods: (clientId: string) => ["periods", clientId] as const,
};

export function loginRequest(email: string, password: string): Promise<SessionOut> {
  return api.request<SessionOut>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
}

export function useMe(enabled = true) {
  return useQuery({
    queryKey: sessionKeys.me,
    queryFn: () => api.request<UserOut>("/api/auth/me"),
    enabled,
    retry: false,
  });
}

export function useTenants(enabled = true) {
  return useQuery({
    queryKey: sessionKeys.tenants,
    queryFn: () => api.request<TenantSummary[]>("/api/auth/tenants"),
    enabled,
    retry: false,
  });
}

export function useTenant(enabled = true) {
  return useQuery({
    queryKey: sessionKeys.tenant,
    queryFn: () => api.request<TenantSelection>("/api/auth/tenant"),
    enabled,
    retry: false,
  });
}

export function useSelectTenant() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (tenantId: string) =>
      api.request<TenantSelection>("/api/auth/tenant", {
        method: "POST",
        body: JSON.stringify({ tenant_id: tenantId }),
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: sessionKeys.tenant });
      await queryClient.invalidateQueries({ queryKey: clientKeys.lists });
      await queryClient.invalidateQueries({ queryKey: ["clients", "detail"] });
      await queryClient.invalidateQueries({ queryKey: ["periods"] });
    },
  });
}

export function useLogout() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      try {
        await api.request<void>("/api/auth/logout", { method: "POST" });
      } finally {
        api.invalidateSession();
        queryClient.clear();
      }
    },
  });
}

export function useClients(q: string) {
  return useInfiniteQuery({
    queryKey: [...clientKeys.lists, q],
    queryFn: ({ pageParam }) =>
      api.request<PageClient>(
        `/api/clients?limit=25${pageParam ? `&cursor=${encodeURIComponent(pageParam)}` : ""}${
          q ? `&q=${encodeURIComponent(q)}` : ""
        }`,
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    retry: false,
  });
}

export function useClient(clientId: string) {
  return useQuery({
    queryKey: clientKeys.detail(clientId),
    queryFn: () => api.request<ClientOut>(`/api/clients/${clientId}`),
    retry: false,
  });
}

export function useCreateClient() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ payload, key }: { payload: ClientCreate; key: string }) =>
      api.request<ClientOut>("/api/clients", {
        method: "POST",
        headers: { "Idempotency-Key": key },
        body: JSON.stringify(payload),
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: clientKeys.lists });
    },
  });
}

export function usePeriods(clientId: string) {
  return useInfiniteQuery({
    queryKey: clientKeys.periods(clientId),
    queryFn: ({ pageParam }) =>
      api.request<PagePeriod>(
        `/api/clients/${clientId}/periods?limit=25${pageParam ? `&cursor=${encodeURIComponent(pageParam)}` : ""}`,
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    retry: false,
  });
}

export function useCreatePeriod(clientId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ payload, key }: { payload: PeriodCreate; key: string }) =>
      api.request<PeriodOut>(`/api/clients/${clientId}/periods`, {
        method: "POST",
        headers: { "Idempotency-Key": key },
        body: JSON.stringify(payload),
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: clientKeys.periods(clientId) });
    },
  });
}

export type DocumentOut = components["schemas"]["DocumentOut"];
export type DocumentDetailOut = components["schemas"]["DocumentDetailOut"];
type PageDocument = components["schemas"]["Page_DocumentOut_"];

export const documentKeys = {
  lists: ["documents", "list"] as const,
  detail: (id: string) => ["documents", "detail", id] as const,
};

export interface DocumentFilters {
  clientId?: string;
  status?: string;
  documentType?: string;
  receivedFrom?: string;
  receivedTo?: string;
}

export function useDocuments(filters: DocumentFilters) {
  const params = new URLSearchParams({ limit: "25" });
  if (filters.clientId) params.set("client_id", filters.clientId);
  if (filters.status) params.set("status", filters.status);
  if (filters.documentType) params.set("document_type", filters.documentType);
  if (filters.receivedFrom) params.set("received_from", filters.receivedFrom);
  if (filters.receivedTo) params.set("received_to", filters.receivedTo);
  const base = params.toString();
  return useInfiniteQuery({
    queryKey: [...documentKeys.lists, filters],
    queryFn: ({ pageParam }) =>
      api.request<PageDocument>(
        `/api/documents?${base}${pageParam ? `&cursor=${encodeURIComponent(pageParam)}` : ""}`,
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    retry: false,
  });
}

export function useDocument(documentId: string) {
  return useQuery({
    queryKey: documentKeys.detail(documentId),
    queryFn: () => api.request<DocumentDetailOut>(`/api/documents/${documentId}`),
    enabled: documentId.length > 0,
    retry: false,
  });
}

export function useClientOptions() {
  return useQuery({
    queryKey: ["clients", "select-options"],
    queryFn: () => api.request<PageClient>("/api/clients?limit=100"),
    retry: false,
  });
}

export function useUploadDocument() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (formData: FormData) =>
      api.request<DocumentOut>("/api/documents", { method: "POST", body: formData }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: documentKeys.lists });
    },
  });
}
