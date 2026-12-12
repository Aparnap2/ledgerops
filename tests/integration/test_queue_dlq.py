"""Queue foundation: retries with correlation propagation, DLQ, healthcheck."""

import uuid

import pytest
import structlog
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from tests.support import app_engine_url

from apps.worker.celery_app import app
from apps.worker.dlq import configure_dlq, record_dead_letter
from apps.worker.healthcheck import check_worker

pytestmark = pytest.mark.integration

executions: list[str | None] = []


@app.task(bind=True, name="ledgerops.test.poison")
def poison(self, tenant_id: str) -> None:  # type: ignore[no-untyped-def]
    bindings = structlog.contextvars.get_contextvars()
    correlation = bindings.get("correlation_id")
    executions.append(correlation if isinstance(correlation, str) else None)
    raise RuntimeError("poison pill")


@pytest.fixture()
def dlq_database(test_database_url: URL):
    configure_dlq(app_engine_url(test_database_url).render_as_string(hide_password=False))
    yield
    configure_dlq(None)


@pytest.fixture()
def eager() -> None:
    previous = app.conf.task_always_eager
    app.conf.task_always_eager = True
    yield
    app.conf.task_always_eager = previous


def test_poison_task_retries_then_dead_letters(
    dlq_database: None, eager: None, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    executions.clear()
    structlog.contextvars.clear_contextvars()
    corr_id = f"corr-poison-{uuid.uuid4().hex[:8]}"
    structlog.contextvars.bind_contextvars(correlation_id=corr_id)
    try:
        result = poison.apply_async(kwargs={"tenant_id": seeded_user["tenant"]})
        with pytest.raises(RuntimeError, match="poison pill"):
            result.get(timeout=10)
    finally:
        structlog.contextvars.clear_contextvars()

    # 1 initial attempt + 3 retries, all under the same correlation id.
    assert executions == [corr_id] * 4

    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT tenant_id, correlation_id, attempts, exception_type, task_name "
                "FROM dead_letter_tasks WHERE correlation_id = :corr"
            ),
            {"corr": corr_id},
        ).one()
    engine.dispose()

    assert str(row.tenant_id) == seeded_user["tenant"]
    assert row.attempts == 4
    assert row.exception_type == "RuntimeError"
    assert row.task_name == "ledgerops.test.poison"

    # RLS: only the owning tenant can see the DLQ row through the app role.
    app_engine = create_engine(app_engine_url(test_database_url))
    with app_engine.connect() as conn, conn.begin():
        conn.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"),
            {"t": seeded_user["tenant"]},
        )
        visible = conn.execute(
            text("SELECT count(*) FROM dead_letter_tasks WHERE correlation_id = :corr"),
            {"corr": corr_id},
        ).scalar_one()
    app_engine.dispose()
    assert visible == 1


def test_record_dead_letter_without_tenant_fails_closed(dlq_database: None) -> None:
    # System tasks have no tenant; RLS rejects the insert and the writer
    # reports failure instead of raising into the signalling path.
    written = record_dead_letter(
        tenant_id=None,
        task_name="ledgerops.health.ping",
        celery_task_id="test-task-1",
        correlation_id="corr-system",
        trace_id=None,
        args=[],
        kwargs={},
        exception=RuntimeError("boom"),
        attempts=4,
    )
    assert written is False


class _FakeInspect:
    def __init__(self, ping_result: dict[str, object]) -> None:
        self._ping_result = ping_result

    def ping(self) -> dict[str, object]:
        return self._ping_result


def test_healthcheck_reports_workers() -> None:
    assert check_worker(inspect_obj=_FakeInspect({})) == {"ok": False, "workers": []}
    result = check_worker(inspect_obj=_FakeInspect({"celery@host1": {"pong": True}}))
    assert result == {"ok": True, "workers": ["celery@host1"]}
