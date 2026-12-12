# LedgerOps --- Product & Engineering Specification

**Project codename:** LedgerOps\
**Specification version:** 0.1\
**Date:** 10 December 2026\
**Status:** Initial product hypothesis; requires validation with a pilot
accounting firm.

## Product thesis

A multi-client workflow orchestration system for accounting and
bookkeeping firms. It automates document intake, classification,
completeness checks, exception handling, follow-ups, human approvals,
and processing evidence.

This is not intended to replace accounting systems or make autonomous
tax/accounting decisions. It coordinates the operational work around
financial documents.

## Product design principles

1.  Workflow first, AI second.
2.  Deterministic rules for financial validation.
3.  Human approval for consequential accounting actions.
4.  Every operation must be traceable.
5.  Every customer must be isolated from other customers.
6.  Models and OCR providers must be replaceable.
7.  Every workflow must have measurable business outcomes.
8.  Build for one narrow use case, not a generic accounting platform.

------------------------------------------------------------------------

# 1. Product Requirements Document (PRD)

## 1.1 Problem statement

Accounting firms managing multiple SME clients receive financial
documents through fragmented channels. Their teams must identify the
client and accounting period, classify documents, extract information,
detect duplicates and incomplete submissions, request missing
information, assign work, track processing status, verify completed
work, and maintain evidence of decisions.

Accounting software may manage accounting records, while the surrounding
coordination workflow remains fragmented. LedgerOps addresses that
coordination problem.

## 1.2 Target users

  -----------------------------------------------------------------------
  Persona                 Responsibility          Product needs
  ----------------------- ----------------------- -----------------------
  Firm owner              Business accountability Operational visibility
                                                  and ROI

  Operations manager      Workflow management     Assignment, deadlines,
                                                  exceptions

  Senior accountant       Accounting supervision  Review and approval

  Bookkeeper              Document processing     Clear work queue and
                                                  correction tools

  Client coordinator      Document collection     Missing-document
                                                  tracking

  SME client              Document submission     Simple upload and
                                                  status visibility

  System administrator    Platform configuration  Tenant, permissions and
                                                  integrations
  -----------------------------------------------------------------------

## 1.3 Jobs to be done

-   **Firm owner:** When managing multiple client accounts, see which
    accounts are ready, delayed or blocked without manually chasing
    employees.
-   **Operations manager:** Route incoming documents to the correct
    client and employee with clear deadlines and exception states.
-   **Bookkeeper:** See the extracted information, original document and
    validation results together.
-   **Senior accountant:** Review exceptions and approve output without
    relying on undocumented AI decisions.
-   **Client coordinator:** Know exactly what is outstanding and whether
    the client has responded.

## 1.4 Product scope

### MVP --- included

-   Multi-tenant organization management.
-   Client organization management.
-   User roles and permissions.
-   Document upload.
-   Email-based intake through one designated inbox.
-   Document classification.
-   Structured metadata extraction.
-   Client and period routing.
-   Duplicate candidate detection.
-   Deterministic validation.
-   Human review.
-   Exception management.
-   Missing-document tracking.
-   Follow-up management.
-   Task assignment.
-   Workflow history.
-   Audit trail.
-   Operational dashboard.
-   CSV/JSON export.
-   Basic ROI reporting.

### Deferred

-   Direct accounting entries.
-   Automatic GST filing.
-   Autonomous tax treatment.
-   WhatsApp Business integration.
-   Full bank reconciliation.
-   Payment processing.
-   Multi-accounting-system synchronization.
-   Autonomous AI agents with unrestricted tool access.
-   Full client accounting portal.

## 1.5 Functional requirements

  ID       Requirement                                         Priority
  -------- --------------------------------------------------- ----------
  FR-001   Create and configure accounting firms               P0
  FR-002   Create multiple client organizations per firm       P0
  FR-003   Invite users and assign roles                       P0
  FR-004   Upload financial documents                          P0
  FR-005   Receive documents from designated email inbox       P1
  FR-006   Classify supported document types                   P0
  FR-007   Extract structured fields                           P0
  FR-008   Associate documents with client and period          P0
  FR-009   Detect duplicate candidates                         P0
  FR-010   Execute configurable validation rules               P0
  FR-011   Create exception records                            P0
  FR-012   Assign and resolve exceptions                       P0
  FR-013   Track missing documents                             P0
  FR-014   Send approved follow-up reminders                   P1
  FR-015   Require human approval before export                P0
  FR-016   Maintain append-only audit events                   P0
  FR-017   Export approved records                             P0
  FR-018   Measure baseline versus actual processing metrics   P1
  FR-019   Maintain model and rule execution versions          P1
  FR-020   Retry failed processing safely                      P0

## 1.6 Acceptance criteria

The MVP is not complete merely because the dashboard works. It must
demonstrate:

1.  A document can be uploaded and preserved.
2.  Supported document types can be classified.
3.  Extracted fields retain source evidence.
4.  A document cannot silently move to the wrong client.
5.  Validation failures create actionable exceptions.
6.  Duplicate candidates are not automatically deleted or rejected.
7.  A human can correct extracted fields.
8.  Corrections are recorded.
9.  Approval is restricted to authorized users.
10. Approved documents can be exported.
11. Retrying a job does not create duplicate records or events.
12. Operations can be reconstructed from audit history.

------------------------------------------------------------------------

# 2. Domain model and system boundaries

## 2.1 Core domain hierarchy

``` text
Platform
└── Accounting Firm (Tenant)
    ├── Users and Memberships
    └── Client Organizations
        ├── Accounting Periods
        ├── Documents
        │   ├── Document Versions
        │   ├── Extractions
        │   └── Validation Runs
        ├── Tasks
        ├── Exceptions
        ├── Follow-ups
        ├── Checklists
        ├── Approvals
        └── Exports

Cross-cutting:
- Workflow Runs
- Audit Events
- Integrations
- Idempotency Records
- Metric Snapshots
```

## 2.2 Core entity definitions

  Entity             Meaning
  ------------------ --------------------------------------------
  Tenant             Accounting firm using the product
  Membership         User's association with a tenant
  Client             Business whose accounts are managed
  AccountingPeriod   Month or financial period
  Document           Logical financial document
  DocumentVersion    Original or corrected file version
  Extraction         Machine-generated structured information
  ValidationRun      Results from deterministic rules
  Exception          Actionable issue requiring resolution
  Task               Work assigned to an employee
  FollowUp           Request for missing information
  Approval           Authorized human decision
  WorkflowRun        Execution instance for a defined workflow
  AuditEvent         Historical record of an action
  Integration        External system connection
  Export             Approved data package delivered externally
  MetricSnapshot     Measured operational performance

**Modeling rule:** Document, extraction, validation and approval must be
separate records. Do not put the entire lifecycle into one `documents`
JSON column. Separate records support historical reconstruction,
reprocessing and auditability.

------------------------------------------------------------------------

# 3. Database schema

## 3.1 Technology decisions

-   PostgreSQL for transactional data.
-   UUID primary keys.
-   JSONB for flexible extraction payloads and rule configuration.
-   Relational columns for business-critical attributes.
-   UTC timestamps.
-   Tenant-scoped access.
-   Object storage for original files.
-   Database records for metadata and file references.
-   Keep uploaded files outside the web root; use private volume permissions and opaque object keys.
-   Append-only audit events.
-   Alembic migrations for a Python backend.

## 3.2 Initial PostgreSQL DDL

The following is a baseline migration, not a production-complete
security implementation.

``` sql
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TYPE document_status AS ENUM (
  'RECEIVED', 'CLASSIFYING', 'EXTRACTING', 'VALIDATING',
  'REVIEW_REQUIRED', 'APPROVED', 'EXPORTED', 'REJECTED',
  'FAILED', 'ARCHIVED'
);

CREATE TYPE exception_status AS ENUM (
  'OPEN', 'IN_PROGRESS', 'WAITING_FOR_CLIENT',
  'RESOLVED', 'DISMISSED'
);

CREATE TYPE exception_severity AS ENUM (
  'LOW', 'MEDIUM', 'HIGH', 'CRITICAL'
);

CREATE TYPE task_status AS ENUM (
  'TODO', 'IN_PROGRESS', 'BLOCKED', 'DONE', 'CANCELLED'
);

CREATE TABLE tenants (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  name TEXT NOT NULL,
  slug TEXT NOT NULL UNIQUE,
  timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
  currency CHAR(3) NOT NULL DEFAULT 'INR',
  status TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE users (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  email TEXT NOT NULL UNIQUE,
  full_name TEXT NOT NULL,
  auth_subject TEXT UNIQUE,
  is_active BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE memberships (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL REFERENCES tenants(id),
  user_id UUID NOT NULL REFERENCES users(id),
  role TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(tenant_id, user_id)
);

CREATE TABLE clients (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL REFERENCES tenants(id),
  legal_name TEXT NOT NULL,
  display_name TEXT,
  gstin TEXT,
  email TEXT,
  status TEXT NOT NULL DEFAULT 'ACTIVE',
  metadata JSONB NOT NULL DEFAULT '{}',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(tenant_id, id)
);

CREATE TABLE accounting_periods (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL REFERENCES tenants(id),
  client_id UUID NOT NULL,
  period_start DATE NOT NULL,
  period_end DATE NOT NULL,
  status TEXT NOT NULL DEFAULT 'OPEN',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, client_id)
    REFERENCES clients(tenant_id, id),
  CHECK (period_end >= period_start),
  UNIQUE(tenant_id, client_id, period_start, period_end)
);

CREATE TABLE documents (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL REFERENCES tenants(id),
  client_id UUID,
  period_id UUID,
  document_type TEXT,
  status document_status NOT NULL DEFAULT 'RECEIVED',
  original_filename TEXT NOT NULL,
  mime_type TEXT NOT NULL,
  storage_key TEXT NOT NULL,
  sha256 CHAR(64) NOT NULL,
  file_size_bytes BIGINT NOT NULL,
  received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  received_from TEXT,
  source_channel TEXT NOT NULL,
  created_by UUID REFERENCES users(id),
  metadata JSONB NOT NULL DEFAULT '{}',
  FOREIGN KEY (tenant_id, client_id)
    REFERENCES clients(tenant_id, id),
  FOREIGN KEY (period_id)
    REFERENCES accounting_periods(id),
  UNIQUE(tenant_id, id),
  CHECK (file_size_bytes > 0)
);

CREATE INDEX idx_documents_client_status
  ON documents(tenant_id, client_id, status);

CREATE INDEX idx_documents_received
  ON documents(tenant_id, received_at DESC);

CREATE TABLE document_versions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL,
  document_id UUID NOT NULL,
  version_number INTEGER NOT NULL,
  storage_key TEXT NOT NULL,
  sha256 CHAR(64) NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  created_by UUID REFERENCES users(id),
  FOREIGN KEY (tenant_id, document_id)
    REFERENCES documents(tenant_id, id),
  UNIQUE(document_id, version_number)
);

CREATE TABLE extractions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL,
  document_id UUID NOT NULL,
  document_version_id UUID NOT NULL
    REFERENCES document_versions(id),
  provider TEXT NOT NULL,
  model_name TEXT,
  prompt_version TEXT,
  schema_version TEXT NOT NULL,
  extracted_data JSONB NOT NULL,
  confidence_data JSONB NOT NULL DEFAULT '{}',
  processing_status TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, document_id)
    REFERENCES documents(tenant_id, id)
);

CREATE TABLE validation_runs (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL,
  document_id UUID NOT NULL,
  extraction_id UUID NOT NULL REFERENCES extractions(id),
  rule_set_version TEXT NOT NULL,
  result TEXT NOT NULL,
  results JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, document_id)
    REFERENCES documents(tenant_id, id)
);

CREATE TABLE exceptions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL,
  client_id UUID NOT NULL,
  document_id UUID,
  validation_run_id UUID REFERENCES validation_runs(id),
  exception_code TEXT NOT NULL,
  title TEXT NOT NULL,
  description TEXT,
  severity exception_severity NOT NULL,
  status exception_status NOT NULL DEFAULT 'OPEN',
  assigned_to UUID REFERENCES users(id),
  resolution_note TEXT,
  resolved_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, client_id)
    REFERENCES clients(tenant_id, id),
  FOREIGN KEY (tenant_id, document_id)
    REFERENCES documents(tenant_id, id)
);

CREATE TABLE tasks (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL REFERENCES tenants(id),
  client_id UUID NOT NULL,
  document_id UUID,
  exception_id UUID REFERENCES exceptions(id),
  title TEXT NOT NULL,
  description TEXT,
  status task_status NOT NULL DEFAULT 'TODO',
  assigned_to UUID REFERENCES users(id),
  due_at TIMESTAMPTZ,
  completed_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, client_id)
    REFERENCES clients(tenant_id, id),
  FOREIGN KEY (tenant_id, document_id)
    REFERENCES documents(tenant_id, id)
);

CREATE TABLE follow_ups (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL,
  client_id UUID NOT NULL,
  document_id UUID,
  request_type TEXT NOT NULL,
  message TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'DRAFT',
  requested_by UUID REFERENCES users(id),
  sent_at TIMESTAMPTZ,
  response_at TIMESTAMPTZ,
  due_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, client_id)
    REFERENCES clients(tenant_id, id)
);

CREATE TABLE approvals (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL,
  document_id UUID NOT NULL,
  reviewer_id UUID NOT NULL REFERENCES users(id),
  decision TEXT NOT NULL,
  comments TEXT,
  approved_data JSONB,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, document_id)
    REFERENCES documents(tenant_id, id)
);

CREATE TABLE workflow_runs (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL REFERENCES tenants(id),
  client_id UUID,
  workflow_type TEXT NOT NULL,
  status TEXT NOT NULL,
  input_reference JSONB NOT NULL DEFAULT '{}',
  output_reference JSONB NOT NULL DEFAULT '{}',
  started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  completed_at TIMESTAMPTZ,
  error_code TEXT,
  error_message TEXT
);

CREATE TABLE audit_events (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL REFERENCES tenants(id),
  actor_type TEXT NOT NULL,
  actor_id UUID,
  action TEXT NOT NULL,
  resource_type TEXT NOT NULL,
  resource_id UUID NOT NULL,
  before_data JSONB,
  after_data JSONB,
  correlation_id UUID,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_audit_resource
  ON audit_events(tenant_id, resource_type, resource_id, created_at);

CREATE TABLE exports (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL REFERENCES tenants(id),
  document_id UUID NOT NULL,
  export_format TEXT NOT NULL,
  storage_key TEXT,
  status TEXT NOT NULL DEFAULT 'PENDING',
  idempotency_key TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(tenant_id, idempotency_key),
  FOREIGN KEY (tenant_id, document_id)
    REFERENCES documents(tenant_id, id)
);

CREATE TABLE idempotency_records (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL REFERENCES tenants(id),
  idempotency_key TEXT NOT NULL,
  request_hash TEXT NOT NULL,
  response JSONB,
  status TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(tenant_id, idempotency_key)
);
```

## 3.3 Production schema hardening

Before handling customer financial records:

-   Add composite tenant-aware foreign keys to all cross-entity
    references, including memberships, approvals, tasks, workflow runs
    and extraction references.
-   Add PostgreSQL Row-Level Security policies using a
    transaction-scoped tenant context.
-   Add tenant-aware uniqueness to client identifiers and document
    hashes.
-   Prevent updates and deletes to audit records through application
    permissions and database policies.
-   Ensure approvals reference the correct document and tenant.
-   Add indexes for exception status, assigned user, due date and task
    status.
-   Use transactions for state transitions and event insertion.
-   Define retention and archival policies.
-   Never expose object-storage keys as public URLs.
-   Derive tenant identity from authenticated membership, never from a
    browser-supplied `tenant_id`.

------------------------------------------------------------------------

# 4. TypeScript and Python contracts

Database types, API types and AI extraction types should be distinct.

## 4.1 TypeScript domain types

``` typescript
type UUID = string;
type ISODateTime = string;
type ISODate = string;
type CurrencyCode = "INR";

type TenantRole =
  | "OWNER"
  | "ADMIN"
  | "OPERATIONS_MANAGER"
  | "SENIOR_ACCOUNTANT"
  | "BOOKKEEPER"
  | "CLIENT_COORDINATOR"
  | "CLIENT_USER"
  | "AUDITOR";

type DocumentStatus =
  | "RECEIVED"
  | "CLASSIFYING"
  | "EXTRACTING"
  | "VALIDATING"
  | "REVIEW_REQUIRED"
  | "APPROVED"
  | "EXPORTED"
  | "REJECTED"
  | "FAILED"
  | "ARCHIVED";

type DocumentType =
  | "PURCHASE_INVOICE"
  | "SALES_INVOICE"
  | "CREDIT_NOTE"
  | "DEBIT_NOTE"
  | "RECEIPT"
  | "BANK_STATEMENT"
  | "EXPENSE_BILL"
  | "PURCHASE_ORDER"
  | "DELIVERY_NOTE"
  | "OTHER"
  | "UNKNOWN";

type ExceptionCode =
  | "CLIENT_UNRESOLVED"
  | "PERIOD_UNRESOLVED"
  | "LOW_EXTRACTION_CONFIDENCE"
  | "MISSING_REQUIRED_FIELD"
  | "DUPLICATE_SUSPECTED"
  | "SUPPLIER_UNMATCHED"
  | "GSTIN_MISMATCH"
  | "TOTAL_MISMATCH"
  | "INVALID_DATE"
  | "SUPPORTING_DOCUMENT_MISSING"
  | "UNSUPPORTED_DOCUMENT"
  | "PROCESSING_FAILURE";

interface Tenant {
  id: UUID;
  name: string;
  timezone: string;
  currency: CurrencyCode;
}

interface Client {
  id: UUID;
  tenantId: UUID;
  legalName: string;
  gstin?: string;
  status: "ACTIVE" | "INACTIVE";
}

interface AccountingPeriod {
  id: UUID;
  clientId: UUID;
  startDate: ISODate;
  endDate: ISODate;
  status: "OPEN" | "CLOSED";
}

interface Document {
  id: UUID;
  tenantId: UUID;
  clientId?: UUID;
  periodId?: UUID;
  documentType?: DocumentType;
  status: DocumentStatus;
  originalFilename: string;
  sha256: string;
  receivedAt: ISODateTime;
}

interface Money {
  amount: string;
  currency: CurrencyCode;
}

interface InvoiceLine {
  description?: string;
  hsnSac?: string;
  quantity?: string;
  unitPrice?: Money;
  taxableValue?: Money;
  taxRate?: string;
  taxAmount?: Money;
  totalAmount?: Money;
}

interface InvoiceExtraction {
  supplierName?: string;
  supplierGstin?: string;
  buyerName?: string;
  buyerGstin?: string;
  invoiceNumber?: string;
  invoiceDate?: ISODate;
  dueDate?: ISODate;
  currency: CurrencyCode;
  taxableValue?: Money;
  cgst?: Money;
  sgst?: Money;
  igst?: Money;
  totalTax?: Money;
  grandTotal?: Money;
  lines: InvoiceLine[];
}

interface FieldEvidence {
  page: number;
  text?: string;
  boundingBox?: {
    x: number;
    y: number;
    width: number;
    height: number;
  };
  confidence?: number;
}

interface ExtractionField<T> {
  value: T | null;
  evidence: FieldEvidence[];
  confidence?: number;
}

interface Exception {
  id: UUID;
  documentId?: UUID;
  code: ExceptionCode;
  severity: "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";
  status:
    | "OPEN"
    | "IN_PROGRESS"
    | "WAITING_FOR_CLIENT"
    | "RESOLVED"
    | "DISMISSED";
  assignedTo?: UUID;
}

interface Approval {
  id: UUID;
  documentId: UUID;
  reviewerId: UUID;
  decision: "APPROVE" | "REJECT" | "RETURN_FOR_CORRECTION";
  comments?: string;
}

interface AuditEvent {
  id: UUID;
  tenantId: UUID;
  actorType: "USER" | "SYSTEM" | "SERVICE";
  actorId?: UUID;
  action: string;
  resourceType: string;
  resourceId: UUID;
  createdAt: ISODateTime;
}
```

Use decimal strings for money and quantity fields across APIs. Do not
use JavaScript floating-point numbers for financial arithmetic.

## 4.2 Python/Pydantic contracts

``` python
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Optional

from pydantic import BaseModel, Field, ConfigDict


class DocumentType(StrEnum):
    PURCHASE_INVOICE = "PURCHASE_INVOICE"
    SALES_INVOICE = "SALES_INVOICE"
    CREDIT_NOTE = "CREDIT_NOTE"
    DEBIT_NOTE = "DEBIT_NOTE"
    RECEIPT = "RECEIPT"
    BANK_STATEMENT = "BANK_STATEMENT"
    OTHER = "OTHER"
    UNKNOWN = "UNKNOWN"


class Money(BaseModel):
    amount: Decimal
    currency: str = "INR"


class InvoiceLine(BaseModel):
    description: Optional[str] = None
    hsn_sac: Optional[str] = None
    quantity: Optional[Decimal] = None
    unit_price: Optional[Money] = None
    taxable_value: Optional[Money] = None
    tax_rate: Optional[Decimal] = None
    tax_amount: Optional[Money] = None
    total_amount: Optional[Money] = None


class InvoiceExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supplier_name: Optional[str] = None
    supplier_gstin: Optional[str] = None
    buyer_name: Optional[str] = None
    buyer_gstin: Optional[str] = None

    invoice_number: Optional[str] = None
    invoice_date: Optional[date] = None
    due_date: Optional[date] = None

    currency: str = "INR"
    taxable_value: Optional[Money] = None
    cgst: Optional[Money] = None
    sgst: Optional[Money] = None
    igst: Optional[Money] = None
    grand_total: Optional[Money] = None

    lines: list[InvoiceLine] = Field(default_factory=list)


class ValidationIssue(BaseModel):
    code: str
    severity: str
    field: Optional[str] = None
    message: str
    evidence: dict = Field(default_factory=dict)


class ValidationResult(BaseModel):
    passed: bool
    issues: list[ValidationIssue] = Field(default_factory=list)
    ruleset_version: str
```

## 4.3 Extraction design

The LLM returns structured candidate values, not business decisions.
Each extracted field should ideally have:

-   Value.
-   Source page.
-   Source text or bounding box.
-   Confidence.
-   Extraction provider.
-   Schema version.

Represent absent fields as `null`, not guesses.

------------------------------------------------------------------------

# 5. Application architecture

## 5.1 Recommended architecture

Use a modular monolith initially, with asynchronous workers. Do not
start with microservices or a multi-agent architecture. Operational
reliability matters more than distributed-system complexity at this
stage.

``` text
Next.js frontend
  ├── Dashboard
  ├── Document review
  ├── Exceptions
  └── Client portal
        |
FastAPI application
  ├── Authentication
  ├── Authorization
  ├── REST APIs
  ├── Domain services
  └── Workflow orchestration
        |
  ├── AI adapter (OCR, classification, extraction)
  ├── Deterministic rules engine
  └── Background workers
        |
PostgreSQL | Private object storage | Redis/queue | Observability
```

## 5.2 OSS-first technology stack and cost policy

The default implementation must be runnable locally with Docker Compose and
must not require a paid API, managed database, proprietary queue, or hosted
AI provider. Prefer mature open-source components with replaceable adapters.

| Layer | Default choice | Why / fallback |
|---|---|---|
| Web UI | Next.js + TypeScript | Open-source; deploy as a static frontend where possible. A Vite + React SPA is a simpler alternative if server-side rendering is unnecessary. |
| API | Python + FastAPI + Pydantic | Open-source, typed request validation, straightforward async API. |
| Database | PostgreSQL | Core source of truth; run locally or self-host. Do not make the domain model depend on a managed Postgres vendor. |
| Migrations | Alembic | Open-source schema migrations. |
| Background jobs, MVP | PostgreSQL outbox + worker polling | Avoids operating a second stateful service at low volume. Use bounded polling and `SKIP LOCKED`/leases. |
| Background jobs, scale-up | Celery + Valkey or Redis | Add only when job volume or throughput justifies it. Keep PostgreSQL as workflow source of truth. |
| File storage, MVP | Private local filesystem volume | Lowest operational complexity for local development and a controlled pilot; store opaque object keys in PostgreSQL. |
| File storage, scale-up | S3-compatible storage such as self-hosted Garage, or an S3-compatible hosted bucket | Keep storage behind an adapter. Check the selected project's current license and operational status before adoption. |
| Authentication | Auth.js or application-managed sessions with secure cookies | Keep authorization and tenant membership in the application database. Hosted auth is optional, not mandatory. |
| OCR | Tesseract and/or PaddleOCR | OSS/local processing. Benchmark on actual Indian invoices before choosing the default. |
| PDF/document parsing | PyMuPDF and/or OCRmyPDF | Text extraction and OCR preprocessing; validate licenses and deployment requirements. |
| Local LLM inference | Ollama with a suitable permissively licensed model | Optional local inference; model weights have their own licenses and hardware requirements. Do not assume every model is OSI-approved. |
| AI provider integration | Provider adapter interface | Cloud model APIs may be enabled per customer, with explicit cost, privacy and retention controls. Core workflows must still work without them. |
| Rules engine | Plain Python domain services initially | Deterministic, testable, versioned rules; avoid a rules platform until configuration complexity requires one. |
| Observability | Structured JSON logs + OpenTelemetry instrumentation | Start with logs and health checks. Add a self-hosted OpenTelemetry collector/backend when needed. |
| Error tracking | Logs first; GlitchTip or Sentry-compatible integration optional | Avoid a mandatory paid observability dependency. |
| Local environment | Docker Compose | One-command local stack and reproducible onboarding. |
| CI | GitHub Actions or a self-hosted runner | Keep test/build commands portable so CI vendor can be replaced. |

### Cost and OSS guardrails

1. The complete core product must run on a developer laptop using Docker
   Compose, with no external API keys.
2. Cloud AI, hosted OCR, managed Postgres, hosted object storage and email
   delivery are optional adapters. They must be disabled by default.
3. Do not introduce Kubernetes, microservices, a vector database, a workflow
   SaaS, or a paid observability platform for the MVP.
4. Keep a documented license inventory for every dependency and model. Check
   the license of model weights separately from the inference runtime.
5. Track cost per successfully processed document, including retries and
   human review. Set hard monthly provider budgets and per-tenant limits for
   any paid API.
6. Provide a no-AI/manual processing path so a provider outage or exhausted
   quota does not block intake, review, approval or export.
7. Do not put customer financial documents into public demo datasets or
   third-party model services without explicit customer authorization and a
   documented data-processing review.

### Deployment profiles

- **Developer / demo:** Docker Compose, PostgreSQL, local private file volume,
  polling worker, Tesseract/PaddleOCR, and optional Ollama. No recurring
  infrastructure bill beyond the developer's existing hardware and internet.
- **Small pilot:** Same application containers on one controlled host or a
  small VPS; automated encrypted backups to a separate location. A free-tier
  hosted Postgres or object store may be used only after checking current
  quotas, sleep behavior, retention, backup/export options and data location.
- **Production:** Managed or self-hosted PostgreSQL with tested backups,
  durable private object storage, separate worker capacity, monitoring and
  documented recovery objectives. Pay for reliability when the customer
  contract requires it; do not pretend a free tier provides an SLA.

Free-tier offers change frequently and are not architectural guarantees.
Select a host only after checking current regional availability, free quotas,
idle/sleep policies, egress charges, backup limits, data residency and terms.
The application must remain portable if a free service removes or changes its
free plan.

## 5.3 Suggested repository structure

``` text
ledgerops/
├── apps/
│   ├── api/
│   │   ├── main.py
│   │   ├── dependencies.py
│   │   ├── middleware/
│   │   └── routes/
│   ├── worker/
│   │   ├── main.py
│   │   └── jobs/
│   └── web/
│       ├── app/
│       ├── components/
│       ├── features/
│       └── lib/
├── backend/
│   ├── domain/
│   │   ├── documents/
│   │   ├── clients/
│   │   ├── workflows/
│   │   ├── exceptions/
│   │   ├── tasks/
│   │   └── approvals/
│   ├── application/
│   │   ├── use_cases/
│   │   ├── services/
│   │   └── policies/
│   ├── infrastructure/
│   │   ├── database/
│   │   ├── storage/
│   │   ├── queue/
│   │   ├── ai/
│   │   ├── email/
│   │   └── accounting/
│   └── validation/
│       ├── engine.py
│       ├── rules/
│       └── registry.py
├── contracts/
│   ├── extraction/
│   ├── api/
│   └── events/
├── migrations/
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── security/
│   ├── e2e/
│   └── fixtures/
├── infrastructure/
│   ├── docker/
│   └── deployment/
├── docs/
│   ├── PRD.md
│   ├── ARCHITECTURE.md
│   ├── DATA_MODEL.md
│   ├── API_SPEC.md
│   ├── SOP.md
│   ├── SECURITY.md
│   └── TEST_PLAN.md
├── docker-compose.yml
├── pyproject.toml
└── README.md
```

## 5.3 Module responsibilities

  -----------------------------------------------------------------------
  Module                  Owns                    Must not own
  ----------------------- ----------------------- -----------------------
  Documents               File lifecycle and      Accounting decisions
                          versions                

  Extraction              Structured field        Approvals
                          candidates              

  Validation              Rules and validation    LLM inference
                          outcomes                

  Workflow                State transitions and   Financial calculations
                          orchestration           

  Exceptions              Resolution lifecycle    File storage

  Tasks                   Assignment and          Validation rules
                          deadlines               

  Approvals               Human authorization     AI-generated approvals

  Audit                   Historical evidence     Business workflow logic

  Integrations            External adapters       Core business state
  -----------------------------------------------------------------------

------------------------------------------------------------------------

# 6. Workflow engine and state machines

## 6.1 Document processing state machine

``` mermaid
stateDiagram-v2
    [*] --> RECEIVED
    RECEIVED --> CLASSIFYING
    CLASSIFYING --> EXTRACTING
    CLASSIFYING --> REVIEW_REQUIRED
    EXTRACTING --> VALIDATING
    EXTRACTING --> FAILED
    VALIDATING --> REVIEW_REQUIRED
    VALIDATING --> APPROVED
    REVIEW_REQUIRED --> APPROVED
    REVIEW_REQUIRED --> REJECTED
    REVIEW_REQUIRED --> FAILED
    APPROVED --> EXPORTED
    APPROVED --> REVIEW_REQUIRED: Correction requested
    FAILED --> RECEIVED: Authorized retry
    EXPORTED --> ARCHIVED
    REJECTED --> ARCHIVED
```

Constraints:

-   Classification failure must not silently produce a guessed type.
-   Validation success does not equal accounting approval.
-   Only authorized humans can approve.
-   Export is allowed only after approval.
-   An exported document cannot be silently modified.
-   Corrections create a new version or explicitly versioned correction
    record.
-   Failed jobs can be retried safely.

## 6.2 Workflow execution sequence

``` mermaid
flowchart TD
    A[Receive file] --> B[Validate file security]
    B --> C[Store original and calculate hash]
    C --> D[Identify tenant and source]
    D --> E[Resolve client and accounting period]
    E --> F[Classify document]
    F --> G[Extract structured fields]
    G --> H[Validate schema]
    H --> I[Run deterministic rules]
    I --> J{Validation outcome}
    J -->|No material issues| K[Human review]
    J -->|Issues found| L[Create exceptions]
    L --> M[Assign task or request information]
    M --> K
    K --> N{Reviewer decision}
    N -->|Approve| O[Create approved snapshot]
    N -->|Return| P[Correction required]
    N -->|Reject| Q[Rejected]
    P --> G
    O --> R[Generate export]
    R --> S[Record audit and metrics]
```

## 6.3 Exception state machine

Normal path:

`OPEN → IN_PROGRESS → WAITING_FOR_CLIENT → IN_PROGRESS → RESOLVED`

Alternative terminal state:

`OPEN → DISMISSED`

Rules:

-   Every exception has a code.
-   Every exception has a severity.
-   Every exception has an owner or explicit unassigned state.
-   Resolution requires a note or structured reason.
-   Critical exceptions cannot be silently dismissed.
-   Reopening creates a new audit event.
-   Retries must not create duplicate open exceptions for the same
    issue.

## 6.4 Task state machine

`TODO → IN_PROGRESS → BLOCKED → IN_PROGRESS → DONE`

Cancellation is allowed only with a recorded reason.

Tasks can originate from unresolved exceptions, missing client
documents, manager assignment, or scheduled monthly close processes.

## 6.5 Workflow execution reliability

Use:

-   Transactional outbox for publishing important events.
-   Idempotency keys for incoming requests.
-   Bounded retries with exponential backoff.
-   Dead-letter handling for repeatedly failing jobs.
-   Correlation IDs across API, worker and external provider calls.
-   Explicit timeout handling.
-   Worker leases or equivalent protection against concurrent
    processing.
-   Optimistic concurrency or row-level locking for sensitive state
    transitions.

For the first pilot, use a PostgreSQL outbox table and a small worker that
claims jobs safely (for example, with row locking and `SKIP LOCKED`). This
keeps the initial deployment to one stateful service. Add Celery with Valkey
(or Redis) only when measured queue throughput, concurrency or scheduling
needs justify the extra service. If workflows later become long-running and
involve complex timers, signals and compensation, evaluate Temporal; do not
introduce it pre-emptively.

Do not use n8n as the authoritative workflow state machine. It can be useful
for optional integrations, but the application database remains the source of
truth.

------------------------------------------------------------------------

# 7. Standard Operating Procedures (SOPs)

The software should enforce the SOP where possible, but it must not
invent the accounting firm's procedures.

## SOP-001: Document intake

**Objective:** Receive, preserve and correctly associate financial
documents.

  Item               Specification
  ------------------ --------------------------------------
  Trigger            File uploaded or email received
  Owner              System
  Input              PDF, JPEG, PNG or approved file type
  Output             Document record
  SLA                Configurable
  Failure handling   Quarantine and notify administrator

Procedure:

1.  Authenticate the source.
2.  Validate file extension and actual MIME type.
3.  Enforce file-size limits.
4.  Scan for malware.
5.  Calculate SHA-256 hash.
6.  Store the original file.
7.  Create a document record.
8.  Record source channel and sender.
9.  Attempt client resolution.
10. Start the processing workflow.

**Control:** Never overwrite the original uploaded file.

## SOP-002: Client identification

Resolution priority:

1.  Explicit client selected by authenticated uploader.
2.  Client-specific upload link.
3.  Verified client-specific email address.
4.  Buyer GSTIN matched against the firm's client master.
5.  Existing document relationship.
6.  Manual review.

Do not rely exclusively on an LLM's inferred client identity. If two
clients match or evidence conflicts, create `CLIENT_UNRESOLVED`.

## SOP-003: Classification and extraction

1.  Determine document type.
2.  Detect page count and language.
3.  Extract text and page layout.
4.  Run structured extraction.
5.  Validate output against schema.
6.  Attach field-level evidence.
7.  Record model and prompt versions.
8.  Store extraction result.
9.  Create review exceptions for missing or uncertain information.

Initial document types:

-   Purchase invoice.
-   Sales invoice.
-   Credit note.
-   Debit note.
-   Expense bill.
-   Receipt.
-   Bank statement.

Do not claim support for every type until it passes the evaluation
suite.

## SOP-004: Deterministic validation

  -----------------------------------------------------------------------
  Rule                    Validation              Failure result
  ----------------------- ----------------------- -----------------------
  VAL-001                 Required invoice fields Missing field
                          exist                   

  VAL-002                 Invoice date is valid   Invalid date

  VAL-003                 Invoice period is       Period review
                          plausible               

  VAL-004                 GSTIN format is valid   Invalid GSTIN

  VAL-005                 Supplier identity       Supplier exception
                          matches configured      
                          master                  

  VAL-006                 Line totals reconcile   Arithmetic exception
                          with taxable value      

  VAL-007                 Tax components          Tax discrepancy
                          reconcile               

  VAL-008                 Grand total reconciles  Total mismatch

  VAL-009                 Duplicate candidate     Duplicate review
                          exists                  

  VAL-010                 Supporting document     Missing evidence
                          exists when required    
  -----------------------------------------------------------------------

Example calculation:

`Expected Total = Taxable Value + CGST + SGST + IGST + Other Charges - Discounts`

The formula must support document-specific adjustments and configured
rounding tolerances. A mismatch is an exception, not automatic proof of
fraud or tax noncompliance.

## SOP-005: Duplicate detection

Use multiple signals:

-   Exact file hash.
-   Supplier GSTIN.
-   Invoice number.
-   Invoice date.
-   Gross amount.
-   Client ID.

A possible duplicate should be flagged for human review. Never
automatically delete documents merely because hashes or invoice numbers
match. Credit notes, revised invoices and legitimate resubmissions
require contextual handling.

## SOP-006: Exception handling

Every exception must have a unique identifier, exception code, severity,
associated document, assigned owner, creation timestamp, resolution
status and resolution reason.

Bookkeeper procedure:

1.  Open the exception.
2.  Inspect the source document.
3.  Review extracted field and evidence.
4.  Correct or request clarification.
5.  Record the reason.
6.  Rerun affected validation rules.
7.  Submit for approval if required.

## SOP-007: Missing-document follow-up

1.  Identify expected document from the firm's configured checklist.
2.  Compare expected versus received documents.
3.  Generate a draft follow-up.
4.  Have an authorized employee approve the message.
5.  Send through the configured channel.
6.  Record delivery status.
7.  Track response.
8.  Reconcile the new document with the outstanding request.
9.  Close the follow-up.

AI may draft a message. It cannot invent the amount, due date or
required documents.

## SOP-008: Human approval

An authorized reviewer inspects the original document, extracted fields,
field evidence, validation results, open exceptions, previous
corrections, client and accounting period.

Possible decisions:

-   Approve.
-   Reject.
-   Return for correction.

Every decision must be attributable to a human user.

## SOP-009: Export and closure

1.  Confirm document is approved.
2.  Generate immutable approved-data snapshot.
3.  Generate CSV or JSON export.
4.  Record export hash.
5.  Record export status.
6.  Mark document exported only after successful completion.
7.  Record completion time.
8.  Include result in operational reporting.

------------------------------------------------------------------------

# 8. Document checklist templates

Do not hardcode a universal accounting checklist. Make it configurable
per client and workflow.

## Example: Monthly purchase-document checklist

  Requirement            Mandatory      Evidence
  ---------------------- -------------- -------------------
  Purchase invoices      Configurable   Original invoice
  Expense bills          Configurable   Original bill
  Credit notes           Configurable   Credit note
  Purchase orders        Conditional    PO reference
  Delivery notes         Conditional    Delivery document
  Bank statement         Configurable   Statement
  Supporting approvals   Conditional    Approval evidence

## Checklist data model

  Entity                  Purpose
  ----------------------- ------------------------------------------
  ChecklistTemplate       Reusable checklist
  ChecklistTemplateItem   Individual requirement
  ClientChecklist         Checklist instance for client and period
  ChecklistItemStatus     Received, missing, waived or reviewed
  ChecklistEvidence       Documents linked to checklist items

``` typescript
type ChecklistItemStatus =
  | "NOT_REQUESTED"
  | "REQUESTED"
  | "RECEIVED"
  | "UNDER_REVIEW"
  | "ACCEPTED"
  | "REJECTED"
  | "WAIVED";

interface ChecklistTemplateItem {
  id: string;
  name: string;
  documentTypes: string[];
  required: boolean;
  condition?: string;
  sequence: number;
}

interface ClientChecklistItem {
  id: string;
  templateItemId: string;
  clientId: string;
  periodId: string;
  status: ChecklistItemStatus;
  evidenceDocumentIds: string[];
  reviewedBy?: string;
  reviewedAt?: string;
}
```

------------------------------------------------------------------------

# 9. API specification

Use REST initially. Base path: `/api/v1`.

All authenticated business requests must derive tenant context from
authorization.

## 9.1 Endpoint catalogue

  Method   Endpoint                        Purpose
  -------- ------------------------------- --------------------------
  POST     `/clients`                      Create client
  GET      `/clients`                      List clients
  GET      `/clients/{id}`                 Retrieve client
  POST     `/clients/{id}/periods`         Create accounting period
  POST     `/documents/upload`             Upload document
  GET      `/documents`                    Search documents
  GET      `/documents/{id}`               Retrieve document
  GET      `/documents/{id}/versions`      List versions
  POST     `/documents/{id}/reprocess`     Retry processing
  GET      `/documents/{id}/extraction`    Retrieve extraction
  GET      `/documents/{id}/validations`   Retrieve validation runs
  GET      `/exceptions`                   List exceptions
  PATCH    `/exceptions/{id}`              Update exception
  POST     `/exceptions/{id}/resolve`      Resolve exception
  GET      `/tasks`                        List assigned tasks
  POST     `/tasks`                        Create task
  PATCH    `/tasks/{id}`                   Update task
  POST     `/follow-ups`                   Create follow-up
  POST     `/follow-ups/{id}/send`         Send approved follow-up
  POST     `/documents/{id}/approvals`     Submit human decision
  POST     `/documents/{id}/exports`       Create export
  GET      `/dashboard/summary`            Operational KPIs
  GET      `/audit-events`                 Search audit events

## 9.2 Upload request

``` http
POST /api/v1/documents/upload
Authorization: Bearer <token>
Idempotency-Key: upload-unique-key
Content-Type: multipart/form-data

file: invoice.pdf
client_id: 9c5...
period_id: 7f3...
source_channel: WEB_UPLOAD
```

Response:

``` json
{
  "document_id": "2d3...",
  "status": "RECEIVED",
  "processing_status": "QUEUED",
  "created_at": "2026-12-10T10:00:00Z"
}
```

## 9.3 Validation response

``` json
{
  "document_id": "2d3...",
  "validation_run_id": "6a4...",
  "result": "REVIEW_REQUIRED",
  "ruleset_version": "1.0.0",
  "issues": [
    {
      "code": "TOTAL_MISMATCH",
      "severity": "HIGH",
      "field": "grand_total",
      "message": "Extracted values do not reconcile.",
      "evidence": {
        "expected": "1180.00",
        "extracted": "1200.00",
        "difference": "20.00"
      }
    }
  ]
}
```

Illustrative values only; the server calculates them from stored source
values.

## 9.4 API design rules

-   Consistent error envelopes.
-   Pagination for all list endpoints.
-   Request IDs and correlation IDs.
-   Idempotency on state-changing operations.
-   Optimistic concurrency for approval-sensitive records.
-   Explicit validation errors.
-   No public unrestricted file-download endpoint.
-   No raw model output exposed as trusted accounting data.

Example error:

``` json
{
  "error": {
    "code": "APPROVAL_NOT_ALLOWED",
    "message": "User lacks approval permission.",
    "request_id": "req_123",
    "details": {}
  }
}
```

------------------------------------------------------------------------

# 10. AI subsystem specification

## 10.1 AI responsibilities

  -----------------------------------------------------------------------
  Task                    AI allowed?             Deterministic check
  ----------------------- ----------------------- -----------------------
  Document classification Yes                     Supported type

  OCR and extraction      Yes                     Schema and evidence

  Supplier-name           Suggestion              Supplier master
  normalization                                   

  Client identification   Suggestion only         Authoritative mapping

  Duplicate detection     Candidate generation    Similarity and exact
                                                  checks

  Invoice arithmetic      No                      Decimal rules

  GSTIN validation        No                      Format/checksum rules

  Accounting treatment    No autonomous decision  Authorized accountant

  Follow-up drafting      Yes                     Human approval

  Approval                No                      Human identity and
                                                  permissions
  -----------------------------------------------------------------------

## 10.2 Provider abstraction

``` python
from typing import Protocol
from uuid import UUID

class DocumentExtractor(Protocol):

    async def classify(
        self,
        document_id: UUID,
        file_reference: str
    ) -> dict:
        ...

    async def extract(
        self,
        document_id: UUID,
        file_reference: str,
        document_type: str
    ) -> dict:
        ...

class OCRProvider(Protocol):

    async def extract_text(
        self,
        file_reference: str
    ) -> dict:
        ...

class RulesEngine(Protocol):

    async def validate(
        self,
        extracted_data: dict,
        configuration: dict
    ) -> dict:
        ...
```

## 10.3 Extraction pipeline

1.  Retrieve file from private storage.
2.  Extract text and layout.
3.  Determine document type.
4.  Send relevant content to extraction provider.
5.  Require structured output.
6.  Validate schema.
7.  Normalize data.
8.  Preserve original extracted values.
9.  Store field evidence.
10. Run deterministic rules.

For multi-page documents, retain page-level evidence and line-item
boundaries.

## 10.4 AI evaluation dataset

Create a gold-standard dataset with:

-   50 representative invoices.
-   Multiple supplier formats.
-   Different document qualities.
-   Multi-page invoices.
-   Different GST configurations.
-   Missing fields.
-   Duplicate examples.
-   Credit notes.
-   Scanned images.
-   Edge cases.

For every document, maintain human-verified expected values.

  Metric                  Measures
  ----------------------- ----------------------------------
  Field exact match       Correctness of extracted fields
  Date accuracy           Invoice date correctness
  Amount accuracy         Financial value correctness
  GSTIN accuracy          Identifier correctness
  Line-item accuracy      Detail extraction
  Evidence coverage       Traceable source evidence
  False exception rate    Incorrectly generated exceptions
  Missed exception rate   Actual problems not detected

Do not report one aggregate accuracy score as proof of financial
reliability. Evaluate fields individually and weight critical failures
separately.

## 10.5 Learning loop

``` mermaid
flowchart LR
    A[Production execution] --> B[Observe metrics and events]
    B --> C[Evaluate against gold data]
    C --> D[Identify failure patterns]
    D --> E[Adapt prompts, rules or routing]
    E --> F[Regression tests]
    F --> G[Controlled release]
    G --> A
```

Store model version, prompt version, extraction schema version, rule-set
version, correction frequency, exception frequency, human override
reasons, processing latency and cost per document.

A correction becomes a labeled evaluation example only after a qualified
reviewer confirms it. Do not automatically train or change rules based
on every user correction.

------------------------------------------------------------------------

# 11. UI/UX specification

The product should optimize the bookkeeper's daily work, not look like a
generic AI chatbot.

## 11.1 Required screens

1.  **Operations dashboard**
    -   Documents received and processed.
    -   Documents awaiting review.
    -   Open exceptions.
    -   Client-wise outstanding items.
    -   Overdue tasks.
    -   Processing time and workload.
2.  **Document inbox**
    -   Filename.
    -   Client.
    -   Document type.
    -   Received date.
    -   Status.
    -   Assigned employee.
    -   Exception count.
3.  **Document review workspace**
    -   Left: original document viewer.
    -   Right: extracted fields, confidence, evidence and validation.
    -   Actions: approve, correct, reject and escalate.
4.  **Exception management**
    -   Exception code.
    -   Severity.
    -   Client.
    -   Document.
    -   Owner.
    -   Age.
    -   Next action.
5.  **Client period checklist**
    -   Required documents.
    -   Received documents.
    -   Missing items.
    -   Waived items.
    -   Review state.
    -   Follow-up history.

## 11.2 Navigation structure

``` text
Workspace
├── Overview
├── Clients
│   ├── Client Directory
│   ├── Client Profile
│   └── Accounting Periods
├── Operations
│   ├── Document Inbox
│   ├── Exceptions
│   ├── My Tasks
│   ├── Follow-ups
│   └── Approvals
├── Reporting
│   ├── Processing Performance
│   ├── Client Readiness
│   └── ROI Report
└── Settings
    ├── Users & Roles
    ├── Document Types
    ├── Validation Rules
    ├── Checklists
    ├── Integrations
    └── Audit Log
```

## 11.3 UX requirements

-   Keyboard-friendly document review.
-   Search by client, invoice number and supplier.
-   Bulk assignment, but not bulk financial approval.
-   Persistent filters.
-   Visible processing status.
-   Clear retry and failure actions.
-   Document preview without unnecessary downloads.
-   No silent background changes to approved data.
-   Clear distinction between AI suggestions and verified values.

------------------------------------------------------------------------

# 12. Testing strategy

## 12.1 Testing pyramid

  Test level          Target
  ------------------- ---------------------------------------------------
  Unit tests          Validation rules, state transitions, calculations
  Integration tests   Database, queue, storage, provider adapters
  Contract tests      API and extraction schema compatibility
  Workflow tests      End-to-end document lifecycle
  Security tests      Tenant isolation and permissions
  AI evaluation       Extraction and classification quality
  Performance tests   Concurrent processing and queue behavior
  UAT                 Real bookkeeper task completion

## 12.2 Unit test cases

### Document intake

-   Valid PDF accepted.
-   Unsupported extension rejected.
-   MIME mismatch rejected.
-   Empty file rejected.
-   Oversized file rejected.
-   Duplicate upload identified.
-   Malware test file quarantined.

### Classification

-   Purchase invoice classified correctly.
-   Credit note classified correctly.
-   Unknown document sent to review.
-   Ambiguous document does not receive a fabricated type.

### Extraction

-   Missing invoice number represented as null.
-   Invalid date rejected by schema.
-   Invalid currency rejected.
-   Multi-page document preserves page evidence.
-   Malformed LLM response does not corrupt records.

### Validation

-   Correct tax arithmetic passes.
-   Incorrect tax arithmetic creates an exception.
-   GSTIN format check works.
-   Invalid invoice date creates an exception.
-   Duplicate candidates are detected.
-   Missing mandatory fields create exceptions.
-   Rounding tolerance behaves as configured.

### Approvals

-   Authorized reviewer can approve.
-   Bookkeeper without permission cannot approve.
-   Rejected documents cannot be exported.
-   Already approved documents cannot be silently changed.
-   Every approval creates an audit event.

## 12.3 Integration tests

  -----------------------------------------------------------------------
  Test                                Expected result
  ----------------------------------- -----------------------------------
  Upload to object storage            File and metadata persist

  Upload then database failure        No orphaned business record

  Worker crashes mid-extraction       Safe retry

  Duplicate queue delivery            No duplicate processing outcome

  OCR provider timeout                Retry or explicit failure

  Model returns invalid JSON          Extraction rejected

  Database transaction rolls back     No partial state transition

  Export service unavailable          Document remains approved, not
                                      falsely exported

  Email response arrives twice        Follow-up not closed twice
  -----------------------------------------------------------------------

## 12.4 Security tests

1.  Tenant A cannot retrieve Tenant B's document.
2.  Tenant A cannot change Tenant B's client ID.
3.  A client user cannot view another client.
4.  A bookkeeper cannot grant themselves administrator privileges.
5.  A user cannot approve without authorization.
6.  An expired session cannot download a file.
7.  Direct object-storage URLs cannot bypass authorization.
8.  SQL injection payloads do not bypass filtering.
9.  Prompt injection inside uploaded PDFs cannot trigger external tool
    execution.
10. Audit records cannot be altered by ordinary users.
11. Sensitive information is not exposed in application logs.
12. Cross-tenant search queries return no foreign records.

## 12.5 End-to-end test

``` gherkin
Feature: Invoice processing

Scenario: Process and approve a valid invoice

Given an authenticated bookkeeper
And an active client organization
And an open accounting period
When the bookkeeper uploads a valid invoice
Then a document record is created
And the original file is preserved
And the invoice is classified
And structured fields are extracted
And deterministic validation is executed
And the document is presented for review
When an authorized reviewer approves the document
Then an approval record is created
And an audit event is recorded
When the document is exported
Then an export record is created
And the document status becomes EXPORTED
```

## 12.6 Proposed pilot quality gates

These are proposed release thresholds, not industry benchmarks:

  Metric                                               Proposed target
  ----------------------------------------------- --------------------
  Successful ingestion of supported valid files                   ≥99%
  Required-field extraction exact match                           ≥95%
  Critical monetary-field exact match                             ≥98%
  Client-routing precision                                        ≥99%
  Duplicate detection precision                                   ≥95%
  Audit event coverage for critical transitions                   100%
  Unauthorized cross-tenant access                  0 successful cases
  Unapproved export                                            0 cases

Extraction scores do not authorize automatic accounting entries. For
monetary fields, also measure material error rates and amount-weighted
errors rather than only percentage accuracy.

------------------------------------------------------------------------

# 13. Security, governance and operational controls

## 13.1 Access-control matrix

  --------------------------------------------------------------------------------------
  Action       Owner      Admin      Manager        Senior       Bookkeeper   Client
                                                    Accountant                
  ------------ ---------- ---------- -------------- ------------ ------------ ----------
  Manage firm  Yes        Yes        No             No           No           No

  Manage users Yes        Yes        No             No           No           No

  Manage       Yes        Yes        Yes            Limited      No           Own
  clients                                                                     profile

  Upload       Yes        Yes        Yes            Yes          Yes          Own client
  documents                                                                   

  Review       Yes        Yes        Yes            Yes          Assigned     No
  documents                                                                   

  Resolve      Yes        Yes        Yes            Yes          Assigned     No
  exceptions                                                                  

  Approve      Yes        Yes        Configurable   Yes          No           No
  documents                                                                   

  Export       Yes        Yes        Yes            Yes          No           No
  documents                                                                   

  View audit   Yes        Yes        Limited        Limited      No           No
  log                                                                         
  --------------------------------------------------------------------------------------

Production permissions should be more granular than this matrix.

## 13.2 Threat model

  -----------------------------------------------------------------------
  Threat                              Mitigation
  ----------------------------------- -----------------------------------
  Cross-tenant data leakage           RLS, tenant-aware queries and
                                      authorization tests

  Malicious PDF                       Malware scanning and sandboxed
                                      processing

  Prompt injection                    Treat document text as untrusted;
                                      no unrestricted tools

  Credential exposure                 Secrets manager and scoped
                                      credentials

  Unauthorized approvals              Server-side authorization and
                                      immutable approval records

  Data tampering                      Hashes, version records and
                                      append-only audit

  Provider data leakage               Data minimization and contractual
                                      provider controls

  Account takeover                    Strong authentication and session
                                      management

  Queue replay                        Idempotency and event deduplication

  Storage exposure                    Private buckets and short-lived
                                      authorized downloads
  -----------------------------------------------------------------------

## 13.3 Governance requirements

Every important operation should answer:

-   Who initiated it?
-   Which tenant did it belong to?
-   Which document did it affect?
-   Which model and ruleset were used?
-   What information was available?
-   What changed?
-   Who approved the result?
-   When did the action happen?
-   Can the action be reversed or contained?

Provide tenant-level access controls, model registry, prompt version
registry, validation rule versioning, kill switch for automated
processing, integration revocation, provider outage handling, incident
log and data deletion workflow.

Do not claim legal or regulatory certification merely because these
controls exist. Determine applicable contractual, privacy and security
requirements with the pilot customer.

------------------------------------------------------------------------

# 14. ROI and measurement specification

## 14.1 Baseline measurement

Before activation, measure the existing process over a representative
sample.

For each document, capture manual processing start and end time,
follow-up time, rework time, exception count and final completion time.

Avoid comparing one unusually easy week with one unusually difficult
week. Use matched document types and comparable periods where possible.

## 14.2 Core metrics

  Metric                Formula
  --------------------- --------------------------------------------
  Processing time       Total handling minutes / documents
  Time saved            Baseline time − pilot time
  Routing accuracy      Correctly routed / routed documents
  Extraction accuracy   Correct critical fields / evaluated fields
  Exception rate        Documents with exceptions / documents
  Rework rate           Documents requiring correction / documents
  Follow-up burden      Follow-up minutes / period
  Throughput            Completed documents / operating day
  SLA adherence         Completed within SLA / eligible documents
  Cost per document     Total processing cost / documents

## 14.3 ROI calculations

`Time Released = N × (Tb − Tp) / 60`

Where: - `N` = comparable monthly document volume. - `Tb` = baseline
handling minutes. - `Tp` = pilot handling minutes.

`Monthly Benefit = Redeployed Labor Value + Avoided Rework Cost − Recurring Software Cost`

`ROI = (Monthly Benefit / Recurring Software Cost) × 100`

For payback, include initial implementation cost separately.

Hours released are not automatically cash savings. Report capacity
released, avoided overtime and actual cash savings separately.

## 14.4 Pilot success criteria

Proposed acceptance framework:

-   At least 100 representative documents processed.
-   At least two client organizations included.
-   At least two real workflow users.
-   At least 30% reduction in measured manual handling time for the
    scoped process.
-   No increase in material processing errors.
-   No unauthorized approvals or exports.
-   All critical transitions auditable.
-   Customer agrees that the new SOP is operationally usable.

If the pilot fails the ROI target, investigate why before proposing a
larger contract.

------------------------------------------------------------------------

# 15. Deployment and DevOps

## 15.1 Environments

Maintain separate local development, automated testing, staging and
production environments. Do not use production financial records in
local development by default.

## 15.2 Initial infrastructure

  Component   MVP default                         Scale-up option
  ----------- ----------------------------------- ----------------------------------
  Frontend    Static Next.js/React build          Managed hosting or self-hosted
  Backend     Dockerized FastAPI                  Separate API/worker containers
  Database    PostgreSQL                          Managed or dedicated PostgreSQL
  Queue       PostgreSQL outbox + polling worker  Valkey/Redis-backed Celery
  Files       Private local volume                S3-compatible private storage
  Secrets     Environment file for local only     Host secret manager / Vault
  Logs        Structured application logs         Centralized log aggregation
  Errors      Logs + health checks                 GlitchTip / compatible service
  Traces      OpenTelemetry instrumentation        Self-hosted or managed backend

## 15.3 Production requirements

-   Automated database backups.
-   Restore tests.
-   Database migration rollback strategy.
-   Queue monitoring.
-   Worker health checks.
-   Dead-letter queue visibility.
-   Storage lifecycle policies.
-   Rate limiting.
-   Request-size limits.
-   Secret rotation.
-   Dependency scanning.
-   Container scanning.
-   CI/CD tests before deployment.
-   Rollback procedure.

For a pilot, define a reasonable recovery target with the customer
rather than promising enterprise-grade uptime before the infrastructure
is proven.

------------------------------------------------------------------------

# 16. Implementation roadmap

Build in dependency order. Do not build every feature simultaneously.

  -----------------------------------------------------------------------
  Milestone               Scope                   Deliverable
  ----------------------- ----------------------- -----------------------
  M0 --- Foundation       Repository, development Secure multi-tenant
                          environment, database,  application
                          migrations, auth,       
                          tenant isolation,       
                          roles, clients          

  M1 --- Document         Upload API, private     Reliable document
  infrastructure          storage, hashing,       intake
                          deduplication,          
                          versioning, queue,      
                          audit events            

  M2 --- AI processing    OCR adapter,            Structured document
                          classification,         records
                          extraction, Pydantic    
                          validation, field       
                          evidence, evaluation    
                          dataset                 

  M3 --- Validation and   Rules engine, duplicate Actionable exception
  exceptions              detection, exception    management
                          creation/resolution,    
                          assignment              

  M4 --- Human operations Review workspace,       Human-in-the-loop
                          approval, tasks,        workflow
                          follow-ups, checklists  

  M5 --- Reporting and    Dashboard, client       Customer-facing
  export                  readiness, metrics,     operational product
                          CSV/JSON export, ROI    

  M6 --- Pilot readiness  Security tests, UAT,    Controlled customer
                          regression tests,       pilot
                          backup/recovery, SOPs,  
                          pilot deployment        
  -----------------------------------------------------------------------

### Suggested time allocation

For one experienced full-stack technical founder:

  Milestone     Estimated effort
  ----------- ------------------
  M0                   2--3 days
  M1                   2--3 days
  M2                   3--5 days
  M3                   2--3 days
  M4                   3--4 days
  M5                   2--3 days
  M6                   2--4 days

Approximately 16--25 focused engineering days, excluding customer
discovery, external integration delays and significant workflow changes.
This is a planning estimate, not a guaranteed launch date.

------------------------------------------------------------------------

# 17. Definition of Done

A feature is not complete when the happy path works. Every feature must
pass this checklist:

-   [ ] Business requirement documented.
-   [ ] Input and output contracts defined.
-   [ ] Database migration reviewed.
-   [ ] Tenant isolation enforced.
-   [ ] Authorization checked server-side.
-   [ ] Success path tested.
-   [ ] Failure paths tested.
-   [ ] Idempotency and retries considered.
-   [ ] Audit events implemented.
-   [ ] Logs and metrics implemented.
-   [ ] API documentation updated.
-   [ ] Automated tests passing.
-   [ ] User-facing error messages added.
-   [ ] Relevant SOP updated.
-   [ ] Acceptance criteria demonstrated.

------------------------------------------------------------------------

# 18. What not to build yet

  -----------------------------------------------------------------------
  Feature                             Why defer
  ----------------------------------- -----------------------------------
  Multi-agent orchestration           No demonstrated need

  Autonomous bookkeeping              Financial and operational risk

  Automatic GST compliance decisions  Requires domain-specific validation

  Tally and Zoho both at launch       Doubles integration work

  WhatsApp automation                 Additional channel and consent
                                      complexity

  Custom OCR model                    No proven advantage yet

  AI-generated accounting entries     Requires stronger validation and
                                      controls

  General-purpose workflow builder    Too much product complexity

  Enterprise analytics suite          No customer requirement yet
  -----------------------------------------------------------------------

The first version should prove:

**Can we reduce the human coordination and document-processing burden of
a real accounting firm's monthly workflow without compromising
correctness or control?**

------------------------------------------------------------------------

# 19. Additional artifacts required before production

  Document                Purpose
  ----------------------- ----------------------------------
  `PRD.md`                Product requirements
  `BRD.md`                Customer business requirements
  `ARCHITECTURE.md`       Architecture decisions
  `DATA_MODEL.md`         Entities and relationships
  `ERD.md`                Entity relationship diagram
  `API_SPEC.md`           API contracts
  `STATE_MACHINES.md`     State transition definitions
  `SOP.md`                Operating procedures
  `VALIDATION_RULES.md`   Rule catalogue
  `RBAC_MATRIX.md`        Access permissions
  `SECURITY.md`           Threat model and controls
  `AI_EVALUATION.md`      Dataset and evaluation protocol
  `TEST_PLAN.md`          Unit, integration and E2E tests
  `RUNBOOK.md`            Operational recovery procedures
  `DEPLOYMENT.md`         Infrastructure and release
  `PILOT_PLAN.md`         Customer pilot execution
  `ROI_MODEL.md`          Baseline and outcome calculation
  `CHANGELOG.md`          Version history
  `DECISIONS.md`          Architecture decision records

## 19.1 Architecture decision records

  ADR       Decision
  --------- ----------------------------------------------------------
  ADR-001   Modular monolith rather than microservices
  ADR-002   PostgreSQL as source of truth
  ADR-003   Private object storage
  ADR-004   AI extraction separated from validation
  ADR-005   Human authorization required for approval
  ADR-006   Tenant isolation enforced at database and service layers
  ADR-007   Asynchronous processing
  ADR-008   Provider-independent AI adapters
  ADR-009   Append-only audit events
  ADR-010   Accounting integration deferred

------------------------------------------------------------------------

# 20. Domain validation: what engineering can and cannot decide

The architecture can be built before deep accounting expertise is
acquired. But the firm's actual operating rules must be validated with a
pilot firm.

### Can be engineered now

-   Tenant architecture.
-   Document ingestion.
-   Extraction infrastructure.
-   State machines.
-   Exception management.
-   Human review.
-   Auditability.
-   Testing infrastructure.
-   Metrics.

### Requires pilot-firm evidence

1.  Which documents are expected from each client.
2.  Which accounting periods and deadlines apply.
3.  Which validation rules the firm follows.
4.  Which exceptions are material.
5.  Who has approval authority.
6.  Which cases require escalation to a CA.
7.  What constitutes a completed bookkeeping task.
8.  How the firm measures employee time and rework.

These are configuration and SOP discovery questions, not things an LLM
should invent.

A technical founder can own architecture, workflow engine, reliability,
integrations and evaluation. Domain-specific rules should come from
documented SOPs and qualified customer reviewers.

------------------------------------------------------------------------

# 21. First production-grade vertical slice

Do not attempt all seven milestones at once.

Start with one end-to-end scenario:

## Purchase invoice intake → extraction → validation → human approval

1.  Create one accounting firm.
2.  Create two client organizations.
3.  Upload a purchase invoice.
4.  Preserve the original file.
5.  Classify and extract invoice fields.
6.  Resolve the client.
7.  Run arithmetic and required-field validation.
8.  Create exceptions when necessary.
9.  Allow a bookkeeper to correct fields.
10. Require a senior accountant to approve.
11. Generate a structured export.
12. Record the complete audit history.

This tests multi-tenancy, file processing, AI reliability, deterministic
validation, workflow orchestration, human-in-the-loop controls,
auditability and operational usability.

Once it works reliably, add missing-document follow-ups and monthly
client checklists.

## Final execution order

1.  Validate the workflow with three accounting firms.
2.  Obtain one actual SOP and sanitized representative documents.
3.  Finalize document types and validation rules.
4.  Implement M0 and M1.
5.  Build the first vertical slice.
6.  Run the gold-standard evaluation set.
7.  Conduct a supervised demonstration.
8.  Secure a paid pilot.
9.  Measure baseline versus actual outcomes.
10. Expand only where customer evidence supports it.

## Accounting integration decision

Keep the first vertical slice accounting-system-independent, with
CSV/JSON export. Add the accounting-system integration selected by the
actual pilot customer later.

This avoids prematurely committing to TallyPrime, Zoho Books or another
system before customer evidence establishes the right integration.

------------------------------------------------------------------------

## Core product thesis

We are not trying to prove that we can build an AI agent. We are trying
to prove that we can own a business workflow end to end, make it
reliable, and improve its economics.

That is the stronger product and founder-validation story.
