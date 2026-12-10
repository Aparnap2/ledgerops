import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { expect, type Page, test } from "@playwright/test";

interface FirmCredentials {
  slug: string;
  email: string;
  password: string;
  tenant_id: string;
  user_id: string;
}

let firm: FirmCredentials;

test.beforeAll(() => {
  const path = resolve(process.cwd(), ".e2e/firm.json");
  firm = JSON.parse(readFileSync(path, "utf8")) as FirmCredentials;
});

async function login(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill(firm.email);
  await page.getByLabel(/password/i).fill(firm.password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/clients$/);
  await expect(page.getByRole("heading", { name: "Clients", exact: true })).toBeVisible();
}

test.describe("M0 authenticated client management", () => {
  test("logs in, creates a client, sees it listed and opens its detail", async ({ page }) => {
    await login(page);

    const legalName = `E2E Client ${Date.now()}`;
    await page.getByRole("link", { name: "New client", exact: true }).click();
    await page.getByLabel(/legal name/i).fill(legalName);
    await page.getByLabel("Display name (optional)", { exact: true }).fill(legalName);
    await page.getByLabel("GSTIN (optional)", { exact: true }).fill("27ABCDE1234F1Z5");
    await page.getByLabel("Email (optional)", { exact: true }).fill("accounts@e2e.example");
    await page.getByRole("button", { name: "Create client", exact: true }).click();

    // Detail page for the newly created client.
    await expect(page).toHaveURL(/\/clients\/[0-9a-f-]{36}$/);
    await expect(page.getByRole("heading", { name: legalName, exact: true })).toBeVisible();
    await expect(page.getByText("27ABCDE1234F1Z5")).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Accounting periods", exact: true }),
    ).toBeVisible();
    await expect(page.getByText("No accounting periods yet")).toBeVisible();

    // It persists: reload the detail, then find it in the list.
    await page.reload();
    await expect(page.getByRole("heading", { name: legalName, exact: true })).toBeVisible();

    await page.getByRole("link", { name: /All clients/ }).click();
    await expect(page).toHaveURL(/\/clients$/);
    await expect(page.getByText(legalName).first()).toBeVisible();
  });

  test("unauthenticated user is redirected to login", async ({ page }) => {
    await page.goto("/clients");
    await expect(page).toHaveURL(/\/login\?next=%2Fclients/);
    await expect(
      page.getByRole("heading", { name: "Sign in to LedgerOps", exact: true }),
    ).toBeVisible();
  });

  test("failed login shows the backend error and stays on login", async ({ page }) => {
    await page.goto("/login");
    await page.getByLabel(/email/i).fill(firm.email);
    await page.getByLabel(/password/i).fill("wrong-password-value");
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(
      page.getByRole("alert").filter({ hasText: "Invalid email or password." }),
    ).toBeVisible();
    await expect(page).toHaveURL(/\/login/);
  });

  test("expired access cookie is recovered by refresh", async ({ page }) => {
    await login(page);

    const before = await page.context().cookies();
    expect(before.some((cookie) => cookie.name === "lo_access")).toBe(true);

    await page.context().clearCookies({ name: "lo_access" });
    await page.reload();

    await expect(page.getByRole("heading", { name: "Clients", exact: true })).toBeVisible();
    const after = await page.context().cookies();
    expect(after.some((cookie) => cookie.name === "lo_access")).toBe(true);
  });

  test("invalid refresh token redirects to login", async ({ page }) => {
    await login(page);

    await page.context().clearCookies({ name: "lo_access" });
    await page.context().addCookies([
      {
        name: "lo_refresh",
        value: "not-a-valid-refresh-token",
        domain: "localhost",
        path: "/api/auth",
        httpOnly: true,
        sameSite: "Strict",
      },
    ]);
    await page.goto("/clients");

    await expect(page).toHaveURL(/\/login/);
    await expect(
      page.getByRole("heading", { name: "Sign in to LedgerOps", exact: true }),
    ).toBeVisible();
  });

  test("logout revokes the session so the old refresh token no longer works", async ({ page }) => {
    await login(page);

    const cookies = await page.context().cookies();
    const refresh = cookies.find((cookie) => cookie.name === "lo_refresh");
    expect(refresh?.value).toBeTruthy();

    await page.getByRole("button", { name: "Sign out", exact: true }).click();
    await expect(page).toHaveURL(/\/login/);
    await expect(
      page.getByRole("heading", { name: "Sign in to LedgerOps", exact: true }),
    ).toBeVisible();

    const replay = await page.context().request.post("http://localhost:8000/api/auth/refresh", {
      headers: { Cookie: `lo_refresh=${refresh?.value ?? ""}` },
    });
    expect(replay.status()).toBe(401);

    await page.goto("/clients");
    await expect(page).toHaveURL(/\/login/);
  });
});
