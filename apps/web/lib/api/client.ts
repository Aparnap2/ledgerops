/**
 * Typed fetch client for the FastAPI backend.
 *
 * Auth tokens live only in httpOnly cookies set by the backend; this client
 * never sees, stores, or returns a token value. Requests always send cookies
 * (`credentials: "include"`).
 *
 * Session recovery: a 401 on a non-auth endpoint triggers a single-flight
 * `POST /api/auth/refresh`; concurrent 401s share one refresh attempt. The
 * original request is retried exactly once after a successful refresh, so a
 * dead session cannot loop. Refresh-endpoint 409s (another tab is already
 * rotating) are retried a bounded number of times.
 */

import { ApiError, parseErrorEnvelope } from "./errors";

export type FetchFn = (input: string, init?: RequestInit) => Promise<Response>;

export interface ApiClientOptions {
  baseUrl: string;
  fetchFn?: FetchFn;
  onSessionExpired?: () => void;
  refreshRetryDelayMs?: number;
}

const AUTH_PATHS = new Set(["/api/auth/login", "/api/auth/refresh"]);
const MAX_REFRESH_IN_PROGRESS_RETRIES = 2;

function pathOf(path: string): string {
  const [pathname] = path.split("?");
  return pathname ?? path;
}

async function parseBody(response: Response): Promise<unknown> {
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return null;
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export class ApiClient {
  readonly baseUrl: string;
  private readonly fetchFn: FetchFn;
  private readonly refreshRetryDelayMs: number;
  private sessionExpiredHandler: (() => void) | null;
  private refreshInFlight: Promise<boolean> | null = null;
  private generation = 0;

  constructor(options: ApiClientOptions) {
    this.baseUrl = options.baseUrl.replace(/\/+$/, "");
    this.fetchFn = options.fetchFn ?? ((input, init) => fetch(input, init));
    this.sessionExpiredHandler = options.onSessionExpired ?? null;
    this.refreshRetryDelayMs = options.refreshRetryDelayMs ?? 350;
  }

  setSessionExpiredHandler(handler: (() => void) | null): void {
    this.sessionExpiredHandler = handler;
  }

  /** Invalidate any in-flight refresh (call on logout). */
  invalidateSession(): void {
    this.generation += 1;
    this.refreshInFlight = null;
  }

  async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    return this.requestOnce<T>(path, init, false);
  }

  /** Single-flight refresh. Resolves true when new cookies were issued. */
  async refreshSession(): Promise<boolean> {
    if (this.refreshInFlight) return this.refreshInFlight;
    const generation = this.generation;
    const promise = (async () => {
      const refreshed = await this.doRefresh(0);
      return refreshed && generation === this.generation;
    })();
    this.refreshInFlight = promise;
    try {
      return await promise;
    } finally {
      if (this.refreshInFlight === promise) this.refreshInFlight = null;
    }
  }

  private async requestOnce<T>(path: string, init: RequestInit, retried: boolean): Promise<T> {
    let response: Response;
    try {
      response = await this.fetchFn(`${this.baseUrl}${path}`, this.withDefaults(init));
    } catch {
      throw new ApiError({
        status: 0,
        code: "NETWORK_ERROR",
        message: "Could not reach the server. Check your connection and try again.",
        requestId: null,
        details: {},
      });
    }

    if (response.status === 204) return undefined as T;

    const body = await parseBody(response);
    if (response.ok) return body as T;

    const error = parseErrorEnvelope(body, response.status);
    const canRefresh = response.status === 401 && !retried && !AUTH_PATHS.has(pathOf(path));

    if (canRefresh) {
      const refreshed = await this.refreshSession();
      if (refreshed) return this.requestOnce<T>(path, init, true);
      this.sessionExpiredHandler?.();
    }
    throw error;
  }

  private async doRefresh(inProgressRetries: number): Promise<boolean> {
    try {
      const response = await this.fetchFn(`${this.baseUrl}/api/auth/refresh`, {
        method: "POST",
        credentials: "include",
      });
      if (response.ok) return true;
      const error = parseErrorEnvelope(await parseBody(response), response.status);
      if (
        error.code === "REFRESH_IN_PROGRESS" &&
        inProgressRetries < MAX_REFRESH_IN_PROGRESS_RETRIES
      ) {
        await sleep(this.refreshRetryDelayMs);
        return this.doRefresh(inProgressRetries + 1);
      }
      return false;
    } catch {
      return false;
    }
  }

  private withDefaults(init: RequestInit): RequestInit {
    const headers = new Headers(init.headers);
    if (typeof init.body === "string" && !headers.has("content-type")) {
      headers.set("content-type", "application/json");
    }
    return { ...init, headers, credentials: init.credentials ?? "include" };
  }
}

export const apiBaseUrl = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

const configuredBaseUrl = apiBaseUrl;

/** Shared browser client. Tokens are never accessible to this code. */
export const api = new ApiClient({ baseUrl: configuredBaseUrl });
