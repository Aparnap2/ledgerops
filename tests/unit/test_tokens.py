import uuid
from datetime import UTC, datetime, timedelta

import pytest

from backend.application.security.tokens import (
    TokenError,
    create_access_token,
    decode_access_token,
    digest_refresh_token,
    new_refresh_token,
)
from backend.infrastructure.config import Settings

pytestmark = pytest.mark.unit


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


def test_refresh_tokens_are_unique_and_stored_as_sha256() -> None:
    raw_a, hash_a = new_refresh_token()
    raw_b, hash_b = new_refresh_token()

    assert raw_a != raw_b
    assert hash_a != hash_b
    assert len(hash_a) == 64
    assert hash_a == digest_refresh_token(raw_a)
    assert raw_a not in hash_a


def test_access_token_roundtrip_carries_identity() -> None:
    settings = _settings()
    user_id, session_id = uuid.uuid4(), uuid.uuid4()

    token, expires_at = create_access_token(
        settings, user_id=user_id, session_id=session_id, tenant_id=None, role=None
    )
    claims = decode_access_token(settings, token)

    assert claims["sub"] == str(user_id)
    assert claims["sid"] == str(session_id)
    assert claims["typ"] == "access"
    assert claims["tid"] is None
    assert expires_at > datetime.now(UTC)


def test_expired_token_is_rejected() -> None:
    settings = _settings()
    past = datetime.now(UTC) - timedelta(hours=2)

    token, _ = create_access_token(
        settings,
        user_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        tenant_id=None,
        role=None,
        now=past,
    )

    with pytest.raises(TokenError):
        decode_access_token(settings, token)


def test_token_signed_for_another_audience_is_rejected() -> None:
    minted = _settings(jwt_audience="some-other-api")
    verifier = _settings()

    token, _ = create_access_token(
        minted, user_id=uuid.uuid4(), session_id=uuid.uuid4(), tenant_id=None, role=None
    )

    with pytest.raises(TokenError):
        decode_access_token(verifier, token)


def test_tampered_token_is_rejected() -> None:
    settings = _settings()
    token, _ = create_access_token(
        settings, user_id=uuid.uuid4(), session_id=uuid.uuid4(), tenant_id=None, role=None
    )

    with pytest.raises(TokenError):
        decode_access_token(settings, f"{token[:-3]}abc")
