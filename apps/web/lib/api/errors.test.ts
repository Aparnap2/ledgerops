import { describe, expect, it } from "vitest";

import { isApiError, parseErrorEnvelope } from "./errors";

describe("parseErrorEnvelope", () => {
  it("parses the backend envelope", () => {
    const error = parseErrorEnvelope(
      {
        error: {
          code: "INVALID_CREDENTIALS",
          message: "Invalid email or password.",
          request_id: "req-123",
          details: {},
        },
      },
      401,
    );
    expect(error).toBeInstanceOf(Error);
    expect(isApiError(error)).toBe(true);
    expect(error.status).toBe(401);
    expect(error.code).toBe("INVALID_CREDENTIALS");
    expect(error.message).toBe("Invalid email or password.");
    expect(error.requestId).toBe("req-123");
    expect(error.details).toEqual({});
  });

  it("keeps validation details", () => {
    const error = parseErrorEnvelope(
      {
        error: {
          code: "VALIDATION_ERROR",
          message: "Request validation failed.",
          request_id: "req-9",
          details: { errors: [{ loc: ["body", "legal_name"], msg: "required" }] },
        },
      },
      422,
    );
    expect(error.code).toBe("VALIDATION_ERROR");
    expect(error.details.errors).toBeDefined();
  });

  it("falls back by status for malformed bodies", () => {
    expect(parseErrorEnvelope(null, 500).message).toContain("server");
    expect(parseErrorEnvelope("garbage", 401).code).toBe("HTTP_401");
    expect(parseErrorEnvelope({ nope: true }, 403).message).toContain("permission");
    expect(parseErrorEnvelope(undefined, 404).requestId).toBeNull();
  });

  it("fills in a missing code from the status", () => {
    const error = parseErrorEnvelope({ error: { message: "Nope." } }, 409);
    expect(error.code).toBe("HTTP_409");
    expect(error.message).toBe("Nope.");
  });
});
