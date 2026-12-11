"""Async-flow thread lifecycle (Gate V re-review): a soft-timeout deadline
landing while a provider call is blocked must not let the caller release the
run claim (or raise) while the original pipeline thread is still executing
provider work. ``_run_async_flow`` sets the cancel event and joins the thread
to confirmed termination before propagating, so a retry can never overlap the
original execution.

The real ``_classify_and_extract_async`` is replaced with a fake whose
"provider call" blocks on an event, mirroring a sync HTTP call in flight.
"""

import asyncio
import threading
import time
import uuid
from decimal import Decimal
from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from contracts.extraction.models import DocumentType

from apps.worker import processing_tasks
from apps.worker.processing_tasks import StaleClaimError, _run_async_flow
from backend.infrastructure.ai.protocols import ClassificationResult, ProviderOutputError
from backend.infrastructure.config import get_settings

LEDGER_ENTRY: dict[str, Any] = {
    "operation": "CLASSIFY",
    "provider": "openrouter",
    "status": "SUCCEEDED",
    "attempts": 1,
}


def test_timeout_waits_for_blocked_provider_call_before_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    entered = threading.Event()
    lock = threading.Lock()
    state: dict[str, Any] = {"active": 0, "peak": 0, "calls": 0, "saw_cancel": []}
    intervals: list[list[float]] = []

    async def _fake_flow(
        settings: Any,
        *,
        tenant_id: Any,
        document_id: Any,
        run_id: Any,
        document_version_id: Any,
        storage: Any,
        extractor: Any,
        handle: Any = None,
        cancel_event: Any = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        with lock:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
            state["calls"] += 1
            call_no = state["calls"]
            intervals.append([time.monotonic(), -1.0])
        entered.set()
        # Blocked provider call (sync HTTP in flight on this thread).
        await asyncio.to_thread(release.wait, 5.0)
        saw_cancel = bool(cancel_event is not None and cancel_event.is_set())
        with lock:
            state["saw_cancel"].append(saw_cancel)
            state["active"] -= 1
            intervals[call_no - 1][1] = time.monotonic()
        if saw_cancel:
            exc = StaleClaimError("execution cancelled by timeout")
            exc.provider_call_stats = [dict(LEDGER_ENTRY)]  # type: ignore[attr-defined]
            raise exc
        return {"processed": True}, [dict(LEDGER_ENTRY)]

    monkeypatch.setattr(processing_tasks, "_classify_and_extract_async", _fake_flow)

    cancel_event = threading.Event()
    timer = threading.Timer(1.2, release.set)
    timer.start()
    kwargs: dict[str, Any] = {
        "tenant_id": uuid.uuid4(),
        "document_id": uuid.uuid4(),
        "run_id": uuid.uuid4(),
        "document_version_id": uuid.uuid4(),
        "storage": object(),
        "extractor": object(),
        "cancel_event": cancel_event,
    }
    try:
        started = time.monotonic()
        with pytest.raises(SoftTimeLimitExceeded) as exc_info:
            _run_async_flow(get_settings(), timeout_seconds=0.4, **kwargs)
        elapsed = time.monotonic() - started
    finally:
        timer.cancel()

    # The blocked call (released at ~1.2s) ran to completion BEFORE the
    # timeout propagated: the deadline (0.4s) did not cut it short, and the
    # caller therefore cannot have released the claim mid-flight.
    assert entered.is_set()
    assert elapsed >= 1.2
    assert cancel_event.is_set()
    assert state["saw_cancel"] == [True]
    # Spend from the interrupted call is still carried for the ledger.
    assert getattr(exc_info.value, "provider_call_stats", None) == [LEDGER_ENTRY]

    # The retry starts only after the original execution fully ended:
    # provider-work intervals never overlap and peak concurrency is 1.
    retry_kwargs = {**kwargs, "cancel_event": threading.Event()}
    result, stats = _run_async_flow(get_settings(), timeout_seconds=5.0, **retry_kwargs)
    assert result == {"processed": True}
    assert stats == [LEDGER_ENTRY]
    assert state["peak"] == 1
    assert intervals[0][1] <= intervals[1][0]
    assert state["saw_cancel"] == [True, False]


class _FakeStorage:
    async def get_bytes(self, key: str) -> bytes:
        return b"%PDF-fake-bytes"


class _BlockingBadExtractor:
    """Provider call blocks, then returns deterministic ProviderOutputError."""

    def __init__(self, release: threading.Event, finished: threading.Event) -> None:
        self._release = release
        self._finished = finished

    def classify(self, *, filename: str, mime_type: str, content: bytes) -> Any:
        try:
            self._release.wait(5.0)
            raise ProviderOutputError("malformed provider output")
        finally:
            self._finished.set()

    def extract(self, **kwargs: Any) -> Any:
        raise AssertionError("extract must not be reached")


class _RetryExtractor:
    def classify(self, *, filename: str, mime_type: str, content: bytes) -> ClassificationResult:
        return ClassificationResult(
            document_type=DocumentType.PURCHASE_INVOICE, confidence=Decimal("0.95")
        )

    def extract(self, **kwargs: Any) -> Any:
        raise AssertionError("classification parks for review; extract not reached")


def test_cancelled_deterministic_error_does_not_mutate_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blocked call raises ProviderOutputError AFTER the deadline cancels the
    execution: the deterministic-error handler must not write the FAILED
    transition; stats still reach the ledger path; the retry proceeds."""
    mutations: dict[str, list[Any]] = {"failed": [], "applied": [], "persisted": []}

    async def _fake_load(factory: Any, *, tenant_id: Any, document_id: Any) -> dict[str, Any]:
        return {
            "status": "CLASSIFYING",
            "document_type": None,
            "storage_key": "key-1",
            "mime_type": "application/pdf",
            "original_filename": "bill.pdf",
            "sha256": "0" * 64,
            "client_id": str(uuid.uuid4()),
        }

    async def _spy_failed(*args: Any, **kwargs: Any) -> None:
        mutations["failed"].append((args, kwargs))

    async def _spy_apply(*args: Any, **kwargs: Any) -> str:
        mutations["applied"].append((args, kwargs))
        return "REVIEW_REQUIRED"

    async def _spy_persist(*args: Any, **kwargs: Any) -> Any:
        mutations["persisted"].append((args, kwargs))
        raise AssertionError("extraction must not persist")

    monkeypatch.setattr(processing_tasks, "_load_document", _fake_load)
    monkeypatch.setattr(processing_tasks, "_transition_to_failed", _spy_failed)
    monkeypatch.setattr(processing_tasks, "_apply_classification", _spy_apply)
    monkeypatch.setattr(processing_tasks, "_persist_extraction", _spy_persist)

    release = threading.Event()
    classify_finished = threading.Event()
    cancel_event = threading.Event()
    base_kwargs: dict[str, Any] = {
        "tenant_id": uuid.uuid4(),
        "document_id": uuid.uuid4(),
        "run_id": uuid.uuid4(),
        "document_version_id": uuid.uuid4(),
        "storage": _FakeStorage(),
    }

    timer = threading.Timer(1.2, release.set)
    timer.start()
    try:
        started = time.monotonic()
        with pytest.raises(SoftTimeLimitExceeded) as exc_info:
            _run_async_flow(
                get_settings(),
                extractor=_BlockingBadExtractor(release, classify_finished),
                cancel_event=cancel_event,
                timeout_seconds=0.4,
                **base_kwargs,
            )
        elapsed = time.monotonic() - started
    finally:
        timer.cancel()

    # Cancellation landed while the call was blocked; the timeout propagated
    # only after the child thread (and its provider call) had exited -- the
    # point at which the task-level handler may release the claim.
    assert cancel_event.is_set()
    assert classify_finished.is_set()
    assert elapsed >= 1.2
    # No state mutation from the cancelled execution.
    assert mutations["failed"] == []
    assert mutations["applied"] == []
    assert mutations["persisted"] == []
    # Provider spend/stats still available to the task-level ledger path.
    carried = getattr(exc_info.value, "provider_call_stats", None)
    assert isinstance(carried, list) and len(carried) == 1
    assert carried[0]["operation"] == "CLASSIFY"
    assert carried[0]["status"] == "FAILED"
    assert carried[0]["error_type"] == "ProviderOutputError"

    # Retry owns the run and proceeds (fresh cancel event per execution).
    result, _stats = _run_async_flow(
        get_settings(),
        extractor=_RetryExtractor(),
        cancel_event=threading.Event(),
        timeout_seconds=5.0,
        **base_kwargs,
    )
    assert result["review_required"] is True
    assert len(mutations["applied"]) == 1
    assert mutations["failed"] == []
