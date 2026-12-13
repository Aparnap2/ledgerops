import { readFileSync } from "node:fs";
import { mkdir, readFile, writeFile } from "node:fs/promises";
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

const EVIDENCE_DIR = resolve(process.cwd(), "../../docs/evidence/m4");

async function login(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill(firm.email);
  await page.getByLabel(/password/i).fill(firm.password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/clients$/);
}

// Matches e2e/fixtures/extraction.json: complete reconciling PURCHASE_INVOICE.
const INVOICE_BYTES = Buffer.from(
  "JVBERi0xLjcKMSAwIG9iago8PCAvVHlwZSAvQ2F0YWxvZyAvUGFnZXMgMiAwIFIgPj4KZW5kb2JqCjIgMCBvYmoKPDwgL1R5cGUgL1BhZ2VzIC9LaWRzIFszIDAgUl0gL0NvdW50IDEgPj4KZW5kb2JqCjMgMCBvYmoKPDwgL1R5cGUgL1BhZ2UgL1BhcmVudCAyIDAgUiAvTWVkaWFCb3ggWzAgMCA2MTIgNzkyXSAvQ29udGVudHMgNCAwIFIgL1Jlc291cmNlcyA8PCAvRm9udCA8PCAvRjEgNSAwIFIgPj4gPj4gPj4KZW5kb2JqCjQgMCBvYmoKPDwgL0xlbmd0aCA5MiA+PgpzdHJlYW0KQlQgL0YxIDI0IFRmIDcyIDcyMCBUZCAoSW52b2ljZSBJTlYtMjAwMSkgVGogRVQKQlQgL0YxIDE4IFRmIDcyIDY4MCBUZCAoVG90YWwgMTE4LjAwKSBUaiBFVAplbmRzdHJlYW0KZW5kb2JqCjUgMCBvYmoKPDwgL1R5cGUgL0ZvbnQgL1N1YnR5cGUgL1R5cGUxIC9CYXNlRm9udCAvSGVsdmV0aWNhID4+CmVuZG9iagp4cmVmCjAgNgowMDAwMDAwMDAwIDY1NTM1IGYgCjAwMDAwMDAwMDkgMDAwMDAgbiAKMDAwMDAwMDA1OCAwMDAwMCBuIAowMDAwMDAwMTE1IDAwMDAwIG4gCjAwMDAwMDAyNDEgMDAwMDAgbiAKMDAwMDAwMDM4MiAwMDAwMCBuIAp0cmFpbGVyCjw8IC9TaXplIDYgL1Jvb3QgMSAwIFIgPj4Kc3RhcnR4cmVmCjQ1MgolJUVPRgo=",
  "base64",
);

test.describe("M4 human-reviewed invoice vertical slice", () => {
  test("upload → extraction → correction → approval → export → audit", async ({ page }) => {
    test.setTimeout(240_000);
    await login(page);

    const legalName = `E2E Review Client ${Date.now()}`;
    const created = await page.context().request.post("http://localhost:8000/api/clients", {
      data: { legal_name: legalName },
    });
    expect(created.status()).toBe(201);
    const client = (await created.json()) as { id: string };

    // 1. Upload through the real inbox dialog.
    await page.goto("/documents");
    await page.getByRole("button", { name: "Upload document", exact: true }).click();
    await page
      .getByRole("dialog")
      .getByLabel(/client/i)
      .selectOption({ label: legalName });
    await page.locator("#upload-file").setInputFiles({
      name: "e2e-bill.pdf",
      mimeType: "application/pdf",
      buffer: INVOICE_BYTES,
    });
    await page.getByRole("button", { name: "Upload", exact: true }).click();
    const row = page.getByRole("link", { name: "e2e-bill.pdf", exact: true }).first();
    await expect(row).toBeVisible();
    await mkdir(EVIDENCE_DIR, { recursive: true });
    await page.screenshot({ path: resolve(EVIDENCE_DIR, "01-upload-inbox.png") });

    // Resolve the exact document id created by this upload (never a
    // pre-existing row): poll the documents API filtered by our client.
    let documentId = "";
    await expect
      .poll(
        async () => {
          const res = await page
            .context()
            .request.get(`http://localhost:8000/api/documents?client_id=${client.id}`);
          const body = (await res.json()) as {
            items?: Array<{ id: string; status: string }>;
          };
          const mine = (body.items ?? []).find((d) => d.status === "VALIDATING");
          documentId = mine?.id ?? "";
          return documentId;
        },
        { timeout: 90_000, intervals: [2_000] },
      )
      .toBeTruthy();

    // 2. Review workspace: extracted values with evidence.
    await page.goto(`/documents/${documentId}`);
    await expect(page.getByText("118.00 INR")).toBeVisible();
    await expect(page.getByText("INV-2001")).toBeVisible();
    await expect(page.getByText("PASSED").first()).toBeVisible();
    await page.screenshot({ path: resolve(EVIDENCE_DIR, "02-review-fields.png") });

    // Export is unavailable before approval.
    await expect(page.getByRole("button", { name: /Export CSV/ })).toHaveCount(0);

    // 3. Correct invoice_number; history + revalidation.
    await page.getByLabel(/field/i).selectOption("invoice_number");
    await page.getByLabel(/corrected value/i).fill("INV-CORRECTED-1");
    await page.getByRole("button", { name: "Save correction" }).click();
    await expect(page.getByText("INV-CORRECTED-1").first()).toBeVisible();
    await expect(page.getByText(/invoice_number:/)).toBeVisible();
    await page.screenshot({ path: resolve(EVIDENCE_DIR, "03-correction.png") });

    // 4. Approve as the authorized owner.
    await page.getByRole("button", { name: "Approve", exact: true }).click();
    await expect(page.getByText("APPROVED").first()).toBeVisible();
    await page.screenshot({ path: resolve(EVIDENCE_DIR, "04-approval.png") });

    // 5. Export CSV and verify downloaded bytes against the snapshot.
    await page.getByRole("button", { name: "Export CSV", exact: true }).click();
    const csvLink = page.getByRole("link", { name: /Download CSV export/ });
    await expect(csvLink).toBeVisible();
    const csvDownloadPromise = page.waitForEvent("download");
    await csvLink.click();
    const csvDownload = await csvDownloadPromise;
    const csvPath = await csvDownload.path();
    const csvText = await readFile(csvPath, "utf8");
    expect(csvText).toContain("INV-CORRECTED-1");
    expect(csvText).toContain("118.00");
    await expect(page.getByText(/sha256 [0-9a-f]{64}/)).toBeVisible();

    // 6. Export JSON and verify.
    await page.getByLabel(/format/i).selectOption("JSON");
    await page.getByRole("button", { name: "Export JSON", exact: true }).click();
    const jsonLink = page.getByRole("link", { name: /Download JSON export/ });
    await expect(jsonLink).toBeVisible();
    const jsonDownloadPromise = page.waitForEvent("download");
    await jsonLink.click();
    const jsonDownload = await jsonDownloadPromise;
    const jsonPath = await jsonDownload.path();
    const jsonText = await readFile(jsonPath, "utf8");
    const parsed = JSON.parse(jsonText) as { extraction?: Record<string, unknown> };
    expect(jsonText).toContain("INV-CORRECTED-1");
    expect(parsed.extraction).toBeTruthy();
    await page.screenshot({ path: resolve(EVIDENCE_DIR, "05-export.png") });

    // 7. Audit trail in the workspace shows the whole decision chain.
    await expect(page.getByText(/document\.uploaded/).first()).toBeVisible();
    await expect(page.getByText(/document\.corrected/).first()).toBeVisible();
    await expect(page.getByText(/document\.approve/).first()).toBeVisible();
    await expect(page.getByText(/export\.completed/).first()).toBeVisible();

    // 8. Persist the audit sequence as evidence (synthetic fixture data only).
    const bundleRes = await page
      .context()
      .request.get(`http://localhost:8000/api/documents/${documentId}/review-bundle`);
    const bundle = (await bundleRes.json()) as {
      audit_trail?: unknown[];
      extraction?: { id?: string } | null;
      validation?: { id?: string } | null;
    };
    await writeFile(
      resolve(EVIDENCE_DIR, "audit-event-sequence.json"),
      JSON.stringify(
        {
          document_id: documentId,
          extraction_id: bundle.extraction?.id ?? null,
          validation_run_id: bundle.validation?.id ?? null,
          audit_trail: bundle.audit_trail ?? [],
        },
        null,
        2,
      ),
    );
  });
});
