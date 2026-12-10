"""Typed application settings loaded from environment and .env."""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    environment: str = "local"
    log_level: str = "INFO"

    database_url: str = (
        "postgresql+asyncpg://ledgerops_app:ledgerops_app_local_dev@localhost:5434/ledgerops"
    )
    database_url_sync: str = (
        "postgresql+psycopg://ledgerops_owner:ledgerops_local_dev@localhost:5434/ledgerops"
    )
    redis_url: str = "redis://localhost:6381/0"

    app_database_user: str = "ledgerops_app"
    app_database_password: SecretStr = SecretStr("ledgerops_app_local_dev")

    s3_endpoint_url: str = "http://localhost:9002"
    s3_access_key_id: str = "ledgerops"
    s3_secret_access_key: SecretStr = SecretStr("ledgerops_local_dev")
    s3_bucket: str = "ledgerops-documents"
    s3_region: str = "us-east-1"

    service_name: str = "ledgerops-api"
    service_version: str = "0.1.0"
    otel_traces_exporter: str = "none"  # none | console | otlp
    otel_exporter_otlp_endpoint: str | None = None

    web_origin: str = "http://localhost:3000"
    cookie_secure: bool = False
    cookie_domain: str | None = None
    refresh_token_grace_seconds: int = 10

    jwt_secret: SecretStr = SecretStr("local-dev-only-not-a-real-secret")
    jwt_issuer: str = "ledgerops"
    jwt_audience: str = "ledgerops-api"
    access_token_ttl_seconds: int = 900
    refresh_token_ttl_seconds: int = 604800


@lru_cache
def get_settings() -> Settings:
    return Settings()
