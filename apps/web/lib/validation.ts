import { z } from "zod";

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export const loginSchema = z.object({
  email: z
    .string()
    .trim()
    .min(1, "Email is required")
    .max(320, "Email is too long")
    .refine((value) => EMAIL_RE.test(value), "Enter a valid email address"),
  password: z.string().min(1, "Password is required").max(256, "Password is too long"),
});

export type LoginValues = z.infer<typeof loginSchema>;

/** GSTINs are stored upper-case; the backend accepts 15 alphanumeric chars. */
export function normalizeGstin(value: string): string {
  return value.trim().toUpperCase();
}

export const clientFormSchema = z.object({
  legal_name: z.string().trim().min(1, "Legal name is required").max(255, "Legal name is too long"),
  display_name: z.string().trim().max(255, "Display name is too long"),
  gstin: z
    .string()
    .trim()
    .max(15, "GSTIN must be 15 characters")
    .refine(
      (value) => value === "" || /^[0-9A-Z]{15}$/.test(normalizeGstin(value)),
      "GSTIN must be exactly 15 letters or digits",
    ),
  email: z
    .string()
    .trim()
    .max(320, "Email is too long")
    .refine((value) => value === "" || EMAIL_RE.test(value), "Enter a valid email address"),
});

export type ClientFormValues = z.infer<typeof clientFormSchema>;

/** Normalise form values into the API payload (empty optionals are omitted). */
export function clientPayload(values: ClientFormValues): {
  legal_name: string;
  display_name?: string;
  gstin?: string;
  email?: string;
  metadata: Record<string, never>;
} {
  const gstin = normalizeGstin(values.gstin);
  const email = values.email.trim().toLowerCase();
  return {
    legal_name: values.legal_name.trim(),
    display_name: values.display_name.trim() || undefined,
    gstin: gstin || undefined,
    email: email || undefined,
    metadata: {},
  };
}

export const periodFormSchema = z
  .object({
    period_start: z.string().min(1, "Start date is required"),
    period_end: z.string().min(1, "End date is required"),
  })
  .refine((value) => value.period_end >= value.period_start, {
    message: "End date must not be before the start date",
    path: ["period_end"],
  });

export type PeriodFormValues = z.infer<typeof periodFormSchema>;

/** First validation message per field path, for inline form errors. */
export function fieldErrors(error: z.ZodError): Record<string, string> {
  const out: Record<string, string> = {};
  for (const issue of error.issues) {
    const key = issue.path.join(".");
    if (key && !(key in out)) out[key] = issue.message;
  }
  return out;
}

export const ACCEPTED_EXTENSIONS = [
  "pdf",
  "png",
  "jpg",
  "jpeg",
  "gif",
  "docx",
  "xlsx",
  "csv",
  "txt",
] as const;

export const documentUploadSchema = z.object({
  client_id: z.string().min(1, "Select a client"),
  period_id: z.string().optional(),
  document_type: z.string().trim().max(100, "Document type is too long").optional(),
});

export type DocumentUploadValues = z.infer<typeof documentUploadSchema>;

/** Client-side precheck mirroring the server intake rules (advisory only). */
export function validateUploadFile(
  filename: string,
  sizeBytes: number,
  maxBytes: number,
): string | null {
  if (sizeBytes === 0) return "The uploaded file is empty.";
  const extension = filename.split(".").at(-1)?.toLowerCase() ?? "";
  if (!(ACCEPTED_EXTENSIONS as readonly string[]).includes(extension)) {
    return `File type '.${extension}' is not accepted. Supported: ${ACCEPTED_EXTENSIONS.join(", ")}.`;
  }
  if (sizeBytes > maxBytes) {
    return `File exceeds the maximum size of ${maxBytes} bytes.`;
  }
  return null;
}
