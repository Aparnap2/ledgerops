/** Parsing for the backend error envelope: { error: { code, message, request_id, details } }. */

export interface ApiErrorInit {
  status: number;
  code: string;
  message: string;
  requestId: string | null;
  details: Record<string, unknown>;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId: string | null;
  readonly details: Record<string, unknown>;

  constructor(init: ApiErrorInit) {
    super(init.message);
    this.name = "ApiError";
    this.status = init.status;
    this.code = init.code;
    this.requestId = init.requestId;
    this.details = init.details;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function fallbackMessage(status: number): string {
  if (status === 401) return "Your session has expired. Please sign in again.";
  if (status === 403) return "You do not have permission to perform this action.";
  if (status === 404) return "The requested resource was not found.";
  if (status === 409) return "This conflicts with existing data.";
  if (status >= 500) return "Something went wrong on the server. Please try again later.";
  return "The request failed. Please review the details and try again.";
}

/** Convert an unknown response body into a typed ApiError. Never throws. */
export function parseErrorEnvelope(body: unknown, status: number): ApiError {
  if (isRecord(body) && isRecord(body.error)) {
    const error = body.error;
    const message = error.message;
    return new ApiError({
      status,
      code: typeof error.code === "string" && error.code ? error.code : `HTTP_${status}`,
      message: typeof message === "string" && message ? message : fallbackMessage(status),
      requestId: typeof error.request_id === "string" ? error.request_id : null,
      details: isRecord(error.details) ? error.details : {},
    });
  }
  return new ApiError({
    status,
    code: `HTTP_${status}`,
    message: fallbackMessage(status),
    requestId: null,
    details: {},
  });
}

export function isApiError(value: unknown): value is ApiError {
  return value instanceof ApiError;
}

/** Human-readable message for display; falls back for unexpected failures. */
export function errorMessage(value: unknown, fallback = "Something went wrong."): string {
  if (value instanceof ApiError) return value.message;
  if (value instanceof Error && value.message) return value.message;
  return fallback;
}
