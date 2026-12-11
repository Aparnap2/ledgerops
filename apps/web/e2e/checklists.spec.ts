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

interface CreatedClient {
  id: string;
  legal_name: string;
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

const API = "http://localhost:8000";

test.describe("T-4.8 checklist + follow-up UI", () => {
  test("checklist readiness updates when a mandatory item is marked received", async ({ page }) => {
    test.setTimeout(180_000);
    await login(page);

    const stamp = Date.now();
    const legalName = `E2E Checklist Client ${stamp}`;

    // Seed via API: templates UI is out of T-4.8 scope.
    const clientResponse = await page.context().request.post(`${API}/api/clients`, {
      data: { legal_name: legalName },
    });
    expect(clientResponse.status()).toBe(201);
    const client = (await clientResponse.json()) as CreatedClient;

    const templateResponse = await page.context().request.post(`${API}/api/checklists/templates`, {
      data: {
        name: `E2E Period Checklist ${stamp}`,
        items: [
          { name: "Bank statement", document_types: ["BANK_STATEMENT"], required: true },
          { name: "Sales invoice", document_types: ["SALES_INVOICE"], required: true },
        ],
      },
    });
    expect(templateResponse.status()).toBe(201);
    const template = (await templateResponse.json()) as { id: string };

    const instantiateResponse = await page
      .context()
      .request.post(`${API}/api/checklists/clients/${client.id}/instantiate`, {
        data: { template_id: template.id },
      });
    expect([200, 201]).toContain(instantiateResponse.status());
    const instance = (await instantiateResponse.json()) as {
      id: string;
      readiness: { percent_satisfied: number | null };
    };
    expect(instance.readiness.percent_satisfied).toBe(0);

    await page.goto("/checklists");
    await expect(page.getByRole("heading", { name: "Checklists", exact: true })).toBeVisible();

    const card = page.locator("li").filter({ hasText: legalName });
    await expect(card.getByText("0% satisfied").first()).toBeVisible();
    await card.getByRole("button", { name: /Open checklist/ }).click();

    const detail = page.getByRole("region", { name: "Checklist detail" });
    await expect(detail.getByText("0% satisfied").first()).toBeVisible();
    await expect(detail.getByText("Bank statement").first()).toBeVisible();
    await expect(detail.getByText("Missing mandatory")).toBeVisible();

    const bankRow = detail.locator("tr").filter({ hasText: "Bank statement" });
    await bankRow.getByRole("button", { name: /Mark Bank statement received/ }).click();

    // Readiness header (detail) refetches after the PATCH: 1 of 2 mandatory.
    await expect(detail.getByText("50% satisfied").first()).toBeVisible();
    await expect(bankRow.getByText("Received")).toBeVisible();
    await expect(detail.getByText(/1 of 2 mandatory satisfied/)).toBeVisible();
  });

  test("follow-ups page loads and a created draft appears in the list", async ({ page }) => {
    test.setTimeout(180_000);
    await login(page);

    const stamp = Date.now();
    const legalName = `E2E FollowUp Client ${stamp}`;
    const subject = `E2E missing documents ${stamp}`;

    const clientResponse = await page.context().request.post(`${API}/api/clients`, {
      data: { legal_name: legalName },
    });
    expect(clientResponse.status()).toBe(201);

    await page.goto("/follow-ups");
    await expect(page.getByRole("heading", { name: "Follow-ups", exact: true })).toBeVisible();

    await page.getByLabel("Client", { exact: true }).selectOption({ label: legalName });
    await page.getByLabel("Subject", { exact: true }).fill(subject);
    await page.getByLabel("Body", { exact: true }).fill("Please send the missing bank statement.");
    await page.getByRole("button", { name: "Create draft", exact: true }).click();

    await expect(page.getByText(subject).first()).toBeVisible();
    await expect(page.getByText(/Draft created/)).toBeVisible();
  });
});
