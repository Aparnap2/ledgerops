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

interface CreatedSnapshot {
  id: string;
  period_start: string;
  period_end: string;
  roi: Record<string, unknown>;
  baseline: Record<string, unknown>;
}

interface DashboardSummaryResponse {
  generated_at: string;
  documents: { total: number; by_status: Record<string, number> };
  awaiting_review: number;
  open_exceptions: { total: number; by_severity: Record<string, number> };
  overdue_tasks: number;
  client_readiness: unknown[];
  processing: {
    runs_succeeded: number;
    avg_duration_seconds: number | null;
    p95_duration_seconds: number | null;
  };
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

test.describe("T-5.4 dashboard + reporting UI", () => {
  test("dashboard KPIs, reports snapshot ROI, and audit log filters", async ({ page }) => {
    test.setTimeout(180_000);
    await login(page);

    const stamp = Date.now();
    const legalName = `E2E Reporting Client ${stamp}`;

    // Seed via API: creating a client writes a client.created audit event.
    const clientResponse = await page.context().request.post(`${API}/api/clients`, {
      data: { legal_name: legalName },
    });
    expect(clientResponse.status()).toBe(201);
    const client = (await clientResponse.json()) as CreatedClient;
    expect(client.id).toBeTruthy();

    // Seed a snapshot. Expected ROI (Decimal-exact, server-side):
    // minutes saved 20, capacity 33.3333 h worth $2,000.00, cash -$50.00,
    // monthly benefit $1,950.00 -> ROI 1,950.00%, payback 0.62 months.
    const snapshotResponse = await page.context().request.post(`${API}/api/metrics/snapshots`, {
      data: {
        period_start: "2026-03-01",
        period_end: "2026-03-31",
        baseline_minutes_per_doc: "30",
        pilot_minutes_per_doc: "10",
        monthly_volume: 100,
        labor_cents_per_hour: 6000,
        recurring_software_cost_cents: 10000,
        implementation_cost_cents: 120000,
        avoided_rework_cents: 5000,
        overtime_avoided_cents: 0,
      },
    });
    expect(snapshotResponse.status()).toBe(201);
    const snapshot = (await snapshotResponse.json()) as CreatedSnapshot;
    expect(snapshot.roi.roi_percent).toBe("1950.00");
    expect(snapshot.roi.payback_months).toBe("0.62");
    expect(snapshot.roi.cash_savings_cents).toBe(-5000);
    expect(snapshot.roi.capacity_value_cents).toBe(200000);

    const summaryResponse = await page.context().request.get(`${API}/api/dashboard/summary`);
    expect(summaryResponse.status()).toBe(200);
    const summary = (await summaryResponse.json()) as DashboardSummaryResponse;
    expect(typeof summary.documents.total).toBe("number");

    // Dashboard KPIs on the existing /overview route.
    await page.goto("/overview");
    await expect(page.getByRole("heading", { name: "Overview", exact: true })).toBeVisible();
    await expect(page.getByText("Total documents", { exact: true })).toBeVisible();
    await expect(page.getByText("Awaiting review", { exact: true })).toBeVisible();
    await expect(page.getByText("Open exceptions", { exact: true })).toBeVisible();
    await expect(page.getByText("Overdue tasks", { exact: true })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Documents by status" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Open exceptions by severity" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Client readiness" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Processing" })).toBeVisible();
    await expect(page.getByText("Average duration", { exact: true })).toBeVisible();
    await expect(page.getByText("P95 duration", { exact: true })).toBeVisible();

    // Reports: seeded snapshot listed with ROI values, detail separates
    // capacity from cash.
    await page.goto("/reports");
    await expect(page.getByRole("heading", { name: "Reports", exact: true })).toBeVisible();
    await expect(page.getByLabel(/Baseline minutes per doc/)).toBeVisible();
    await expect(page.getByText(/2026-03-01/).first()).toBeVisible();
    await expect(page.getByText("1,950.00%").first()).toBeVisible();
    await expect(page.getByText(/0\.62 months/).first()).toBeVisible();
    await expect(page.getByText(/-\$50\.00/).first()).toBeVisible();
    await expect(page.getByText(/\$2,000\.00/).first()).toBeVisible();

    await page
      .getByRole("button", { name: /View snapshot for 2026-03-01/ })
      .first()
      .click();
    const detail = page.getByRole("region", { name: "Snapshot detail" });
    await expect(detail).toBeVisible();
    await expect(detail.getByText("Capacity released (not cash savings)")).toBeVisible();
    await expect(detail.getByText("33.3333 hours")).toBeVisible();
    await expect(detail.getByText("Cash savings", { exact: true }).first()).toBeVisible();
    await expect(detail.getByText("Baseline inputs")).toBeVisible();
    await expect(detail.getByText("Dashboard metrics at snapshot time")).toBeVisible();

    // Audit log: seeded client.created event is listed, filters narrow.
    await page.goto("/audit");
    await expect(page.getByRole("heading", { name: "Audit log", exact: true })).toBeVisible();
    await expect(page.getByText("client.created", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("metric_snapshot.created", { exact: true }).first()).toBeVisible();

    await page.getByLabel("Action", { exact: true }).fill("metric_snapshot.created");
    await expect(page.getByText("metric_snapshot.created", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("client.created", { exact: true })).toHaveCount(0);

    await page.getByLabel("Action", { exact: true }).fill("no-such-action-t-5-4");
    await expect(page.getByText("No audit events match these filters")).toBeVisible();
    await expect(page.getByText("client.created", { exact: true })).toHaveCount(0);

    await page.getByLabel("Action", { exact: true }).fill("");
    await page.getByLabel("Resource type", { exact: true }).fill("client");
    await expect(page.getByText("client.created", { exact: true }).first()).toBeVisible();
  });
});
