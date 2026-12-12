import { describe, expect, it } from "vitest";

import { loginUrl, safeNextPath } from "./redirect";

describe("safeNextPath", () => {
  it("accepts internal absolute paths", () => {
    expect(safeNextPath("/clients")).toBe("/clients");
    expect(safeNextPath("/clients/123?tab=periods")).toBe("/clients/123?tab=periods");
  });

  it("rejects external and protocol-relative URLs", () => {
    expect(safeNextPath("https://evil.example/phish")).toBe("/clients");
    expect(safeNextPath("//evil.example")).toBe("/clients");
    expect(safeNextPath("/\\evil.example")).toBe("/clients");
    expect(safeNextPath("clients")).toBe("/clients");
  });

  it("falls back for missing input and the login page itself", () => {
    expect(safeNextPath(null)).toBe("/clients");
    expect(safeNextPath(undefined)).toBe("/clients");
    expect(safeNextPath("/login?next=/clients")).toBe("/clients");
  });

  it("supports a custom fallback", () => {
    expect(safeNextPath(null, "/overview")).toBe("/overview");
  });
});

describe("loginUrl", () => {
  it("encodes the next path", () => {
    expect(loginUrl("/clients?limit=25")).toBe("/login?next=%2Fclients%3Flimit%3D25");
  });
});
