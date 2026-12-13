"""Unit tests for Stage-2 /metrics token gate and worker metrics server.

Drives ``MetricsMiddleware`` as a raw ASGI app with fake scopes (no
network, no server) following the patterns in test_observability*.py.
"""

import asyncio
import json

import prometheus_client
import pytest
from prometheus_client import REGISTRY
from starlette.types import Message, Receive, Scope, Send

from backend.infrastructure import observability
from backend.infrastructure.config import Settings
from backend.infrastructure.observability import (
    MetricsMiddleware,
    start_worker_metrics_server,
)

pytestmark = pytest.mark.unit

_TOKEN = "test-metrics-token"


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


def _scope(
    *,
    path: str = "/metrics",
    method: str = "GET",
    headers: dict[str, str] | None = None,
) -> Scope:
    return {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (name.lower().encode("latin-1"), value.encode("latin-1"))
            for name, value in (headers or {}).items()
        ],
        "client": ("testclient", 12345),
        "server": ("testserver", 80),
    }


def _install_settings(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setattr(observability, "get_settings", lambda: settings)


def _drive(
    monkeypatch: pytest.MonkeyPatch,
    *,
    settings: Settings,
    scope: Scope,
) -> tuple[list[Message], list[Scope], list[object]]:
    """Run MetricsMiddleware once; return (sent messages, app calls, refresh calls)."""
    _install_settings(monkeypatch, settings)
    app_calls: list[Scope] = []
    refresh_calls: list[object] = []

    async def _app(app_scope: Scope, _receive: Receive, send: Send) -> None:
        app_calls.append(app_scope)
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [[b"content-type", b"text/plain"]],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    def _fake_refresh(*args: object, **kwargs: object) -> dict[str, float]:
        refresh_calls.append((args, kwargs))
        return {"dlq_depth": 0.0, "processing_runs_queued": 0.0, "processing_runs_running": 0.0}

    monkeypatch.setattr(observability, "refresh_ops_metrics", _fake_refresh)

    sent: list[Message] = []

    async def _receive() -> Message:
        return {"type": "http.request", "body": b""}

    async def _send(message: Message) -> None:
        sent.append(message)

    middleware = MetricsMiddleware(_app)
    asyncio.run(middleware(scope, _receive, _send))
    return sent, app_calls, refresh_calls


def _status_and_body(sent: list[Message]) -> tuple[int, bytes]:
    status = 0
    body = b""
    for message in sent:
        if message["type"] == "http.response.start":
            status = int(message["status"])
        elif message["type"] == "http.response.body":
            body = bytes(message.get("body", b""))
    return status, body


def test_settings_token_and_worker_port_defaults_and_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings()
    assert settings.metrics_token is None
    assert settings.worker_metrics_port == 0

    monkeypatch.setenv("METRICS_TOKEN", _TOKEN)
    monkeypatch.setenv("WORKER_METRICS_PORT", "9104")
    from_env = Settings(_env_file=None)
    assert from_env.metrics_token is not None
    assert from_env.metrics_token.get_secret_value() == _TOKEN
    assert from_env.worker_metrics_port == 9104


def test_metrics_token_unset_passes_through(monkeypatch: pytest.MonkeyPatch) -> None:
    sent, app_calls, refresh_calls = _drive(monkeypatch, settings=_settings(), scope=_scope())
    status, body = _status_and_body(sent)
    assert status == 200
    assert body == b"ok"
    assert len(app_calls) == 1
    assert len(refresh_calls) == 1


def test_metrics_token_correct_bearer_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    sent, app_calls, refresh_calls = _drive(
        monkeypatch,
        settings=_settings(metrics_token=_TOKEN),
        scope=_scope(headers={"Authorization": f"Bearer {_TOKEN}"}),
    )
    status, _body = _status_and_body(sent)
    assert status == 200
    assert len(app_calls) == 1
    assert len(refresh_calls) == 1


def test_metrics_token_correct_x_token_header_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    sent, app_calls, _refresh_calls = _drive(
        monkeypatch,
        settings=_settings(metrics_token=_TOKEN),
        scope=_scope(headers={"X-Metrics-Token": _TOKEN}),
    )
    status, _body = _status_and_body(sent)
    assert status == 200
    assert len(app_calls) == 1


def test_metrics_token_wrong_bearer_is_401_and_app_not_called(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent, app_calls, refresh_calls = _drive(
        monkeypatch,
        settings=_settings(metrics_token=_TOKEN),
        scope=_scope(headers={"Authorization": "Bearer wrong-token"}),
    )
    status, body = _status_and_body(sent)
    assert status == 401
    assert json.loads(body) == {"error": "unauthorized"}
    assert app_calls == []
    assert refresh_calls == []


def test_metrics_token_missing_header_is_401_and_app_not_called(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent, app_calls, refresh_calls = _drive(
        monkeypatch,
        settings=_settings(metrics_token=_TOKEN),
        scope=_scope(),
    )
    status, body = _status_and_body(sent)
    assert status == 401
    assert json.loads(body) == {"error": "unauthorized"}
    assert app_calls == []
    assert refresh_calls == []


def test_metrics_token_wrong_x_header_is_401(monkeypatch: pytest.MonkeyPatch) -> None:
    sent, app_calls, _refresh_calls = _drive(
        monkeypatch,
        settings=_settings(metrics_token=_TOKEN),
        scope=_scope(headers={"X-Metrics-Token": "nope"}),
    )
    status, _body = _status_and_body(sent)
    assert status == 401
    assert app_calls == []


def test_token_gate_only_applies_to_metrics_path(monkeypatch: pytest.MonkeyPatch) -> None:
    # A non-/metrics request carries no headers and must not be gated
    # (and must not trigger the metrics refresh). The fake app answers
    # 200 directly; HTTP counting in `finally` uses route="unmatched".
    sent, app_calls, refresh_calls = _drive(
        monkeypatch,
        settings=_settings(metrics_token=_TOKEN),
        scope=_scope(path="/health"),
    )
    status, _body = _status_and_body(sent)
    assert status == 200
    assert len(app_calls) == 1
    assert refresh_calls == []


def test_start_worker_metrics_server_disabled_port_is_noop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[object, ...]] = []

    def _fake_start(*args: object, **kwargs: object) -> None:
        calls.append((args, kwargs))

    monkeypatch.setattr(prometheus_client, "start_http_server", _fake_start)
    refresh_calls: list[bool] = []
    monkeypatch.setattr(
        observability,
        "refresh_ops_metrics",
        lambda *a, **k: refresh_calls.append(True) or {},
    )
    monkeypatch.setattr(observability, "_worker_metrics_started", False)

    assert start_worker_metrics_server(0) is False
    assert start_worker_metrics_server(-1) is False
    assert calls == []
    assert refresh_calls == []


def test_start_worker_metrics_server_starts_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def _fake_start(*args: object, **kwargs: object) -> None:
        calls.append((args, kwargs))

    monkeypatch.setattr(prometheus_client, "start_http_server", _fake_start)
    refresh_calls: list[bool] = []
    monkeypatch.setattr(
        observability,
        "refresh_ops_metrics",
        lambda *a, **k: refresh_calls.append(True) or {},
    )
    monkeypatch.setattr(observability, "_worker_metrics_started", False)

    assert start_worker_metrics_server(9104) is True
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[0] == 9104
    assert kwargs.get("registry") is REGISTRY
    assert len(refresh_calls) == 1

    # Once-per-process guard: second call is a no-op.
    assert start_worker_metrics_server(9104) is False
    assert len(calls) == 1
    assert len(refresh_calls) == 1


def test_start_worker_metrics_server_failure_never_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(*args: object, **kwargs: object) -> None:
        raise OSError("address already in use")

    monkeypatch.setattr(prometheus_client, "start_http_server", _boom)
    monkeypatch.setattr(observability, "_worker_metrics_started", False)

    assert start_worker_metrics_server(9104) is False
    # Failed start does not trip the once-guard; flag stays unset.
    assert observability._worker_metrics_started is False
