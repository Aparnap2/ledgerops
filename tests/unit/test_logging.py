import pytest

from backend.infrastructure.logging import REDACTED, redact_value

pytestmark = pytest.mark.unit


def test_sensitive_keys_are_redacted_recursively() -> None:
    payload = {
        "user": {"email": "a@example.com", "password": "hunter2"},
        "authorization": "Bearer abc.def",
        "headers": [{"x-api-key": "key-123"}],
        "safe": "visible",
    }

    cleaned = redact_value(payload)

    assert cleaned["user"]["password"] == REDACTED
    assert cleaned["user"]["email"] == "a@example.com"
    assert cleaned["authorization"] == REDACTED
    assert cleaned["headers"][0]["x-api-key"] == REDACTED
    assert cleaned["safe"] == "visible"


def test_bearer_token_is_scrubbed_from_free_text() -> None:
    cleaned = redact_value("upstream failed with Bearer abc123.def456")

    assert cleaned == f"upstream failed with Bearer {REDACTED}"
    assert "abc123" not in cleaned


def test_secret_values_are_not_returned_for_secretstr() -> None:
    from pydantic import SecretStr

    cleaned = redact_value({"jwt_secret": SecretStr("super-secret")})

    assert cleaned["jwt_secret"] == REDACTED
