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
