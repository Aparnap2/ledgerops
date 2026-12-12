"""Pipeline chaos (T-6.2, spec §12.3): worker crash, duplicate delivery,
rollback, invalid model JSON, transient-vs-deterministic validation failure.

Each test drives single deliveries via ``deliver_once`` (see conftest) so the
intermediate resumable state after the injected fault is directly observable,
then redelivers and asserts the terminal state has no duplicate/orphan rows.
"""

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from tests.integration.chaos.conftest import (
    count_for_document,
    deliver_once,
    enter_firm,
    expire_run_claim,
    latest_run_id,
    pipeline_state,
    relay,
    upload_pdf,
)

from apps.worker.celery_app import app as celery_app
from apps.worker.processing_tasks import RunClaimHandle, _mark_run_running
from backend.infrastructure.ai.protocols import ProviderUnavailable
from backend.infrastructure.config import Settings
from backend.infrastructure.errors import AppError

pytestmark = pytest.mark.integration

ChaosEnv = tuple[AsyncClient, Settings, Any, Any]


async def _upload_and_run_id(
    env: ChaosEnv,
    seeded_user: dict[str, str],
    test_database_url: URL,
    content: bytes | None = None,
) -> tuple[str, str]:
    api = env[0]
    await enter_firm(api, seeded_user)
    uploaded = (
        await upload_pdf(api, seeded_user, content)
        if content
        else await upload_pdf(api, seeded_user)
    )
    assert uploaded["status"] == "RECEIVED"
    return uploaded["id"], latest_run_id(test_database_url, uploaded["id"])


async def test_worker_crash_after_classify_resumes_without_reclassifying(
    chaos_env: ChaosEnv, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    """§12.3 'Worker crashes mid-extraction -> safe retry'.

    Classify commits (document EXTRACTING, type set), then extract dies with a
    transient ProviderUnavailable (500). The run must stay resumable on the
    next delivery without a second classify spend.
    """
    _api, _settings, handler, _ocr = chaos_env
    handler.mode = "extract-500"
    document_id, run_id = await _upload_and_run_id(chaos_env, seeded_user, test_database_url)

    # --- first delivery: crash after classification commit ---
    with pytest.raises(ProviderUnavailable):
        deliver_once(document_id=document_id, run_id=run_id, tenant_id=seeded_user["tenant"])

    document, run, extractions = pipeline_state(
        test_database_url, seeded_user["tenant"], document_id
    )
    assert document["status"] == "EXTRACTING"
    assert document["document_type"] == "PURCHASE_INVOICE"
    assert run["status"] == "RUNNING"  # claim released for retry, not terminal
    assert extractions == []
    assert handler.classify_calls == 1
    assert handler.extract_calls == 1
    assert count_for_document(test_database_url, "classifications", document_id) == 1

    # --- redelivery: provider healthy again, resume skips classify ---
    handler.mode = "ok"
    result = deliver_once(document_id=document_id, run_id=run_id, tenant_id=seeded_user["tenant"])
    assert result.get("failed") is not True

    document, run, extractions = pipeline_state(
        test_database_url, seeded_user["tenant"], document_id
    )
    assert document["status"] == "VALIDATING"
    assert run["status"] == "SUCCEEDED"
    assert len(extractions) == 1
    assert extractions[0]["processing_status"] == "SUCCEEDED"
    # Exactly one classify spend across both deliveries; extract retried once.
    assert handler.classify_calls == 1
    assert handler.extract_calls == 2
    assert count_for_document(test_database_url, "classifications", document_id) == 1


async def test_crash_after_extraction_persist_resumes_into_validation(
    chaos_env: ChaosEnv,
    seeded_user: dict[str, str],
    test_database_url: URL,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§12.3 crash between extraction persist and validation -> safe retry.

    ``run_validation`` (the seam processing_tasks imports) raises a transient
    RuntimeError once. The extraction row is already committed with the
    VALIDATING transition, so redelivery must re-enter validation from
    VALIDATING without re-extracting, duplicating the extraction, or
    marking it FAILED.
    """
    from apps.worker import processing_tasks

    # Imported (not defined) in processing_tasks: not an explicit export.
    original_run_validation = processing_tasks.run_validation  # type: ignore[attr-defined]
    calls = {"n": 0}

    async def _flaky_run_validation(session: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("chaos transient validation DB failure")
        return await original_run_validation(session, **kwargs)

    monkeypatch.setattr(processing_tasks, "run_validation", _flaky_run_validation)

    _api, _settings, handler, _ocr = chaos_env
    document_id, run_id = await _upload_and_run_id(chaos_env, seeded_user, test_database_url)

    with pytest.raises(RuntimeError, match="transient validation"):
        deliver_once(document_id=document_id, run_id=run_id, tenant_id=seeded_user["tenant"])

    document, run, extractions = pipeline_state(
        test_database_url, seeded_user["tenant"], document_id
    )
    assert document["status"] == "VALIDATING"
    assert run["status"] == "RUNNING"  # resumable, not terminal
    assert len(extractions) == 1
    assert extractions[0]["processing_status"] == "SUCCEEDED"  # not FAILED
    assert count_for_document(test_database_url, "validation_runs", document_id) == 0
    assert handler.classify_calls == 1
    assert handler.extract_calls == 1

    # --- redelivery: resume path re-runs validation only ---
    result = deliver_once(document_id=document_id, run_id=run_id, tenant_id=seeded_user["tenant"])
    assert result.get("failed") is not True

    document, run, extractions = pipeline_state(
        test_database_url, seeded_user["tenant"], document_id
    )
    assert document["status"] == "VALIDATING"
    assert run["status"] == "SUCCEEDED"
    assert len(extractions) == 1  # no duplicate extraction on resume
    assert calls["n"] == 2
    assert handler.classify_calls == 1
    assert handler.extract_calls == 1  # validation retry never re-extracts
    assert count_for_document(test_database_url, "validation_runs", document_id) == 1


async def test_duplicate_delivery_after_success_is_already_finished(
    chaos_env: ChaosEnv,
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    """§12.3 'Duplicate queue delivery -> no duplicate processing outcome'.

    Sequential half: after a successful delivery, a second eager delivery of
    the same (document, run) is an already_finished no-op with no new
    provider spend and no second extraction.
    """
    _api, _settings, handler, _ocr = chaos_env
    document_id, run_id = await _upload_and_run_id(chaos_env, seeded_user, test_database_url)

    # Drive completion through the real outbox/intake chain (eager relay).
    assert relay(test_database_url)["done"] == 1
    _document, run, extractions = pipeline_state(
        test_database_url, seeded_user["tenant"], document_id
    )
    assert run["status"] == "SUCCEEDED"
    assert len(extractions) == 1
    assert handler.classify_calls == 1
    requests_before = len(handler.requests)

    task = celery_app.tasks["ledgerops.documents.classify_and_extract"]
    result = task.apply_async(
        kwargs={
            "document_id": document_id,
            "run_id": run_id,
            "tenant_id": seeded_user["tenant"],
        }
    )
    outcome = result.get(timeout=10)
    assert outcome["already_finished"] is True

    document, run, extractions = pipeline_state(
        test_database_url, seeded_user["tenant"], document_id
    )
    assert document["status"] == "VALIDATING"
    assert run["status"] == "SUCCEEDED"
    assert len(extractions) == 1
    assert handler.classify_calls == 1
    assert handler.extract_calls == 1
    assert len(handler.requests) == requests_before


async def test_concurrent_duplicate_deliveries_fenced_to_single_owner(
    chaos_env: ChaosEnv, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    """§12.3 duplicate delivery, concurrent half (fenced run claim).

    Two concurrent deliveries against a live lease both back off
    (``already_running``, wait=0); after the owner dies (lease expiry) two
    racing takeovers produce exactly one winner. No provider spend happens
    for any loser, and the eventual single completion classifies exactly
    once. Uses ``_mark_run_running`` directly — the claim seam the task
    itself uses — to keep the race deterministic (a live duplicate delivery
    via the task would poll up to the 75s claim wait).
    """
    _api, _settings, handler, _ocr = chaos_env
    document_id, run_id = await _upload_and_run_id(chaos_env, seeded_user, test_database_url)

    def _claim(retries: int) -> Any:
        engine = create_engine(test_database_url)
        try:
            return _mark_run_running(
                engine, document_id=document_id, run_id=run_id, retries=retries, wait_seconds=0
            )
        finally:
            engine.dispose()

    first = _claim(retries=0)
    assert not isinstance(first, dict)
    _tenant, _version, handle_a = first
    assert isinstance(handle_a, RunClaimHandle)
    assert handle_a.generation == 1

    # Live lease: concurrent duplicates neither steal nor spend.
    with ThreadPoolExecutor(max_workers=2) as pool:
        dupes = list(pool.map(lambda _i: _claim(retries=1), range(2)))
    assert all(isinstance(d, dict) and d.get("already_running") for d in dupes)
    assert handler.classify_calls == 0

    # Owner dies: lease expires, two takeovers race, exactly one wins gen 2.
    expire_run_claim(test_database_url, run_id)
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = list(pool.map(lambda _i: _claim(retries=1), range(2)))
    winners = [a for a in attempts if not isinstance(a, dict)]
    losers = [a for a in attempts if isinstance(a, dict)]
    assert len(winners) == 1
    assert all(item.get("already_running") for item in losers)
    _t, _v, handle_b = winners[0]
    assert handle_b.generation == 2
    assert handler.classify_calls == 0
    assert handler.extract_calls == 0

    # The surviving owner completes the run exactly once.
    expire_run_claim(test_database_url, run_id)
    result = deliver_once(document_id=document_id, run_id=run_id, tenant_id=seeded_user["tenant"])
    assert result.get("failed") is not True
    document, run, extractions = pipeline_state(
        test_database_url, seeded_user["tenant"], document_id
    )
    assert document["status"] == "VALIDATING"
    assert run["status"] == "SUCCEEDED"
    assert len(extractions) == 1
    assert handler.classify_calls == 1
    assert handler.extract_calls == 1


async def test_invalid_json_model_output_fails_document_without_extraction(
    chaos_env: ChaosEnv, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    """§12.3 'Model returns invalid JSON -> extraction rejected'.

    Extract returns HTTP 200 with non-JSON model content. That is a
    deterministic ProviderOutputError: document and run FAILED, zero
    extraction rows, no retry (classify/extract each called once).
    """
    _api, _settings, handler, _ocr = chaos_env
    handler.mode = "malformed-extract"
    document_id, run_id = await _upload_and_run_id(chaos_env, seeded_user, test_database_url)

    result = deliver_once(document_id=document_id, run_id=run_id, tenant_id=seeded_user["tenant"])
    assert result.get("failed") is True
    assert result.get("error_type") == "ProviderOutputError"

    document, run, extractions = pipeline_state(
        test_database_url, seeded_user["tenant"], document_id
    )
    assert document["status"] == "FAILED"
    assert run["status"] == "FAILED"
    assert run["error_type"] == "ProviderOutputError"
    assert extractions == []
    assert handler.classify_calls == 1
    assert handler.extract_calls == 1


async def test_failure_inside_extraction_persist_rolls_back_atomically(
    chaos_env: ChaosEnv,
    seeded_user: dict[str, str],
    test_database_url: URL,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§12.3 'Database transaction rolls back -> no partial state transition'.

    Force ``transition_document`` to fail on the VALIDATING transition inside
    ``_persist_extraction`` — after the extraction INSERT in the same
    transaction. Atomicity invariant: no extraction row survives, the
    document stays EXTRACTING (the classification commit is a separate,
    earlier transaction), and the run remains resumable.
    """
    from apps.worker import processing_tasks
    from backend.domain.workflows.state_machine import DocumentStatus

    original_transition = processing_tasks.transition_document  # type: ignore[attr-defined]
    state = {"failed": False, "validating_attempts": 0}

    async def _flaky_transition(session: Any, **kwargs: Any) -> Any:
        if kwargs.get("target") == DocumentStatus.VALIDATING:
            state["validating_attempts"] += 1
            if not state["failed"]:
                state["failed"] = True
                raise RuntimeError("chaos forced failure inside extraction persist")
        return await original_transition(session, **kwargs)

    monkeypatch.setattr(processing_tasks, "transition_document", _flaky_transition)

    _api, _settings, handler, _ocr = chaos_env
    document_id, run_id = await _upload_and_run_id(chaos_env, seeded_user, test_database_url)

    with pytest.raises(RuntimeError, match="forced failure inside extraction persist"):
        deliver_once(document_id=document_id, run_id=run_id, tenant_id=seeded_user["tenant"])

    document, run, extractions = pipeline_state(
        test_database_url, seeded_user["tenant"], document_id
    )
    assert document["status"] == "EXTRACTING"  # unchanged by the rolled-back txn
    assert document["document_type"] == "PURCHASE_INVOICE"
    assert run["status"] == "RUNNING"  # resumable, not terminal
    assert extractions == []  # INSERT rolled back with the transition
    assert count_for_document(test_database_url, "classifications", document_id) == 1

    # --- redelivery: transition healthy, resume completes atomically ---
    result = deliver_once(document_id=document_id, run_id=run_id, tenant_id=seeded_user["tenant"])
    assert result.get("failed") is not True

    document, run, extractions = pipeline_state(
        test_database_url, seeded_user["tenant"], document_id
    )
    assert document["status"] == "VALIDATING"
    assert run["status"] == "SUCCEEDED"
    assert len(extractions) == 1
    assert state["validating_attempts"] == 2
    # Classification was committed before the crash: never repeated.
    assert handler.classify_calls == 1
    assert handler.extract_calls == 2
    assert count_for_document(test_database_url, "classifications", document_id) == 1


async def test_validation_transient_failure_retries_but_deterministic_is_terminal(
    chaos_env: ChaosEnv,
    seeded_user: dict[str, str],
    test_database_url: URL,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§12.3/§14 split: transient validation failure retries; deterministic
    (AppError) validation failure is terminal and never retried.

    Half A (transient RuntimeError once): extraction stays SUCCEEDED, no
    validation_runs row, redelivery validates and succeeds.
    Half B (deterministic AppError): extraction and document FAILED in one
    transaction, run FAILED, validation attempted exactly once, and a
    further delivery is already_finished with no second attempt.
    """
    from apps.worker import processing_tasks

    # Imported (not defined) in processing_tasks: not an explicit export.
    original_run_validation = processing_tasks.run_validation  # type: ignore[attr-defined]
    _api, _settings, _handler, _ocr = chaos_env

    # ---- Half A: transient ----
    calls_a = {"n": 0}

    async def _transient(session: Any, **kwargs: Any) -> Any:
        calls_a["n"] += 1
        if calls_a["n"] == 1:
            raise RuntimeError("chaos transient validation DB failure")
        return await original_run_validation(session, **kwargs)

    monkeypatch.setattr(processing_tasks, "run_validation", _transient)
    document_id, run_id = await _upload_and_run_id(chaos_env, seeded_user, test_database_url)
    with pytest.raises(RuntimeError, match="transient validation"):
        deliver_once(document_id=document_id, run_id=run_id, tenant_id=seeded_user["tenant"])
    document, run, extractions = pipeline_state(
        test_database_url, seeded_user["tenant"], document_id
    )
    assert document["status"] == "VALIDATING"
    assert run["status"] == "RUNNING"
    assert len(extractions) == 1
    assert extractions[0]["processing_status"] == "SUCCEEDED"

    result = deliver_once(document_id=document_id, run_id=run_id, tenant_id=seeded_user["tenant"])
    assert result.get("failed") is not True
    document, run, extractions = pipeline_state(
        test_database_url, seeded_user["tenant"], document_id
    )
    assert run["status"] == "SUCCEEDED"
    assert len(extractions) == 1
    assert calls_a["n"] == 2

    # ---- Half B: deterministic ----
    calls_b = {"n": 0}

    async def _deterministic(session: Any, **kwargs: Any) -> Any:
        calls_b["n"] += 1
        raise AppError(
            "VALIDATION_ERROR", "chaos deterministic validation failure", status_code=422
        )

    monkeypatch.setattr(processing_tasks, "run_validation", _deterministic)
    # Distinct bytes: identical bytes would be duplicate-detected (200) onto
    # Half A's document instead of creating Half B's document.
    document_id_b, run_id_b = await _upload_and_run_id(
        chaos_env,
        seeded_user,
        test_database_url,
        content=b"%PDF-1.7\nchaos-half-b-unique\nendstream\n",
    )
    result_b = deliver_once(
        document_id=document_id_b, run_id=run_id_b, tenant_id=seeded_user["tenant"]
    )
    assert result_b.get("failed") is True
    assert result_b.get("error_type") == "AppError"

    document_b, run_b, extractions_b = pipeline_state(
        test_database_url, seeded_user["tenant"], document_id_b
    )
    assert document_b["status"] == "FAILED"
    assert run_b["status"] == "FAILED"
    assert len(extractions_b) == 1
    assert extractions_b[0]["processing_status"] == "FAILED"
    assert calls_b["n"] == 1

    # Terminal is terminal: redelivery does not re-attempt validation.
    again = deliver_once(
        document_id=document_id_b, run_id=run_id_b, tenant_id=seeded_user["tenant"]
    )
    assert again.get("already_finished") is True
    assert calls_b["n"] == 1
