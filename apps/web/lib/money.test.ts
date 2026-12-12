import { describe, expect, it } from "vitest";

import {
  formatCents,
  formatCentsValue,
  formatDecimalString,
  formatDecimalValue,
  formatIntegerValue,
} from "./money";

describe("formatCents", () => {
  it("formats integer cents as currency with comma grouping", () => {
    expect(formatCents(0)).toBe("$0.00");
    expect(formatCents(5)).toBe("$0.05");
    expect(formatCents(123456)).toBe("$1,234.56");
    expect(formatCents("100000000")).toBe("$1,000,000.00");
  });

  it("formats negative cents with a leading minus", () => {
    expect(formatCents(-250)).toBe("-$2.50");
    expect(formatCents("-123456789")).toBe("-$1,234,567.89");
  });

  it("returns non-integer input verbatim instead of rounding floats", () => {
    expect(formatCents("12.5")).toBe("12.5");
  });
});

describe("formatDecimalString", () => {
  it("groups the integer part and keeps fractional digits verbatim", () => {
    expect(formatDecimalString("1234567.8900")).toBe("1,234,567.8900");
    expect(formatDecimalString("-42.50")).toBe("-42.50");
    expect(formatDecimalString("0.0000")).toBe("0.0000");
    expect(formatDecimalString(12345)).toBe("12,345");
  });
});

describe("unknown-value formatters", () => {
  it("render cents, decimals and counts, with an em dash when absent", () => {
    expect(formatCentsValue(1999)).toBe("$19.99");
    expect(formatCentsValue("1999")).toBe("$19.99");
    expect(formatCentsValue(null)).toBe("—");
    expect(formatCentsValue("abc")).toBe("—");
    expect(formatDecimalValue("12.340")).toBe("12.340");
    expect(formatDecimalValue(null)).toBe("—");
    expect(formatIntegerValue(1234567)).toBe("1,234,567");
    expect(formatIntegerValue(undefined)).toBe("—");
  });
});
