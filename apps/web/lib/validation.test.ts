import { describe, expect, it } from "vitest";

import {
  clientFormSchema,
  clientPayload,
  fieldErrors,
  loginSchema,
  normalizeGstin,
  periodFormSchema,
  validateUploadFile,
} from "./validation";

describe("loginSchema", () => {
  it("accepts a valid login", () => {
    expect(loginSchema.safeParse({ email: "Owner@Example.com ", password: "x" }).success).toBe(
      true,
    );
  });

  it("rejects blank and malformed values with field errors", () => {
    const result = loginSchema.safeParse({ email: "not-an-email", password: "" });
    expect(result.success).toBe(false);
    if (!result.success) {
      const errors = fieldErrors(result.error);
      expect(errors.email).toBeDefined();
      expect(errors.password).toBeDefined();
    }
  });
});

describe("clientFormSchema", () => {
  const base = { legal_name: "Acme Pvt Ltd", display_name: "", gstin: "", email: "" };

  it("accepts minimal and full clients", () => {
    expect(clientFormSchema.safeParse(base).success).toBe(true);
    expect(
      clientFormSchema.safeParse({
        ...base,
        display_name: "Acme",
        gstin: "27abcde1234f1z5",
        email: " Accounts@Acme.example ",
      }).success,
    ).toBe(true);
  });

  it("rejects a bad GSTIN or email", () => {
    expect(clientFormSchema.safeParse({ ...base, gstin: "SHORT" }).success).toBe(false);
    expect(clientFormSchema.safeParse({ ...base, gstin: "27ABCDE1234F1Z!" }).success).toBe(false);
    expect(clientFormSchema.safeParse({ ...base, email: "nope" }).success).toBe(false);
  });

  it("normalises the payload: trims, upper-cases GSTIN, omits empty optionals", () => {
    expect(normalizeGstin(" 27abcde1234f1z5 ")).toBe("27ABCDE1234F1Z5");
    expect(
      clientPayload({
        legal_name: " Acme Pvt Ltd ",
        display_name: " ",
        gstin: "27abcde1234f1z5",
        email: " Ops@Acme.example ",
      }),
    ).toEqual({
      legal_name: "Acme Pvt Ltd",
      display_name: undefined,
      gstin: "27ABCDE1234F1Z5",
      email: "ops@acme.example",
      metadata: {},
    });
  });
});

describe("periodFormSchema", () => {
  it("requires an end date on or after the start date", () => {
    expect(
      periodFormSchema.safeParse({ period_start: "2026-04-01", period_end: "2026-04-01" }).success,
    ).toBe(true);
    const bad = periodFormSchema.safeParse({
      period_start: "2026-06-30",
      period_end: "2026-04-01",
    });
    expect(bad.success).toBe(false);
    if (!bad.success) {
      expect(fieldErrors(bad.error).period_end).toContain("before");
    }
  });
});

describe("validateUploadFile", () => {
  const MAX = 1024;

  it("accepts a supported in-size file", () => {
    expect(validateUploadFile("bill.PDF", 100, MAX)).toBeNull();
    expect(validateUploadFile("scan.png", MAX, MAX)).toBeNull();
  });

  it("rejects empty, unsupported and oversized files", () => {
    expect(validateUploadFile("bill.pdf", 0, MAX)).toContain("empty");
    expect(validateUploadFile("evil.exe", 10, MAX)).toContain("not accepted");
    expect(validateUploadFile("bill.pdf", MAX + 1, MAX)).toContain("maximum size");
    expect(validateUploadFile("no-extension", 10, MAX)).toContain("not accepted");
  });
});
