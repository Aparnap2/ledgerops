import pytest
from fastapi.testclient import TestClient

from apps.api.main import create_app

pytestmark = pytest.mark.unit


def test_not_found_uses_error_envelope() -> None:
    with TestClient(create_app()) as client:
        response = client.get("/does-not-exist", headers={"X-Request-ID": "req-404"})

    body = response.json()
    assert response.status_code == 404
    assert body["error"]["code"] == "NOT_FOUND"
    assert body["error"]["request_id"] == "req-404"
    assert set(body["error"]) == {"code", "message", "request_id", "details"}


def test_validation_error_uses_error_envelope() -> None:
    app = create_app()

    @app.get("/_test/echo")
    async def echo(q: int) -> dict[str, int]:
        return {"q": q}

    with TestClient(app) as client:
        response = client.get("/_test/echo")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_unhandled_exception_does_not_leak_details() -> None:
    app = create_app()

    @app.get("/_test/boom")
    async def boom() -> None:
        raise RuntimeError("secret internal detail")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/_test/boom")

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert "secret internal detail" not in response.text
