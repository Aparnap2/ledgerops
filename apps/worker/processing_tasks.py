"""Classification + extraction worker task (T-2.3): second pipeline hop.

``classify_and_extract`` claims a QUEUED processing run, classifies the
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
``ProviderError`` propagates untouched (run still RUNNING) so Celery retries
with backoff and eventually dead-letters; the async flow is status-aware, so
a retry resumes from CLASSIFYING/EXTRACTING instead of re-driving an illegal
transition.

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
import uuid
from decimal import Decimal
from typing import Any

import structlog
from contracts.extraction.models import DocumentType, EvidencedInvoiceExtraction
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from apps.worker.celery_app import app
from backend.application.services.document_transitions import transition_document
from backend.application.services.exceptions import run_validation
from backend.domain.documents.classification import apply_classification
from backend.domain.workflows.state_machine import DocumentStatus, TransitionContext
from backend.infrastructure.ai.protocols import (
    ClassificationResult,
    DocumentExtractor,
    ExtractionOutput,
    ProviderOutputError,
)
from backend.infrastructure.ai.stub import extractor_from_settings
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.session import set_tenant_context
from backend.infrastructure.errors import AppError
from backend.infrastructure.storage import create_storage
from backend.infrastructure.storage.base import StorageBackend

logger = structlog.get_logger(__name__)

_SYSTEM_ACTOR = TransitionContext(actor_id=None, actor_type="SYSTEM", role=None)
_DOCUMENT_COLUMNS = (
    "document_type, mime_type, original_filename, storage_key, sha256, status, client_id"
)
_MAX_ERROR_CHARS = 500


def _owner_engine() -> Engine:
    return create_engine(get_settings().database_url_sync)


def _mark_run_running(
    engine: Engine, *, document_id: str, run_id: str
) -> tuple[uuid.UUID, uuid.UUID] | dict[str, Any]:
    """Claim a QUEUED/RUNNING run as RUNNING (owner engine, no RLS).

    Returns ``(tenant_id, document_version_id)`` when the run was claimed, or
    a skip-marker dict when the run is missing or already terminal.
    """
    with engine.begin() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT tenant_id, document_version_id, status FROM processing_runs "
                    "WHERE id = :run AND document_id = :doc"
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
        conn.execute(
            text(
                "UPDATE processing_runs SET status = 'RUNNING', started_at = now(), "
                "updated_at = now() WHERE id = :run"
            ),
            {"run": run_id},
        )
        return (uuid.UUID(str(row["tenant_id"])), uuid.UUID(str(row["document_version_id"])))


def _finish_run(
    engine: Engine,
    *,
    run_id: str,
    status: str,
    error_type: str | None = None,
    error_message: str | None = None,
) -> None:
    with engine.begin() as conn:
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


def _confidence_data(extraction: EvidencedInvoiceExtraction) -> dict[str, str]:
    """``{field: str(confidence)}`` for evidenced fields carrying a confidence."""
    data: dict[str, str] = {}
    for field_name in EvidencedInvoiceExtraction.model_fields:
        evidence = getattr(extraction, field_name, None)
        confidence = getattr(evidence, "confidence", None)
        if isinstance(confidence, Decimal):
            data[field_name] = str(confidence)
    return data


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
) -> dict[str, Any]:
    async with factory() as session:
        await set_tenant_context(session, tenant_id)
        try:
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
) -> uuid.UUID:
    """Insert the extraction row; the VALIDATING transition commits both."""
    async with factory() as session:
        await set_tenant_context(session, tenant_id)
        try:
            extraction_id = (
                await session.execute(
                    text(
                        "INSERT INTO extractions "
                        "(tenant_id, document_id, document_version_id, run_id, provider, "
                        " model_name, prompt_version, schema_version, extracted_data, "
                        " confidence_data, processing_status) "
                        "VALUES (:t, :doc, :ver, :run, :provider, :model, :prompt, "
                        " :schema, CAST(:extracted AS jsonb), "
                        " CAST(:confidence AS jsonb), 'SUCCEEDED') RETURNING id"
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
    factory: async_sessionmaker[AsyncSession], *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> None:
    """Best-effort FAILED transition; an illegal edge is logged, not raised."""
    async with factory() as session:
        await set_tenant_context(session, tenant_id)
        try:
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


async def _classify_and_extract_async(
    settings: Settings,
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    run_id: uuid.UUID,
    document_version_id: uuid.UUID,
    storage: StorageBackend,
    extractor: DocumentExtractor,
) -> dict[str, Any]:
    engine = create_async_engine(settings.database_url)
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    try:
        try:
            document = await _load_document(factory, tenant_id=tenant_id, document_id=document_id)
            status = str(document["status"])
            if status not in ("RECEIVED", "CLASSIFYING", "EXTRACTING"):
                logger.info(
                    "document.classify_extract.skipped",
                    document_id=str(document_id),
                    run_id=str(run_id),
                    status=status,
                )
                return {"skipped": True, "status": status}
            if status == "RECEIVED":
                await _transition(
                    factory,
                    tenant_id=tenant_id,
                    document_id=document_id,
                    target=DocumentStatus.CLASSIFYING,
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
                classification = extractor.classify(
                    filename=str(document["original_filename"]),
                    mime_type=str(document["mime_type"]),
                    content=content,
                )
                outcome = await _apply_classification(
                    factory,
                    tenant_id=tenant_id,
                    document_id=document_id,
                    run_id=run_id,
                    classification=classification,
                    current_status=status,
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
                    return {"review_required": True, "outcome": outcome}
                document_type = classification.document_type
                status = "EXTRACTING"

            output = extractor.extract(
                document_type=document_type,
                filename=str(document["original_filename"]),
                content=content,
            )
            extraction_id = await _persist_extraction(
                factory,
                tenant_id=tenant_id,
                document_id=document_id,
                document_version_id=document_version_id,
                run_id=run_id,
                output=output,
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
            # a failure here takes the provider-failure path below --
            # document FAILED, run FAILED, logged -- never a silent pass.
            try:
                async with factory() as session:
                    await set_tenant_context(session, tenant_id)
                    try:
                        validation_result = await run_validation(
                            session,
                            tenant_id=tenant_id,
                            document_id=document_id,
                            extraction_id=extraction_id,
                        )
                    except BaseException:
                        await session.rollback()
                        raise
            except Exception as exc:
                await _transition_to_failed(factory, tenant_id=tenant_id, document_id=document_id)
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
        except (ProviderOutputError, ValidationError) as exc:
            await _transition_to_failed(factory, tenant_id=tenant_id, document_id=document_id)
            logger.warning(
                "document.classify_extract.provider_output_failed",
                document_id=str(document_id),
                run_id=str(run_id),
                error_type=type(exc).__name__,
                error_message=str(exc)[:_MAX_ERROR_CHARS],
            )
            return {
                "failed": True,
                "error_type": type(exc).__name__,
                "error_message": str(exc)[:_MAX_ERROR_CHARS],
            }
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
) -> dict[str, Any]:
    """Run the async flow via ``asyncio.run`` on a fresh thread.

    A Celery worker thread has no running loop, but eager execution inside
    an async test (relay → intake → classify) does: ``asyncio.run`` there
    raises, so the flow gets its own thread exactly like a real worker.
    """
    outcome: dict[str, Any] = {}
    errors: list[Exception] = []

    def _runner() -> None:
        try:
            outcome.update(
                asyncio.run(
                    _classify_and_extract_async(
                        settings,
                        tenant_id=tenant_id,
                        document_id=document_id,
                        run_id=run_id,
                        document_version_id=document_version_id,
                        storage=storage,
                        extractor=extractor,
                    )
                )
            )
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=_runner, name="ledgerops-classify-extract")
    thread.start()
    thread.join()
    if errors:
        raise errors[0]
    return outcome


@app.task(name="ledgerops.documents.classify_and_extract", bind=False)
def classify_and_extract(*, document_id: str, run_id: str) -> dict[str, Any]:
    """Classify one document and persist its extraction, if confident."""
    settings = get_settings()
    engine = _owner_engine()
    try:
        started = _mark_run_running(engine, document_id=document_id, run_id=run_id)
        if isinstance(started, dict):
            return started
        tenant_id, document_version_id = started
        result = _run_async_flow(
            settings,
            tenant_id=tenant_id,
            document_id=uuid.UUID(document_id),
            run_id=uuid.UUID(run_id),
            document_version_id=document_version_id,
            storage=create_storage(settings),
            extractor=extractor_from_settings(settings),
        )
        if result.get("failed"):
            _finish_run(
                engine,
                run_id=run_id,
                status="FAILED",
                error_type=str(result.get("error_type") or "ProviderOutputError"),
                error_message=str(result.get("error_message") or "provider output failed")[
                    :_MAX_ERROR_CHARS
                ],
            )
        else:
            _finish_run(engine, run_id=run_id, status="SUCCEEDED")
        return result
    finally:
        engine.dispose()
