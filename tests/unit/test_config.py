import pytest
from pydantic import SecretStr

from backend.infrastructure.config import Settings

pytestmark = pytest.mark.unit


def test_defaults_are_local_and_safe() -> None:
    settings = Settings(_env_file=None)

    assert settings.environment == "local"
    assert settings.jwt_secret.get_secret_value().startswith("local-dev")
    assert settings.database_url.startswith("postgresql+asyncpg://")


def test_env_values_override_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://user:pass@db:5432/app")
    monkeypatch.setenv("JWT_SECRET", "env-secret")

    settings = Settings(_env_file=None)

    assert settings.environment == "test"
    assert settings.database_url.endswith("@db:5432/app")
    assert isinstance(settings.jwt_secret, SecretStr)
    assert settings.jwt_secret.get_secret_value() == "env-secret"


def test_production_requires_secure_cookies() -> None:
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="COOKIE_SECURE must be true"):
        Settings(
            _env_file=None,
            environment="production",
            cookie_secure=False,
            web_origin="https://app.example.com",
            jwt_secret="a-real-production-secret-value",
        )


def test_production_requires_https_origin_and_real_jwt_secret() -> None:
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="WEB_ORIGIN must be an https"):
        Settings(
            _env_file=None,
            environment="production",
            cookie_secure=True,
            web_origin="http://app.example.com",
            jwt_secret="a-real-production-secret-value",
        )
    with pytest.raises(ValidationError, match="JWT_SECRET must be changed"):
        Settings(
            _env_file=None,
            environment="production",
            cookie_secure=True,
            web_origin="https://app.example.com",
        )


def test_production_valid_config_passes() -> None:
    settings = Settings(
        _env_file=None,
        environment="production",
        cookie_secure=True,
        web_origin="https://app.example.com",
        cookie_domain="example.com",
        jwt_secret="a-real-production-secret-value",
    )
    assert settings.environment == "production"
    assert settings.cookie_secure is True


def test_local_defaults_are_not_validated() -> None:
    settings = Settings(_env_file=None, environment="local")
    assert settings.cookie_secure is False
