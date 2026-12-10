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
}

const PDF_BUFFER = Buffer.from("%PDF-1.7\ne2e-upload-body\n");

test.describe("M0 document inbox", () => {
  test("upload PDF appears as RECEIVED and opens detail", async ({ page }) => {
    await login(page);

    // The seeded firm starts with no clients; create one via the API.
    const legalName = `E2E Upload Client ${Date.now()}`;
    const created = await page.context().request.post("http://localhost:8000/api/clients", {
      data: { legal_name: legalName },
    });
    expect(created.status()).toBe(201);

    await page.goto("/documents");
    await page.reload();
    await expect(page.getByRole("heading", { name: "Document inbox", exact: true })).toBeVisible();

    await page.getByRole("button", { name: "Upload document", exact: true }).click();
    await page
      .getByRole("dialog")
      .getByLabel(/client/i)
      .selectOption({ label: legalName });
    await page.locator("#upload-file").setInputFiles({
      name: "e2e-bill.pdf",
      mimeType: "application/pdf",
      buffer: PDF_BUFFER,
    });
    await page.getByRole("button", { name: "Upload", exact: true }).click();

    const row = page.getByRole("link", { name: "e2e-bill.pdf", exact: true });
    await expect(row).toBeVisible();
    await expect(page.getByRole("cell", { name: "RECEIVED" }).first()).toBeVisible();

    await row.click();
    await expect(page.getByRole("heading", { name: "e2e-bill.pdf", exact: true })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Versions", exact: true })).toBeVisible();
    await expect(page.getByText("v1")).toBeVisible();
  });

  test("unsupported file type shows an inline validation error", async ({ page }) => {
    await login(page);

    const created = await page.context().request.post("http://localhost:8000/api/clients", {
      data: { legal_name: `E2E Reject Client ${Date.now()}` },
    });
    expect(created.status()).toBe(201);
    const client = await created.json();

    await page.goto("/documents");
    await page.getByRole("button", { name: "Upload document", exact: true }).click();
    await page
      .getByRole("dialog")
      .getByLabel(/client/i)
      .selectOption({ label: client.legal_name });
    await page.locator("#upload-file").setInputFiles({
      name: "evil.exe",
      mimeType: "application/pdf",
      buffer: PDF_BUFFER,
    });
    await page.getByRole("button", { name: "Upload", exact: true }).click();

    await expect(page.getByRole("alert").filter({ hasText: /not accepted/ })).toBeVisible();
  });
});
