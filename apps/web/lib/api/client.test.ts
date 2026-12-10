import { describe, expect, it, vi } from "vitest";

import { ApiClient } from "./client";
import { isApiError } from "./errors";

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

const envelope = (code: string, message: string) => ({
  error: { code, message, request_id: "req-test", details: {} },
});

describe("ApiClient session recovery", () => {
  it("refreshes once on 401 and retries the original request", async () => {
    const calls: string[] = [];
    const fetchFn = vi.fn(async (input: string) => {
      calls.push(input);
      if (input.endsWith("/api/auth/refresh")) return jsonResponse(200, {});
      if (calls.filter((c) => c.endsWith("/api/clients")).length === 1) {
        return jsonResponse(401, envelope("UNAUTHENTICATED", "Authentication required."));
      }
      return jsonResponse(200, { items: [], next_cursor: null });
    });
    const client = new ApiClient({ baseUrl: "http://api.test", fetchFn });

    const result = await client.request<{ items: unknown[] }>("/api/clients");

    expect(result.items).toEqual([]);
    expect(calls.filter((c) => c.endsWith("/api/auth/refresh"))).toHaveLength(1);
    expect(calls.filter((c) => c.endsWith("/api/clients"))).toHaveLength(2);
  });

  it("shares one refresh across concurrent 401s", async () => {
    let refreshCount = 0;
    const seen = new Set<string>();
    const fetchFn = vi.fn(async (input: string) => {
      if (input.endsWith("/api/auth/refresh")) {
        refreshCount += 1;
        await new Promise((r) => setTimeout(r, 10));
        return jsonResponse(200, {});
      }
      if (!seen.has(input)) {
        seen.add(input);
        return jsonResponse(401, envelope("UNAUTHENTICATED", "Authentication required."));
      }
      return jsonResponse(200, { path: input });
    });
    const client = new ApiClient({ baseUrl: "http://api.test", fetchFn });

    const [a, b] = await Promise.all([
      client.request("/api/auth/me"),
      client.request("/api/clients"),
    ]);

    expect(a).toBeDefined();
    expect(b).toBeDefined();
    expect(refreshCount).toBe(1);
  });

  it("notifies session-expired and throws when refresh fails", async () => {
    const onSessionExpired = vi.fn();
    const fetchFn = vi.fn(async (input: string) =>
      input.endsWith("/api/auth/refresh")
        ? jsonResponse(401, envelope("INVALID_REFRESH_TOKEN", "Refresh token is not valid."))
        : jsonResponse(401, envelope("UNAUTHENTICATED", "Authentication required.")),
    );
    const client = new ApiClient({ baseUrl: "http://api.test", fetchFn, onSessionExpired });

    const failure = await client.request("/api/clients").catch((e: unknown) => e);

    expect(isApiError(failure)).toBe(true);
    if (isApiError(failure)) expect(failure.status).toBe(401);
    expect(onSessionExpired).toHaveBeenCalledTimes(1);
  });

  it("does not attempt refresh for login failures", async () => {
    const fetchFn = vi.fn(async (_input: string, _init?: RequestInit) =>
      jsonResponse(401, envelope("INVALID_CREDENTIALS", "Invalid email or password.")),
    );
    const client = new ApiClient({ baseUrl: "http://api.test", fetchFn });

    await expect(
      client.request("/api/auth/login", { method: "POST", body: "{}" }),
    ).rejects.toMatchObject({ code: "INVALID_CREDENTIALS" });
    expect(fetchFn.mock.calls.filter(([input]) => String(input).endsWith("/refresh"))).toHaveLength(
      0,
    );
  });

  it("retries a 409 REFRESH_IN_PROGRESS refresh a bounded number of times", async () => {
    let refreshAttempts = 0;
    const fetchFn = vi.fn(async (input: string) => {
      if (input.endsWith("/api/auth/refresh")) {
        refreshAttempts += 1;
        if (refreshAttempts === 1) {
          return jsonResponse(409, envelope("REFRESH_IN_PROGRESS", "already running"));
        }
        return jsonResponse(200, {});
      }
      return jsonResponse(200, { ok: true });
    });
    const client = new ApiClient({
      baseUrl: "http://api.test",
      fetchFn,
      refreshRetryDelayMs: 1,
    });

    await expect(client.refreshSession()).resolves.toBe(true);
    expect(refreshAttempts).toBe(2);
  });

  it("never loops: a second 401 after refresh is thrown, not retried again", async () => {
    let clientCalls = 0;
    const fetchFn = vi.fn(async (input: string) => {
      if (input.endsWith("/api/auth/refresh")) return jsonResponse(200, {});
      clientCalls += 1;
      return jsonResponse(401, envelope("UNAUTHENTICATED", "Authentication required."));
    });
    const client = new ApiClient({ baseUrl: "http://api.test", fetchFn });

    await expect(client.request("/api/clients")).rejects.toMatchObject({ status: 401 });
    expect(clientCalls).toBe(2); // original + one retry
  });

  it("sends credentials and JSON content type by default", async () => {
    const fetchFn = vi.fn(async (_input: string, _init?: RequestInit) =>
      jsonResponse(200, { ok: true }),
    );
    const client = new ApiClient({ baseUrl: "http://api.test/", fetchFn });

    await client.request("/api/clients", { method: "POST", body: "{}" });

    const [url, init] = fetchFn.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("http://api.test/api/clients");
    expect(init.credentials).toBe("include");
    expect(new Headers(init.headers).get("content-type")).toBe("application/json");
  });
});

describe("ApiClient FormData handling", () => {
  it("does not force a JSON content type on FormData bodies", async () => {
    const fetchFn = vi.fn(async (_input: string, _init?: RequestInit) =>
      jsonResponse(201, { ok: true }),
    );
    const client = new ApiClient({ baseUrl: "http://api.test", fetchFn });
    const form = new FormData();
    form.append("client_id", "abc");

    await client.request("/api/documents", { method: "POST", body: form });

    const [, init] = fetchFn.mock.calls[0] as unknown as [string, RequestInit];
    expect(new Headers(init.headers).has("content-type")).toBe(false);
    expect(init.body).toBe(form);
  });
});
