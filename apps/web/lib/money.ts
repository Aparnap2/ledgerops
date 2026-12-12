/**
 * Money and decimal-string display helpers (T-5.4).
 *
 * The API carries money as integer cents and computed decimals (ROI
 * percent, payback months, minutes, hours) as decimal strings, so no
 * binary float ever enters the ROI math. These helpers format those
 * values for display without float arithmetic: cents are split with
 * BigInt integer ops and decimal strings keep their fractional digits
 * verbatim, gaining only comma grouping in the integer part.
 */

const INTEGER_RE = /^-?\d+$/;
const DECIMAL_RE = /^(-?)(\d+)(\.\d*)?$/;

function groupIntegerPart(digits: string): string {
  return digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

/** Format integer cents as currency, e.g. 123456 -> "$1,234.56". */
export function formatCents(cents: number | string): string {
  const text = typeof cents === "number" ? String(cents) : cents.trim();
  if (!INTEGER_RE.test(text)) return text;
  const value = BigInt(text);
  const negative = value < 0n;
  const absolute = negative ? -value : value;
  const dollars = groupIntegerPart((absolute / 100n).toString());
  const remainder = (absolute % 100n).toString().padStart(2, "0");
  return `${negative ? "-" : ""}$${dollars}.${remainder}`;
}

/** Comma-format a decimal string, keeping fractional digits verbatim. */
export function formatDecimalString(value: string | number): string {
  const text = typeof value === "number" ? String(value) : value.trim();
  const match = DECIMAL_RE.exec(text);
  if (!match) return text;
  const [, sign, integerPart, fractionPart] = match;
  return `${sign ?? ""}${groupIntegerPart(integerPart ?? "")}${fractionPart ?? ""}`;
}

/** Format an unknown API value as cents currency; "—" when not integer cents. */
export function formatCentsValue(value: unknown): string {
  if (typeof value === "number" && Number.isInteger(value)) return formatCents(value);
  if (typeof value === "string" && INTEGER_RE.test(value.trim())) return formatCents(value);
  return "—";
}

/** Format an unknown API value as a decimal string; "—" when absent/not numeric. */
export function formatDecimalValue(value: unknown): string {
  if (typeof value === "string" && value.trim().length > 0) return formatDecimalString(value);
  if (typeof value === "number" && Number.isFinite(value)) return formatDecimalString(value);
  return "—";
}

/** Format an unknown API value as a grouped integer count; "—" when absent. */
export function formatIntegerValue(value: unknown): string {
  if (typeof value === "number" && Number.isInteger(value)) {
    return formatDecimalString(value);
  }
  if (typeof value === "string" && INTEGER_RE.test(value.trim())) {
    return formatDecimalString(value);
  }
  return "—";
}
