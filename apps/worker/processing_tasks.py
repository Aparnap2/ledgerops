"""Classification + extraction worker task (T-2.3): second pipeline hop.

``classify_and_extract`` claims a QUEUED processing run under a fenced
claim (per-execution token + monotonic generation + 60s lease renewed by a
heartbeat thread; takeover only after lease expiry or owner release, and
every persist/finish/ledger path re-checks token+generation in its own
transaction), classifies the
stored bytes through the configured provider, and then either:

* persists the classification row and parks the document in
  REVIEW_REQUIRED (unsupported type including UNKNOWN, or confidence below
  0.80 — never guess a type, never write the low-confidence value), or
* sets ``document_type``, moves the document to EXTRACTING, and persists
  the extraction row moving it to VALIDATING, each insert/transition pair
  committed by ``transition_document`` in one transaction.

Deterministic provider-output failures (``ProviderOutputError`` /
``ValidationError``) mark the run and document FAILED and return normally —
a Celery retry would reproduce the same malformed output forever. Transient
transient ``ProviderError`` propagates after the claim is released (fenced)
so the Celery retry takes over at the next generation with backoff and
eventually dead-letters (terminally marking run+document FAILED); the async
flow is status-aware, so a retry resumes from CLASSIFYING/EXTRACTING instead
of re-driving an illegal transition. A takeover-stale execution acks as
``{"stale_claim": True}`` without committing anything.

The sync wrapper marks the run RUNNING/FINISHED through the owner engine
(RLS-bypassing, like the outbox relay); the document work runs on a local
async engine created and disposed per call — async engines are loop-bound,
so the shared process engine must never be reused here (same pattern as
``integration_tasks._ingest``). ``asyncio.run`` cannot be called from a
thread with a running loop (eager relay inside async tests), so the flow
executes via ``asyncio.run`` on a fresh thread.
"""

import asyncio
import json
import threading
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import structlog
from celery.exceptions import SoftTimeLimitExceeded
from contracts.extraction.models import SCHEMA_VERSION, DocumentType, EvidencedInvoiceExtraction
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from apps.worker.celery_app import app
from backend.application.services.document_transitions import transition_document
from backend.application.services.exceptions import run_validation
from backend.domain.documents.classification import apply_classification
from backend.domain.workflows.state_machine import DocumentStatus, TransitionContext
from backend.infrastructure.ai import factory
from backend.infrastructure.ai.protocols import (
    ClassificationResult,
    DocumentExtractor,
    ExtractionOutput,
    ProviderConfigError,
    ProviderError,
    ProviderOutputError,
)
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.session import set_tenant_context
from backend.infrastructure.errors import AppError
from backend.infrastructure.observability import record_provider_cost_usd
from backend.infrastructure.storage import create_storage
from backend.infrastructure.storage.base import StorageBackend

logger = structlog.get_logger(__name__)

_SYSTEM_ACTOR = TransitionContext(actor_id=None, actor_type="SYSTEM", role=None)
_DOCUMENT_COLUMNS = (
    "document_type, mime_type, original_filename, storage_key, sha256, status, client_id"
)
_MAX_ERROR_CHARS = 500

# Run-claim fencing (migration 0025), mirroring the integration-claim pattern
# in ``integration_tasks``: a fresh random token per execution plus a
# monotonic generation and a short lease renewed by a heartbeat thread.
# Takeover is possible only after the lease expires (a killed worker stops
# heartbeating) or after the owner releases the claim on its way out with a
# transient failure (so the Celery retry can take over immediately at the
# next generation). Every persist/finish path presents token+generation, so
# a stale worker fenced out by a takeover cannot commit afterwards.
RUN_CLAIM_TTL_SECONDS = 60
RUN_CLAIM_HEARTBEAT_SECONDS = 15.0
RUN_CLAIM_WAIT_SECONDS = 75.0  # > TTL: duplicates wait, then take over or see terminal
_RUN_CLAIM_POLL_SECONDS = 0.25


class StaleClaimError(RuntimeError):
    """This execution no longer owns the run claim (fenced out by a takeover)."""


@dataclass(frozen=True)
class RunClaimHandle:
    token: str
    generation: int


def _owner_engine() -> Engine:
    return create_engine(get_settings().database_url_sync)


def _mark_run_running(
    engine: Engine,
    *,
    document_id: str,
    run_id: str,
    retries: int = 0,
    wait_seconds: float = RUN_CLAIM_WAIT_SECONDS,
) -> tuple[uuid.UUID, uuid.UUID, RunClaimHandle] | dict[str, Any]:
    """Claim a processing run with fencing (owner engine, no RLS).

    Returns ``(tenant_id, document_version_id, handle)`` when this execution
    owns the run, or a skip-marker dict when the run is missing, already
    terminal, or still owned by a live execution after the wait budget.
    ``retries`` no longer grants takeover by itself: a retry takes over an
    expired lease (or one the previous execution released on transient
    failure) via a generation CAS, so two concurrent redeliveries can never
    both own the run. A duplicate delivery arriving while the owner is live
    polls until the run turns terminal or the lease expires.
    """
    _ = retries  # expiry/release govern takeover now; see module notes above
    token = uuid.uuid4().hex
    deadline = time.monotonic() + max(wait_seconds, 0.0)
    while True:
        with engine.begin() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT tenant_id, document_version_id, status, claim_generation, "
                        "(claim_expires_at IS NULL OR claim_expires_at < now()) AS expired "
                        "FROM processing_runs WHERE id = :run AND document_id = :doc"
                    ),
                    {"run": run_id, "doc": document_id},
                )
                .mappings()
                .first()
            )
            if row is None:
                logger.warning(
                    "document.classify_extract.run_missing",
                    document_id=document_id,
                    run_id=run_id,
                )
                return {"missing": True}
            status = str(row["status"])
            if status in ("SUCCEEDED", "FAILED", "SUPERSEDED"):
                logger.info(
                    "document.classify_extract.run_already_finished",
                    document_id=document_id,
                    run_id=run_id,
                    run_status=status,
                )
                return {"already_finished": True, "status": status}
            if status == "QUEUED":
                claimed = (
                    conn.execute(
                        text(
                            "UPDATE processing_runs SET status = 'RUNNING', "
                            "started_at = COALESCE(started_at, now()), updated_at = now(), "
                            "claim_token = :token, "
                            "claim_generation = claim_generation + 1, "
                            "claim_expires_at = now() + make_interval(secs => :ttl) "
                            "WHERE id = :run AND document_id = :doc AND status = 'QUEUED' "
                            "RETURNING tenant_id, document_version_id, claim_generation"
                        ),
                        {
                            "run": run_id,
                            "doc": document_id,
                            "token": token,
                            "ttl": RUN_CLAIM_TTL_SECONDS,
                        },
                    )
                    .mappings()
                    .first()
                )
                if claimed is not None:
                    return (
                        uuid.UUID(str(claimed["tenant_id"])),
                        uuid.UUID(str(claimed["document_version_id"])),
                        RunClaimHandle(token=token, generation=int(claimed["claim_generation"])),
                    )
                # Lost the CAS race; loop to observe the winner / expiry.
            elif bool(row["expired"]):
                taken = (
                    conn.execute(
                        text(
                            "UPDATE processing_runs SET status = 'RUNNING', updated_at = now(), "
                            "claim_token = :token, "
                            "claim_generation = claim_generation + 1, "
                            "claim_expires_at = now() + make_interval(secs => :ttl) "
                            "WHERE id = :run AND document_id = :doc AND status = 'RUNNING' "
                            "AND claim_generation = :gen "
                            "AND (claim_expires_at IS NULL OR claim_expires_at < now()) "
                            "RETURNING tenant_id, document_version_id, claim_generation"
                        ),
                        {
                            "run": run_id,
                            "doc": document_id,
                            "token": token,
                            "gen": int(row["claim_generation"]),
                            "ttl": RUN_CLAIM_TTL_SECONDS,
                        },
                    )
                    .mappings()
                    .first()
                )
                if taken is not None:
                    logger.warning(
                        "document.classify_extract.run_claim_taken_over",
                        document_id=document_id,
                        run_id=run_id,
                        generation=int(taken["claim_generation"]),
                    )
                    return (
                        uuid.UUID(str(taken["tenant_id"])),
                        uuid.UUID(str(taken["document_version_id"])),
                        RunClaimHandle(token=token, generation=int(taken["claim_generation"])),
                    )
                # Another delivery took over first; loop to re-observe.
        if time.monotonic() >= deadline:
            logger.info(
                "document.classify_extract.run_already_running",
                document_id=document_id,
                run_id=run_id,
            )
            return {"already_running": True}
        time.sleep(_RUN_CLAIM_POLL_SECONDS)


def _heartbeat_run_claim(engine: Engine, *, run_id: str, handle: RunClaimHandle) -> bool:
    """Renew the claim lease; False when this execution has been fenced out."""
    with engine.begin() as conn:
        updated = conn.execute(
            text(
                "UPDATE processing_runs "
                "SET claim_expires_at = now() + make_interval(secs => :ttl), updated_at = now() "
                "WHERE id = :run AND claim_token = :token AND claim_generation = :gen "
                "AND status = 'RUNNING' RETURNING id"
            ),
            {
                "run": run_id,
                "token": handle.token,
                "gen": handle.generation,
                "ttl": RUN_CLAIM_TTL_SECONDS,
            },
        ).first()
    return updated is not None


def _release_run_claim(engine: Engine, *, run_id: str, handle: RunClaimHandle) -> None:
    """Backdate the lease (fenced) so the Celery retry can take over at once."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE processing_runs SET claim_expires_at = now() - interval '1 second' "
                "WHERE id = :run AND claim_token = :token AND claim_generation = :gen "
                "AND status = 'RUNNING'"
            ),
            {"run": run_id, "token": handle.token, "gen": handle.generation},
        )


def _finish_run(
    engine: Engine,
    *,
    run_id: str,
    status: str,
    handle: RunClaimHandle | None = None,
    error_type: str | None = None,
    error_message: str | None = None,
) -> bool:
    """Fenced run completion: only the claiming execution may finish the run.

    Returns False (and logs) when this execution has been fenced out by a
    takeover, so a stale worker cannot overwrite the owner's terminal state.
    """
    with engine.begin() as conn:
        if handle is None:
            conn.execute(
                text(
                    "UPDATE processing_runs SET status = :status, finished_at = now(), "
                    "updated_at = now(), error_type = :error_type, "
                    "error_message = :error_message WHERE id = :run"
                ),
                {
                    "status": status,
                    "error_type": error_type,
                    "error_message": error_message,
                    "run": run_id,
                },
            )
            return True
        updated = conn.execute(
            text(
                "UPDATE processing_runs SET status = :status, finished_at = now(), "
                "updated_at = now(), error_type = :error_type, "
                "error_message = :error_message "
                "WHERE id = :run AND claim_token = :token AND claim_generation = :gen "
                "AND status = 'RUNNING' RETURNING id"
            ),
            {
                "status": status,
                "error_type": error_type,
                "error_message": error_message,
                "run": run_id,
                "token": handle.token,
                "gen": handle.generation,
            },
        ).first()
    if updated is None:
        logger.warning(
            "document.classify_extract.stale_finish_skipped",
            run_id=run_id,
            generation=handle.generation,
        )
        return False
    return True


def _mark_run_and_document_failed(
    engine: Engine,
    *,
    tenant_id: uuid.UUID,
    document_id: str,
    run_id: str,
    error_type: str,
    error_message: str,
    handle: RunClaimHandle | None = None,
) -> None:
    """Terminal failure marking on retry exhaustion (owner engine, one txn).

    Marks the run FAILED, moves the document to FAILED when it is in a
    pre-terminal processing status, and writes the matching audit row in
    the same transaction. Direct SQL (not the async transition service)
    because this runs in the sync Celery wrapper.
    """
    with engine.begin() as conn:
        if handle is not None:
            fenced = conn.execute(
                text(
                    "UPDATE processing_runs SET status = 'FAILED', finished_at = now(), "
                    "updated_at = now(), error_type = :error_type, "
                    "error_message = :error_message "
                    "WHERE id = :run AND claim_token = :token AND claim_generation = :gen "
                    "AND status = 'RUNNING' RETURNING id"
                ),
                {
                    "error_type": error_type[:_MAX_ERROR_CHARS],
                    "error_message": error_message[:_MAX_ERROR_CHARS],
                    "run": run_id,
                    "token": handle.token,
                    "gen": handle.generation,
                },
            ).first()
            if fenced is None:
                logger.warning(
                    "document.classify_extract.stale_terminal_marking_skipped",
                    run_id=run_id,
                    generation=handle.generation,
                )
                return
        else:
            conn.execute(
                text(
                    "UPDATE processing_runs SET status = 'FAILED', finished_at = now(), "
                    "updated_at = now(), error_type = :error_type, "
                    "error_message = :error_message WHERE id = :run"
                ),
                {
                    "error_type": error_type[:_MAX_ERROR_CHARS],
                    "error_message": error_message[:_MAX_ERROR_CHARS],
                    "run": run_id,
                },
            )
        before = (
            conn.execute(
                text("SELECT status FROM documents WHERE tenant_id = :t AND id = :doc"),
                {"t": str(tenant_id), "doc": document_id},
            )
            .mappings()
            .first()
        )
        if before is None:
            return
        before_status = str(before["status"])
        updated = conn.execute(
            text(
                "UPDATE documents SET status = 'FAILED', updated_at = now() "
                "WHERE tenant_id = :t AND id = :doc "
                "AND status IN ('CLASSIFYING', 'EXTRACTING', 'VALIDATING')"
            ),
            {"t": str(tenant_id), "doc": document_id},
        )
        if updated.rowcount:
            conn.execute(
                text(
                    "INSERT INTO audit_events "
                    "(tenant_id, actor_type, actor_id, action, resource_type, resource_id, "
                    " before_data, after_data) "
                    "VALUES (:t, 'SYSTEM', NULL, 'document.status_changed', 'document', "
                    " :doc, CAST(:before AS jsonb), CAST(:after AS jsonb))"
                ),
                {
                    "t": str(tenant_id),
                    "doc": document_id,
                    "before": json.dumps({"status": before_status}),
                    "after": json.dumps(
                        {
                            "status": "FAILED",
                            "error_type": error_type[:_MAX_ERROR_CHARS],
                            "error_message": error_message[:_MAX_ERROR_CHARS],
                        }
                    ),
                },
            )


def _record_provider_calls(
    engine: Engine,
    *,
    tenant_id: uuid.UUID,
    run_id: str,
    stats: list[dict[str, Any]],
    handle: RunClaimHandle | None = None,
) -> None:
    """Best-effort provider-call ledger inserts; failures never mask flow.

    Fenced: when a handle is given the inserts run only while this execution
    still owns the run (current token+generation), and each row records the
    claim generation. The (run, operation, generation) unique constraint is
    the database-level backstop against duplicate rows per execution.
    """
    if not stats:
        return
    try:
        with engine.begin() as conn:
            if handle is not None:
                current = conn.execute(
                    text(
                        "SELECT 1 FROM processing_runs WHERE id = :run AND tenant_id = :t "
                        "AND claim_token = :token AND claim_generation = :gen "
                        "AND status = 'RUNNING'"
                    ),
                    {
                        "run": run_id,
                        "t": str(tenant_id),
                        "token": handle.token,
                        "gen": handle.generation,
                    },
                ).first()
                if current is None:
                    logger.warning(
                        "document.provider_calls_stale_skipped",
                        run_id=run_id,
                        generation=handle.generation,
                    )
                    return
            for entry in stats:
                cost = entry.get("cost_usd")
                attempts = entry.get("attempts")
                conn.execute(
                    text(
                        "INSERT INTO provider_calls "
                        "(tenant_id, run_id, operation, provider, requested_model, "
                        " served_model, prompt_version, schema_version, tokens_in, "
                        " tokens_out, cost_usd, latency_ms, attempts, claim_generation, "
                        " status, error_type) "
                        "VALUES (:t, :run, :operation, :provider, :requested, :served, "
                        " :prompt, :schema, :tokens_in, :tokens_out, :cost_usd, "
                        " :latency_ms, :attempts, :claim_generation, "
                        " :status, :error_type)"
                    ),
                    {
                        "t": str(tenant_id),
                        "run": run_id,
                        "operation": str(entry.get("operation") or "CLASSIFY"),
                        "provider": str(entry.get("provider") or "unknown"),
                        "requested": entry.get("requested_model") or None,
                        "served": entry.get("served_model") or None,
                        "prompt": entry.get("prompt_version") or None,
                        "schema": entry.get("schema_version") or None,
                        "tokens_in": entry.get("tokens_in"),
                        "tokens_out": entry.get("tokens_out"),
                        "cost_usd": str(cost) if isinstance(cost, Decimal) else cost,
                        "latency_ms": entry.get("latency_ms"),
                        "attempts": int(attempts) if attempts else 1,
                        "claim_generation": handle.generation if handle is not None else 0,
                        "status": str(entry.get("status") or "SUCCEEDED"),
                        "error_type": (
                            str(entry.get("error_type"))[:_MAX_ERROR_CHARS]
                            if entry.get("error_type")
                            else None
                        ),
                    },
                )
        # Ops counter (T-6.3): feed provider spend to Prometheus only after
        # the ledger transaction committed. Best-effort per entry -- the
        # metric inc itself can never mask the ledger/flow outcome.
        for entry in stats:
            try:
                record_provider_cost_usd(entry.get("cost_usd"))
            except Exception:  # metric inc is best-effort by design
                logger.warning(
                    "document.provider_cost_metric_failed",
                    run_id=run_id,
                    exc_info=True,
                )
    except Exception:  # ledger is best-effort by design
        logger.warning(
            "document.provider_calls_record_failed",
            run_id=run_id,
            exc_info=True,
        )


def _confidence_data(extraction: EvidencedInvoiceExtraction) -> dict[str, str]:
    """``{field: str(confidence)}`` for evidenced fields carrying a confidence."""
    data: dict[str, str] = {}
    for field_name in EvidencedInvoiceExtraction.model_fields:
        evidence = getattr(extraction, field_name, None)
        confidence = getattr(evidence, "confidence", None)
        if isinstance(confidence, Decimal):
            data[field_name] = str(confidence)
    return data


async def _check_claim_in_session(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    run_id: uuid.UUID,
    handle: RunClaimHandle | None,
) -> None:
    """Fence check inside the caller's transaction (same txn as the persist).

    Raises StaleClaimError when a takeover has fenced this execution out, so
    the surrounding rollback discards every write of the stale execution.
    """
    if handle is None:
        return
    row = (
        await session.execute(
            text(
                "SELECT 1 FROM processing_runs WHERE tenant_id = :t AND id = :run "
                "AND claim_token = :token AND claim_generation = :gen AND status = 'RUNNING'"
            ),
            {
                "t": str(tenant_id),
                "run": str(run_id),
                "token": handle.token,
                "gen": handle.generation,
            },
        )
    ).first()
    if row is None:
        raise StaleClaimError(f"run {run_id} claim generation {handle.generation} fenced out")


async def _load_document(
    factory: async_sessionmaker[AsyncSession], *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> dict[str, Any]:
    async with factory() as session:
        await set_tenant_context(session, tenant_id)
        row = (
            (
                await session.execute(
                    text(
                        f"SELECT {_DOCUMENT_COLUMNS} FROM documents "  # noqa: S608
                        "WHERE tenant_id = :t AND id = :d"
                    ),
                    {"t": str(tenant_id), "d": str(document_id)},
                )
            )
            .mappings()
            .first()
        )
        document = dict(row) if row is not None else None
        await session.commit()
    if document is None:
        raise AppError("NOT_FOUND", "Document not found.", status_code=404)
    return document


async def _transition(
    factory: async_sessionmaker[AsyncSession],
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    target: DocumentStatus,
    run_id: uuid.UUID | None = None,
    handle: RunClaimHandle | None = None,
) -> dict[str, Any]:
    async with factory() as session:
        await set_tenant_context(session, tenant_id)
        try:
            if run_id is not None:
                await _check_claim_in_session(
                    session, tenant_id=tenant_id, run_id=run_id, handle=handle
                )
            return await transition_document(
                session,
                tenant_id=tenant_id,
                actor=_SYSTEM_ACTOR,
                document_id=document_id,
                target=target,
            )
        except BaseException:
            await session.rollback()
            raise


async def _apply_classification(
    factory: async_sessionmaker[AsyncSession],
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    run_id: uuid.UUID,
    classification: ClassificationResult,
    current_status: str,
    handle: RunClaimHandle | None = None,
) -> str:
    """Persist the classification row with its type update/transition.

    ``CLASSIFIED`` sets ``document_type`` and, from CLASSIFYING, transitions
    to EXTRACTING in the same transaction as the classification insert.
    ``REVIEW_REQUIRED``/``UNSUPPORTED`` transition to REVIEW_REQUIRED
    without setting ``document_type``. ``transition_document`` commits; the
    EXTRACTING resume path (type not yet set) commits directly.
    """
    async with factory() as session:
        await set_tenant_context(session, tenant_id)
        try:
            await _check_claim_in_session(
                session, tenant_id=tenant_id, run_id=run_id, handle=handle
            )
            outcome = await apply_classification(
                session,
                tenant_id=tenant_id,
                document_id=document_id,
                run_id=run_id,
                result=classification,
            )
            if outcome == "CLASSIFIED":
                await session.execute(
                    text(
                        "UPDATE documents SET document_type = :dtype, updated_at = now() "
                        "WHERE tenant_id = :t AND id = :d"
                    ),
                    {
                        "dtype": classification.document_type.value,
                        "t": str(tenant_id),
                        "d": str(document_id),
                    },
                )
                if current_status == "CLASSIFYING":
                    await transition_document(
                        session,
                        tenant_id=tenant_id,
                        actor=_SYSTEM_ACTOR,
                        document_id=document_id,
                        target=DocumentStatus.EXTRACTING,
                    )
                else:
                    await session.commit()
            else:
                await transition_document(
                    session,
                    tenant_id=tenant_id,
                    actor=_SYSTEM_ACTOR,
                    document_id=document_id,
                    target=DocumentStatus.REVIEW_REQUIRED,
                )
        except BaseException:
            await session.rollback()
            raise
    return outcome


async def _persist_extraction(
    factory: async_sessionmaker[AsyncSession],
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    document_version_id: uuid.UUID,
    run_id: uuid.UUID,
    output: ExtractionOutput,
    handle: RunClaimHandle | None = None,
) -> uuid.UUID:
    """Insert the extraction row; the VALIDATING transition commits both."""
    async with factory() as session:
        await set_tenant_context(session, tenant_id)
        try:
            await _check_claim_in_session(
                session, tenant_id=tenant_id, run_id=run_id, handle=handle
            )
            extraction_id = (
                await session.execute(
                    text(
                        "INSERT INTO extractions "
                        "(tenant_id, document_id, document_version_id, run_id, provider, "
                        " model_name, prompt_version, schema_version, extracted_data, "
                        " confidence_data, processing_status, cost_usd, latency_ms, "
                        " ocr_parser, ocr_parser_version, ocr_backend, ocr_output_sha256) "
                        "VALUES (:t, :doc, :ver, :run, :provider, :model, :prompt, "
                        " :schema, CAST(:extracted AS jsonb), "
                        " CAST(:confidence AS jsonb), 'SUCCEEDED', :cost_usd, :latency_ms, "
                        " :ocr_parser, :ocr_parser_version, :ocr_backend, :ocr_output_sha256) "
                        "RETURNING id"
                    ),
                    {
                        "t": str(tenant_id),
                        "doc": str(document_id),
                        "ver": str(document_version_id),
                        "run": str(run_id),
                        "provider": output.metadata.provider,
                        "model": output.metadata.model_name,
                        "prompt": output.metadata.prompt_version,
                        "schema": output.metadata.schema_version,
                        "extracted": json.dumps(output.extraction.model_dump(mode="json")),
                        "confidence": json.dumps(_confidence_data(output.extraction)),
                        "cost_usd": str(output.cost_usd) if output.cost_usd is not None else None,
                        "latency_ms": output.latency_ms,
                        "ocr_parser": output.metadata.ocr_parser,
                        "ocr_parser_version": output.metadata.ocr_parser_version,
                        "ocr_backend": output.metadata.ocr_backend,
                        "ocr_output_sha256": output.metadata.ocr_output_sha256,
                    },
                )
            ).scalar_one()
            await transition_document(
                session,
                tenant_id=tenant_id,
                actor=_SYSTEM_ACTOR,
                document_id=document_id,
                target=DocumentStatus.VALIDATING,
            )
        except BaseException:
            await session.rollback()
            raise
    return uuid.UUID(str(extraction_id))


async def _transition_to_failed(
    factory: async_sessionmaker[AsyncSession],
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    run_id: uuid.UUID | None = None,
    handle: RunClaimHandle | None = None,
) -> None:
    """Best-effort FAILED transition; an illegal edge is logged, not raised."""
    async with factory() as session:
        await set_tenant_context(session, tenant_id)
        try:
            if run_id is not None:
                await _check_claim_in_session(
                    session, tenant_id=tenant_id, run_id=run_id, handle=handle
                )
            await transition_document(
                session,
                tenant_id=tenant_id,
                actor=_SYSTEM_ACTOR,
                document_id=document_id,
                target=DocumentStatus.FAILED,
            )
        except AppError as exc:
            await session.rollback()
            logger.warning(
                "document.classify_extract.failed_transition_skipped",
                document_id=str(document_id),
                error_code=exc.code,
                detail=str(exc),
            )


async def _load_extraction_id_for_run(
    factory: async_sessionmaker[AsyncSession], *, tenant_id: uuid.UUID, run_id: uuid.UUID
) -> uuid.UUID | None:
    """The extraction persisted for this run, when one exists."""
    async with factory() as session:
        await set_tenant_context(session, tenant_id)
        row = (
            (
                await session.execute(
                    text(
                        "SELECT id FROM extractions WHERE tenant_id = :t AND run_id = :run "
                        "ORDER BY created_at DESC LIMIT 1"
                    ),
                    {"t": str(tenant_id), "run": str(run_id)},
                )
            )
            .mappings()
            .first()
        )
        await session.commit()
    return uuid.UUID(str(row["id"])) if row is not None else None


async def _fail_extraction_and_document(
    factory: async_sessionmaker[AsyncSession],
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    extraction_id: uuid.UUID,
    run_id: uuid.UUID | None = None,
    handle: RunClaimHandle | None = None,
) -> None:
    """Mark the extraction FAILED and transition the document, one txn.

    The extraction update precedes the transition call in the same session;
    ``transition_document`` commits both together.
    """
    async with factory() as session:
        await set_tenant_context(session, tenant_id)
        try:
            if run_id is not None:
                await _check_claim_in_session(
                    session, tenant_id=tenant_id, run_id=run_id, handle=handle
                )
            await session.execute(
                text(
                    "UPDATE extractions SET processing_status = 'FAILED' "
                    "WHERE tenant_id = :t AND id = :e"
                ),
                {"t": str(tenant_id), "e": str(extraction_id)},
            )
            await transition_document(
                session,
                tenant_id=tenant_id,
                actor=_SYSTEM_ACTOR,
                document_id=document_id,
                target=DocumentStatus.FAILED,
            )
        except AppError as exc:
            await session.rollback()
            logger.warning(
                "document.classify_extract.failed_transition_skipped",
                document_id=str(document_id),
                extraction_id=str(extraction_id),
                error_code=exc.code,
                detail=str(exc),
            )
        except BaseException:
            await session.rollback()
            raise


async def _validate_extraction(
    factory: async_sessionmaker[AsyncSession],
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    run_id: uuid.UUID,
    extraction_id: uuid.UUID,
    stats: list[dict[str, Any]],
    handle: RunClaimHandle | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run deterministic validation; AppError/ValidationError is terminal.

    Other exceptions propagate (Celery retries; the resume path re-enters
    here from VALIDATING/REVIEW_REQUIRED).
    """
    try:
        async with factory() as session:
            await set_tenant_context(session, tenant_id)
            try:
                await _check_claim_in_session(
                    session, tenant_id=tenant_id, run_id=run_id, handle=handle
                )
                validation_result = await run_validation(
                    session,
                    tenant_id=tenant_id,
                    document_id=document_id,
                    extraction_id=extraction_id,
                )
            except BaseException:
                await session.rollback()
                raise
    except (AppError, ValidationError) as exc:
        if cancel_event is not None and cancel_event.is_set():
            raise StaleClaimError("execution cancelled by timeout") from None
        await _fail_extraction_and_document(
            factory,
            tenant_id=tenant_id,
            document_id=document_id,
            extraction_id=extraction_id,
            run_id=run_id,
            handle=handle,
        )
        logger.warning(
            "document.classify_extract.validation_failed",
            document_id=str(document_id),
            run_id=str(run_id),
            extraction_id=str(extraction_id),
            error_type=type(exc).__name__,
            error_message=str(exc)[:_MAX_ERROR_CHARS],
        )
        return {
            "failed": True,
            "error_type": type(exc).__name__,
            "error_message": str(exc)[:_MAX_ERROR_CHARS],
        }
    except Exception as exc:
        # Carry the provider-call stats out on the exception for the ledger.
        with suppress(Exception):
            exc.provider_call_stats = list(stats)  # type: ignore[attr-defined]
        raise
    logger.info(
        "document.classify_extract.validated",
        document_id=str(document_id),
        run_id=str(run_id),
        extraction_id=str(extraction_id),
        validation_passed=validation_result.passed,
        issue_count=len(validation_result.issues),
    )
    return {
        "processed": True,
        "extraction_id": str(extraction_id),
        "validation_passed": validation_result.passed,
        "issue_count": len(validation_result.issues),
    }


async def _classify_and_extract_async(
    settings: Settings,
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    run_id: uuid.UUID,
    document_version_id: uuid.UUID,
    storage: StorageBackend,
    extractor: DocumentExtractor,
    handle: RunClaimHandle | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    engine = create_async_engine(settings.database_url)
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    stats: list[dict[str, Any]] = []
    provider_name = settings.ai_provider.strip().lower()
    requested_model = settings.model_name or None

    def _error_stats(operation: str, exc: BaseException) -> dict[str, Any]:
        return {
            "operation": operation,
            "provider": provider_name,
            "requested_model": requested_model,
            "served_model": getattr(exc, "served_model", None),
            "prompt_version": "openrouter-v1" if provider_name == "openrouter" else None,
            "schema_version": SCHEMA_VERSION,
            "tokens_in": getattr(exc, "tokens_in", None),
            "tokens_out": getattr(exc, "tokens_out", None),
            "cost_usd": getattr(exc, "cost_usd", None),
            "latency_ms": getattr(exc, "latency_ms", None),
            "attempts": getattr(exc, "attempts", None) or 1,
            "status": "FAILED",
            "error_type": type(exc).__name__,
        }

    def _raise_if_cancelled() -> None:
        # Cooperative cancellation (timeout): checked between provider calls
        # and before every persist, so a call that finished after the deadline
        # is ledgered but never persisted by this execution.
        if cancel_event is not None and cancel_event.is_set():
            raise StaleClaimError("execution cancelled by timeout")

    def _attach_stats(exc: BaseException) -> None:
        with suppress(Exception):
            exc.provider_call_stats = list(stats)  # type: ignore[attr-defined]

    try:
        try:
            _raise_if_cancelled()
            document = await _load_document(factory, tenant_id=tenant_id, document_id=document_id)
            status = str(document["status"])
            if status == "FAILED":
                return (
                    {
                        "failed": True,
                        "error_type": "DocumentFailed",
                        "error_message": "document is FAILED",
                    },
                    stats,
                )
            if status in ("VALIDATING", "REVIEW_REQUIRED"):
                # Resume: never re-classify or re-extract, and never blanket-
                # succeed. Without an extraction this is the classification
                # park (REVIEW_REQUIRED); with one, (re)run validation.
                extraction_id = await _load_extraction_id_for_run(
                    factory, tenant_id=tenant_id, run_id=run_id
                )
                if extraction_id is None:
                    if status == "REVIEW_REQUIRED":
                        return ({"review_required": True}, stats)
                    return (
                        {
                            "failed": True,
                            "error_type": "ProviderOutputError",
                            "error_message": "document is VALIDATING without an extraction",
                        },
                        stats,
                    )
                result = await _validate_extraction(
                    factory,
                    tenant_id=tenant_id,
                    document_id=document_id,
                    run_id=run_id,
                    extraction_id=extraction_id,
                    stats=stats,
                    handle=handle,
                    cancel_event=cancel_event,
                )
                return (result, stats)
            if status not in ("RECEIVED", "CLASSIFYING", "EXTRACTING"):
                logger.info(
                    "document.classify_extract.skipped",
                    document_id=str(document_id),
                    run_id=str(run_id),
                    status=status,
                )
                return ({"skipped": True, "status": status}, stats)
            if status == "RECEIVED":
                await _transition(
                    factory,
                    tenant_id=tenant_id,
                    document_id=document_id,
                    target=DocumentStatus.CLASSIFYING,
                    run_id=run_id,
                    handle=handle,
                )
                status = "CLASSIFYING"

            content = await storage.get_bytes(str(document["storage_key"]))

            document_type: DocumentType | None = None
            if status == "EXTRACTING" and document.get("document_type"):
                try:
                    document_type = DocumentType(str(document["document_type"]))
                except ValueError:
                    document_type = None
            if document_type is None:
                try:
                    classification = extractor.classify(
                        filename=str(document["original_filename"]),
                        mime_type=str(document["mime_type"]),
                        content=content,
                    )
                except ProviderError as exc:
                    stats.append(_error_stats("CLASSIFY", exc))
                    _attach_stats(exc)
                    raise
                stats.append(
                    {
                        "operation": "CLASSIFY",
                        "provider": provider_name,
                        "requested_model": requested_model,
                        "served_model": classification.served_model,
                        "prompt_version": "openrouter-v1"
                        if provider_name == "openrouter"
                        else None,
                        "schema_version": SCHEMA_VERSION,
                        "tokens_in": classification.tokens_in,
                        "tokens_out": classification.tokens_out,
                        "cost_usd": classification.cost_usd,
                        "latency_ms": classification.latency_ms,
                        "attempts": classification.attempts or 1,
                        "status": "SUCCEEDED",
                        "error_type": None,
                    }
                )
                _raise_if_cancelled()
                outcome = await _apply_classification(
                    factory,
                    tenant_id=tenant_id,
                    document_id=document_id,
                    run_id=run_id,
                    classification=classification,
                    current_status=status,
                    handle=handle,
                )
                if outcome != "CLASSIFIED":
                    logger.info(
                        "document.classify_extract.review_required",
                        document_id=str(document_id),
                        run_id=str(run_id),
                        classified_type=classification.document_type.value,
                        confidence=str(classification.confidence),
                        outcome=outcome,
                    )
                    return ({"review_required": True, "outcome": outcome}, stats)
                document_type = classification.document_type
                status = "EXTRACTING"

            try:
                output = extractor.extract(
                    document_type=document_type,
                    filename=str(document["original_filename"]),
                    content=content,
                )
            except ProviderError as exc:
                entry = _error_stats("EXTRACT", exc)
                entry["provider"] = provider_name
                stats.append(entry)
                _attach_stats(exc)
                raise
            stats.append(
                {
                    "operation": "EXTRACT",
                    "provider": output.metadata.provider or provider_name,
                    "requested_model": output.metadata.model_name or requested_model,
                    "served_model": output.served_model,
                    "prompt_version": output.metadata.prompt_version,
                    "schema_version": output.metadata.schema_version,
                    "tokens_in": output.tokens_in,
                    "tokens_out": output.tokens_out,
                    "cost_usd": output.cost_usd,
                    "latency_ms": output.latency_ms,
                    "attempts": output.attempts or 1,
                    "status": "SUCCEEDED",
                    "error_type": None,
                }
            )
            _raise_if_cancelled()
            extraction_id = await _persist_extraction(
                factory,
                tenant_id=tenant_id,
                document_id=document_id,
                document_version_id=document_version_id,
                run_id=run_id,
                output=output,
                handle=handle,
            )
            logger.info(
                "document.classify_extract.extracted",
                document_id=str(document_id),
                run_id=str(run_id),
                extraction_id=str(extraction_id),
                document_type=document_type.value,
                confidence=str(output.confidence),
            )
            # T-3.4: deterministic validation in the same async flow. The
            # document is VALIDATING (committed by _persist_extraction);
            # AppError/ValidationError takes the terminal FAILED path
            # (extraction marked FAILED too), other errors propagate for
            # Celery retry/resume. Issues are handled inside run_validation.
            validation_outcome = await _validate_extraction(
                factory,
                tenant_id=tenant_id,
                document_id=document_id,
                run_id=run_id,
                extraction_id=extraction_id,
                stats=stats,
                handle=handle,
                cancel_event=cancel_event,
            )
            return (validation_outcome, stats)
        except (ProviderConfigError, ProviderOutputError, ValidationError) as exc:
            # Cancelled while the provider call was in flight: propagate the
            # cancellation (stats ride along via the outer handler) and let
            # the retry own the outcome -- a cancelled execution must not
            # mutate document state.
            try:
                _raise_if_cancelled()
            except StaleClaimError as stale:
                # Sibling except handlers do not run for exceptions raised
                # inside this handler, so attach the ledger stats here.
                _attach_stats(stale)
                raise
            await _transition_to_failed(
                factory, tenant_id=tenant_id, document_id=document_id, run_id=run_id, handle=handle
            )
            logger.warning(
                "document.classify_extract.provider_output_failed",
                document_id=str(document_id),
                run_id=str(run_id),
                error_type=type(exc).__name__,
                error_message=str(exc)[:_MAX_ERROR_CHARS],
            )
            return (
                {
                    "failed": True,
                    "error_type": type(exc).__name__,
                    "error_message": str(exc)[:_MAX_ERROR_CHARS],
                },
                stats,
            )
        except BaseException as exc:
            _attach_stats(exc)
            raise
    finally:
        await engine.dispose()


def _run_async_flow(
    settings: Settings,
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    run_id: uuid.UUID,
    document_version_id: uuid.UUID,
    storage: StorageBackend,
    extractor: DocumentExtractor,
    handle: RunClaimHandle | None = None,
    cancel_event: threading.Event | None = None,
    timeout_seconds: float | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Run the async flow via ``asyncio.run`` on a fresh thread.

    A Celery worker thread has no running loop, but eager execution inside
    an async test (relay -> intake -> classify) does: ``asyncio.run`` there
    raises, so the flow gets its own thread exactly like a real worker.
    Returns ``(result, provider_call_stats)``; on failure the stats ride on
    the raised exception as ``provider_call_stats``.

    Thread lifecycle is explicit (Gate V re-review): this call does not
    return or raise until the pipeline thread has terminated. ``timeout_seconds``
    is a deadline measured on the calling thread: on expiry (or on any
    interruption such as Celery's soft time limit landing here) the cancel
    event is set and the caller waits for confirmed termination before
    propagating, so the claim owner can never release the run lease while
    provider work is still executing. A provider call already in flight
    cannot be interrupted mid-request; it is bounded by the provider timeout
    and the flow checks the cancel event before its next persist fence, so
    the call's spend is accounted in the ledger but its result is discarded.
    If the thread outlives even the hard task limit, the process is killed
    with the thread inside it and the lease simply expires for takeover.
    """
    cancel = cancel_event if cancel_event is not None else threading.Event()
    outcome: dict[str, Any] = {}
    stats: list[dict[str, Any]] = []
    errors: list[Exception] = []

    def _runner() -> None:
        try:
            result, flow_stats = asyncio.run(
                _classify_and_extract_async(
                    settings,
                    tenant_id=tenant_id,
                    document_id=document_id,
                    run_id=run_id,
                    document_version_id=document_version_id,
                    storage=storage,
                    extractor=extractor,
                    handle=handle,
                    cancel_event=cancel,
                )
            )
            outcome.update(result)
            stats.extend(flow_stats)
        except Exception as exc:
            carried = getattr(exc, "provider_call_stats", None)
            if isinstance(carried, list):
                stats.extend(carried)
            errors.append(exc)

    thread = threading.Thread(target=_runner, name="ledgerops-classify-extract")
    thread.start()
    deadline = time.monotonic() + timeout_seconds if timeout_seconds is not None else None
    try:
        while thread.is_alive():
            thread.join(timeout=0.25)
            if deadline is not None and time.monotonic() >= deadline and not cancel.is_set():
                cancel.set()
                raise SoftTimeLimitExceeded()
    except BaseException as exc:
        # Interruption (deadline above or Celery soft limit in this thread):
        # cancel cooperatively, then wait for confirmed termination before
        # any claim release / retry can happen upstream.
        cancel.set()
        thread.join()
        if errors:
            with suppress(Exception):
                exc.provider_call_stats = list(stats)  # type: ignore[attr-defined]
        raise
    if errors:
        error = errors[0]
        with suppress(Exception):
            error.provider_call_stats = list(stats)  # type: ignore[attr-defined]
        raise error
    return outcome, stats


@app.task(name="ledgerops.documents.classify_and_extract", bind=True)
def classify_and_extract(
    self: Any, *, document_id: str, run_id: str, tenant_id: str | None = None
) -> dict[str, Any]:
    """Classify one document and persist its extraction, if confident."""
    _ = tenant_id  # tenant derivation for DLQ/headers; authoritative id is on the run row
    settings = get_settings()
    engine = _owner_engine()
    retries = int(getattr(getattr(self, "request", None), "retries", 0) or 0)
    max_retries = int(getattr(self, "max_retries", 3) or 0)
    extractor: DocumentExtractor | Any = None
    claimed_tenant: uuid.UUID | None = None
    handle: RunClaimHandle | None = None
    heartbeat_stop = threading.Event()
    heartbeat_thread: threading.Thread | None = None
    try:
        # Ops kill switch (T-6.3): checked BEFORE claiming the run, so a
        # paused delivery claims nothing and loses nothing -- the run
        # stays QUEUED and proceeds on redelivery once unpaused. Only
        # this processing task is gated; uploads/intake are unaffected.
        if settings.processing_paused:
            logger.warning(
                "document.classify_extract.processing_paused",
                document_id=document_id,
                run_id=run_id,
            )
            return {"paused": True}
        started = _mark_run_running(engine, document_id=document_id, run_id=run_id, retries=retries)
        if isinstance(started, dict):
            return started
        claimed_tenant, document_version_id, handle = started

        def _heartbeat_loop() -> None:
            while not heartbeat_stop.wait(RUN_CLAIM_HEARTBEAT_SECONDS):
                try:
                    if not _heartbeat_run_claim(engine, run_id=run_id, handle=handle):
                        logger.warning(
                            "document.classify_extract.claim_fenced_out",
                            document_id=document_id,
                            run_id=run_id,
                            generation=handle.generation,
                        )
                        return
                except Exception:  # transient DB hiccup; next tick retries
                    logger.warning(
                        "document.classify_extract.claim_heartbeat_failed",
                        document_id=document_id,
                        run_id=run_id,
                        exc_info=True,
                    )

        heartbeat_thread = threading.Thread(
            target=_heartbeat_loop, name="ledgerops-run-claim-heartbeat", daemon=True
        )
        heartbeat_thread.start()
        try:
            extractor = factory.extractor_from_settings(settings)
        except ProviderConfigError as exc:
            logger.warning(
                "document.classify_extract.provider_config_failed",
                document_id=document_id,
                run_id=run_id,
                error_type=type(exc).__name__,
                error_message=str(exc)[:_MAX_ERROR_CHARS],
            )
            _mark_run_and_document_failed(
                engine,
                tenant_id=claimed_tenant,
                document_id=document_id,
                run_id=run_id,
                error_type=type(exc).__name__,
                error_message=str(exc)[:_MAX_ERROR_CHARS],
                handle=handle,
            )
            return {
                "failed": True,
                "error_type": type(exc).__name__,
                "error_message": str(exc)[:_MAX_ERROR_CHARS],
            }
        try:
            soft_limit = float(getattr(app.conf, "task_soft_time_limit", 300) or 300)
            result, stats = _run_async_flow(
                settings,
                tenant_id=claimed_tenant,
                document_id=uuid.UUID(document_id),
                run_id=uuid.UUID(run_id),
                document_version_id=document_version_id,
                storage=create_storage(settings),
                extractor=extractor,
                handle=handle,
                cancel_event=threading.Event(),
                # Deadline inside the Celery soft limit: _run_async_flow sets
                # the cancel event and joins the pipeline thread to confirmed
                # termination before raising, and the heartbeat keeps the lease
                # until then -- a retry can never overlap live provider work.
                timeout_seconds=max(soft_limit - 15.0, 1.0),
            )
        except StaleClaimError as exc:
            # Fenced out by a takeover: ack normally (the new owner is
            # proceeding); never release, mark, or ledger as the old owner.
            logger.warning(
                "document.classify_extract.stale_claim_ack",
                document_id=document_id,
                run_id=run_id,
                error_message=str(exc)[:_MAX_ERROR_CHARS],
            )
            return {"stale_claim": True}
        except Exception as exc:
            carried = getattr(exc, "provider_call_stats", None)
            if claimed_tenant is not None and isinstance(carried, list) and carried:
                _record_provider_calls(
                    engine,
                    tenant_id=claimed_tenant,
                    run_id=run_id,
                    stats=list(carried),
                    handle=handle,
                )
            if retries >= max_retries and claimed_tenant is not None:
                try:
                    _mark_run_and_document_failed(
                        engine,
                        tenant_id=claimed_tenant,
                        document_id=document_id,
                        run_id=run_id,
                        error_type=type(exc).__name__,
                        error_message=str(exc)[:_MAX_ERROR_CHARS],
                        handle=handle,
                    )
                except Exception:  # never mask the original failure
                    logger.warning(
                        "document.classify_extract.terminal_marking_failed",
                        document_id=document_id,
                        run_id=run_id,
                        exc_info=True,
                    )
                logger.warning(
                    "document.classify_extract.retries_exhausted",
                    document_id=document_id,
                    run_id=run_id,
                    retries=retries,
                    error_type=type(exc).__name__,
                    error_message=str(exc)[:_MAX_ERROR_CHARS],
                )
            if retries < max_retries and handle is not None:
                # Safe to release: _run_async_flow only raised after its
                # pipeline thread terminated, so no provider work is live.
                try:
                    _release_run_claim(engine, run_id=run_id, handle=handle)
                except Exception:  # release is best-effort; lease expiry backstops
                    logger.warning(
                        "document.classify_extract.claim_release_failed",
                        document_id=document_id,
                        run_id=run_id,
                        exc_info=True,
                    )
            raise
        if claimed_tenant is not None and stats:
            _record_provider_calls(
                engine, tenant_id=claimed_tenant, run_id=run_id, stats=stats, handle=handle
            )
        if result.get("failed"):
            _finish_run(
                engine,
                run_id=run_id,
                status="FAILED",
                handle=handle,
                error_type=str(result.get("error_type") or "ProviderOutputError"),
                error_message=str(result.get("error_message") or "provider output failed")[
                    :_MAX_ERROR_CHARS
                ],
            )
        else:
            _finish_run(engine, run_id=run_id, status="SUCCEEDED", handle=handle)
        return result
    finally:
        heartbeat_stop.set()
        if heartbeat_thread is not None:
            heartbeat_thread.join(timeout=RUN_CLAIM_HEARTBEAT_SECONDS + 5)
        close = getattr(extractor, "close", None) if extractor is not None else None
        if callable(close):
            try:
                close()
            except Exception:  # close must never mask the outcome
                logger.warning(
                    "document.classify_extract.extractor_close_failed",
                    document_id=document_id,
                    run_id=run_id,
                    exc_info=True,
                )
        engine.dispose()
