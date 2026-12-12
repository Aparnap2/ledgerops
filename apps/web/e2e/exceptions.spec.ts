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

// Matches e2e/fixtures/extraction.json: classified PURCHASE_INVOICE but
// missing grand_total -> VAL-001 exception via the worker pipeline.
const INVOICE_BYTES = Buffer.from("%PDF-1.7\ne2e-exceptions-invoice\n");

test.describe("M0 exception workflow", () => {
  test("validation exception appears, resolves with a note, and audits", async ({ page }) => {
    test.setTimeout(180_000);
    await login(page);

    const legalName = `E2E Exception Client ${Date.now()}`;
    const created = await page.context().request.post("http://localhost:8000/api/clients", {
      data: { legal_name: legalName },
    });
    expect(created.status()).toBe(201);
    const client = await created.json();

    const uploaded = await page.context().request.post("http://localhost:8000/api/documents", {
      multipart: {
        file: { name: "e2e-bill.pdf", mimeType: "application/pdf", buffer: INVOICE_BYTES },
        client_id: client.id,
      },
      headers: { "Idempotency-Key": `e2e-exc-${Date.now()}` },
    });
    expect(uploaded.status()).toBe(201);
    const uploadedBody = (await uploaded.json()) as { id: string };
    const documentId = uploadedBody.id;

    await page.goto("/exceptions");
    const row = page.getByRole("link", { name: /VAL-001/ });
    // The worker pipeline is asynchronous (relay beat + intake + classify).
    // Poll for the exception belonging to THIS upload's document — never
    // just any exception in the tenant.
    await expect
      .poll(
        async () => {
          const res = await page
            .context()
            .request.get(`http://localhost:8000/api/exceptions?document_id=${documentId}`);
          const body = (await res.json()) as {
            items?: Array<{ id: string; document_id: string; code: string }>;
          };
          const mine = (body.items ?? []).filter(
            (item) => item.document_id === documentId && item.code === "VAL-001",
          );
          return mine.length;
        },
        { timeout: 90_000, intervals: [2_000] },
      )
      .toBeGreaterThan(0);
    await page.reload();
    await expect(row).toBeVisible();
    await row.click();

    await expect(page.getByRole("heading", { name: "VAL-001", exact: true })).toBeVisible();
    await expect(page.getByText("grand_total").first()).toBeVisible();

    await page.getByLabel(/resolution note/i).fill("Confirmed: total is on the next page copy.");
    await page.getByRole("button", { name: "Resolve", exact: true }).click();

    await expect(page.getByText("RESOLVED").first()).toBeVisible();
    await expect(page.getByText(/exception\.status_changed/).first()).toBeVisible();
  });
});
