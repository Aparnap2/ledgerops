/** Safe handling of post-login redirect targets (no open redirects). */

const FALLBACK = "/clients";

export function safeNextPath(input: string | null | undefined, fallback = FALLBACK): string {
  if (!input) return fallback;
  if (!input.startsWith("/") || input.startsWith("//") || input.includes("\\")) {
    return fallback;
  }
  try {
    const url = new URL(input, "http://localhost");
    const target = `${url.pathname}${url.search}`;
    if (url.pathname === "/login") return fallback;
    return target;
  } catch {
    return fallback;
  }
}

export function loginUrl(nextPath: string): string {
  return `/login?next=${encodeURIComponent(nextPath)}`;
}
