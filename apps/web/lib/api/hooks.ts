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

export type ExceptionOut = components["schemas"]["ExceptionOut"];
export type ExceptionDetailOut = components["schemas"]["ExceptionDetailOut"];
export type MemberOut = components["schemas"]["MemberOut"];

type PageException = { items: ExceptionOut[]; next_cursor?: string | null };

export const exceptionKeys = {
  lists: ["exceptions", "list"] as const,
  detail: (id: string) => ["exceptions", "detail", id] as const,
};

export interface ExceptionFilters {
  status?: string;
  severity?: string;
  assignee?: string; // uuid | "me" | "unassigned"
  documentId?: string;
}

export function useExceptions(filters: ExceptionFilters) {
  const params = new URLSearchParams({ limit: "25" });
  if (filters.status) params.set("status", filters.status);
  if (filters.severity) params.set("severity", filters.severity);
  if (filters.assignee) params.set("assignee_id", filters.assignee);
  if (filters.documentId) params.set("document_id", filters.documentId);
  const base = params.toString();
  return useInfiniteQuery({
    queryKey: [...exceptionKeys.lists, filters],
    queryFn: ({ pageParam }) =>
      api.request<PageException>(
        `/api/exceptions?${base}${pageParam ? `&cursor=${encodeURIComponent(pageParam)}` : ""}`,
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    retry: false,
  });
}

export function useException(exceptionId: string) {
  return useQuery({
    queryKey: exceptionKeys.detail(exceptionId),
    queryFn: () => api.request<ExceptionDetailOut>(`/api/exceptions/${exceptionId}`),
    enabled: exceptionId.length > 0,
    retry: false,
  });
}

export function useMembers() {
  return useQuery({
    queryKey: ["members"],
    queryFn: () => api.request<MemberOut[]>("/api/members"),
    retry: false,
  });
}

export function useExceptionActions(exceptionId: string) {
  const queryClient = useQueryClient();
  const invalidate = async () => {
    await queryClient.invalidateQueries({ queryKey: exceptionKeys.detail(exceptionId) });
    await queryClient.invalidateQueries({ queryKey: exceptionKeys.lists });
  };
  const resolve = useMutation({
    mutationFn: (note: string) =>
      api.request<ExceptionOut>(`/api/exceptions/${exceptionId}/resolve`, {
        method: "POST",
        body: JSON.stringify({ note }),
      }),
    onSuccess: invalidate,
  });
  const dismiss = useMutation({
    mutationFn: (note: string) =>
      api.request<ExceptionOut>(`/api/exceptions/${exceptionId}/dismiss`, {
        method: "POST",
        body: JSON.stringify({ note }),
      }),
    onSuccess: invalidate,
  });
  const reopen = useMutation({
    mutationFn: (note?: string) =>
      api.request<ExceptionOut>(`/api/exceptions/${exceptionId}/reopen`, {
        method: "POST",
        body: JSON.stringify(note ? { note } : {}),
      }),
    onSuccess: invalidate,
  });
  const assign = useMutation({
    mutationFn: (assigneeId: string) =>
      api.request<ExceptionOut>(`/api/exceptions/${exceptionId}`, {
        method: "PATCH",
        body: JSON.stringify({ assignee_id: assigneeId }),
      }),
    onSuccess: invalidate,
  });
  const transition = useMutation({
    mutationFn: (status: string) =>
      api.request<ExceptionOut>(`/api/exceptions/${exceptionId}`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      }),
    onSuccess: invalidate,
  });
  return { resolve, dismiss, reopen, assign, transition };
}

export type ReviewBundleOut = components["schemas"]["ReviewBundleOut"];

export const reviewKeys = {
  bundle: (id: string) => ["documents", "review-bundle", id] as const,
};

export function useReviewBundle(documentId: string) {
  return useQuery({
    queryKey: reviewKeys.bundle(documentId),
    queryFn: () => api.request<ReviewBundleOut>(`/api/documents/${documentId}/review-bundle`),
    enabled: documentId.length > 0,
    retry: false,
  });
}

export function useCreateCorrection(documentId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      extractionId: string;
      fieldName: string;
      value: unknown;
      idempotencyKey: string;
    }) =>
      api.request<components["schemas"]["apps__api__schemas__corrections__CorrectionOut"]>(
        `/api/documents/${documentId}/corrections`,
        {
          method: "POST",
          headers: { "Idempotency-Key": input.idempotencyKey },
          body: JSON.stringify({
            extraction_id: input.extractionId,
            field_name: input.fieldName,
            value: input.value,
          }),
        },
      ),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: reviewKeys.bundle(documentId) });
      await queryClient.invalidateQueries({ queryKey: documentKeys.detail(documentId) });
      await queryClient.invalidateQueries({ queryKey: documentKeys.lists });
    },
  });
}

export function useCreateApproval(documentId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      decision: "APPROVE" | "REJECT" | "RETURN";
      comments?: string;
      expectedExtractionId: string;
      idempotencyKey: string;
    }) =>
      api.request<components["schemas"]["ApprovalOut"]>(`/api/documents/${documentId}/approvals`, {
        method: "POST",
        headers: { "Idempotency-Key": input.idempotencyKey },
        body: JSON.stringify({
          decision: input.decision,
          comments: input.comments ?? null,
          expected_extraction_id: input.expectedExtractionId,
        }),
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: reviewKeys.bundle(documentId) });
      await queryClient.invalidateQueries({ queryKey: documentKeys.detail(documentId) });
      await queryClient.invalidateQueries({ queryKey: documentKeys.lists });
    },
  });
}

export function useCreateExport(documentId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: { format: "CSV" | "JSON"; idempotencyKey: string }) =>
      api.request<components["schemas"]["ExportOut"]>(`/api/documents/${documentId}/exports`, {
        method: "POST",
        headers: { "Idempotency-Key": input.idempotencyKey },
        body: JSON.stringify({ format: input.format }),
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: reviewKeys.bundle(documentId) });
      await queryClient.invalidateQueries({ queryKey: documentKeys.detail(documentId) });
    },
  });
}
