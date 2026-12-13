"""Typed application settings loaded from environment and .env."""

from functools import lru_cache
from typing import Literal, Self

from pydantic import SecretStr, field_validator, model_validator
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
    storage_backend: str = "local"  # local | s3
    max_document_bytes: int = 25 * 1024 * 1024
    gmail_api_base_url: str = "http://localhost:3001"
    extraction_fixture_path: str | None = None  # stub extractor fixtures (T-2.3)
    ai_provider: Literal["stub", "openrouter"] = "stub"  # stub is the acceptance baseline
    openrouter_api_key: SecretStr | None = None
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    model_name: str = ""  # env MODEL_NAME; required when ai_provider=openrouter
    ai_timeout_seconds: int = 60
    # OCR provider for the openrouter PDF path. Default stays tesseract;
    # liteparse is an opt-in spike (see docs/LITEPARSE_SPIKE.md).
    ocr_provider: Literal["tesseract", "liteparse"] = "tesseract"
    liteparse_backend: Literal["tesseract", "ocria-nano"] = "tesseract"
    imap_host: str | None = None
    imap_port: int = 993
    imap_username: str | None = None
    imap_password: SecretStr | None = None
    imap_mailbox: str = "INBOX"
    email_poll_limit: int = 10
    local_storage_root: str = ".data/storage"

    service_name: str = "ledgerops-api"
    service_version: str = "0.1.0"
    otel_traces_exporter: str = "none"  # none | console | otlp
    otel_exporter_otlp_endpoint: str | None = None
    # Ops kill switch (T-6.3, env PROCESSING_PAUSED): when true the
    # classify/extract worker task acks without claiming the run, so runs
    # stay QUEUED and resume on redelivery after the pause is lifted.
    # Uploads/intake are unaffected.
    processing_paused: bool = False
    # Retention window for application logs (days). Documented ops setting
    # only -- enforcement is the platform log collector/rotation policy,
    # not application code (see observability module docstring, T-6.3).
    log_retention_days: int = 30
    # /metrics scrape token (env METRICS_TOKEN, Stage 2). When set, the API
    # /metrics endpoint requires ``Authorization: Bearer <token>`` or
    # ``X-Metrics-Token``; unset/empty keeps the local unauthenticated default.
    metrics_token: SecretStr | None = None
    # Worker-process Prometheus endpoint port (env WORKER_METRICS_PORT).
    # 0 disables it (default). The worker registry holds the provider-cost
    # counter and DLQ increments that only exist in worker-process memory.
    worker_metrics_port: int = 0

    web_origin: str = "http://localhost:3000"
    cookie_secure: bool = False
    cookie_domain: str | None = None
    refresh_token_grace_seconds: int = 10

    jwt_secret: SecretStr = SecretStr("local-dev-only-not-a-real-secret")
    jwt_issuer: str = "ledgerops"
    jwt_audience: str = "ledgerops-api"
    access_token_ttl_seconds: int = 900
    refresh_token_ttl_seconds: int = 604800

    @field_validator("environment", mode="before")
    @classmethod
    def _normalise_environment(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("openrouter_base_url")
    @classmethod
    def _validate_openrouter_base_url(cls, value: str) -> str:
        """Provider egress guard: https only, no userinfo/query/fragment,
        host allowlisted to openrouter.ai (Gate V review F1/F5)."""
        from urllib.parse import urlsplit

        parsed = urlsplit(value.strip())
        if (
            parsed.scheme != "https"
            or parsed.hostname != "openrouter.ai"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "OPENROUTER_BASE_URL must be an https://openrouter.ai URL "
                "without credentials, query, or fragment"
            )
        return value.strip().rstrip("/")

    @model_validator(mode="after")
    def _require_secure_production_config(self) -> Self:
        """Fail fast in production on insecure cookie/origin/secret config.

        Local development defaults (plain HTTP, dev JWT secret) are fine
        locally; in production they are startup errors, not warnings.
        """
        if self.environment != "production":
            return self
        problems: list[str] = []
        if not self.cookie_secure:
            problems.append("COOKIE_SECURE must be true when ENVIRONMENT=production")
        if not self.web_origin.startswith("https://"):
            problems.append("WEB_ORIGIN must be an https:// origin in production")
        if self.cookie_domain is not None and (
            "://" in self.cookie_domain
            or ":" in self.cookie_domain
            or "localhost" in self.cookie_domain
        ):
            problems.append(
                "COOKIE_DOMAIN must be a bare production domain (no scheme, port or localhost)"
            )
        if self.jwt_secret.get_secret_value() == _INSECURE_JWT_SECRET:
            problems.append("JWT_SECRET must be changed from the development default in production")
        if self.ai_provider == "openrouter":
            if self.openrouter_api_key is None or not self.openrouter_api_key.get_secret_value():
                problems.append(
                    "OPENROUTER_API_KEY is required in production when AI_PROVIDER=openrouter"
                )
            if not self.model_name.strip():
                problems.append("MODEL_NAME must name an explicit provider model in production")
            if self.model_name.strip() in {"openrouter/free", "free"}:
                problems.append(
                    "MODEL_NAME must be a pinned model (not the moving openrouter/free alias) in production"
                )
        if problems:
            raise ValueError("Insecure production configuration: " + "; ".join(problems))
        return self


_INSECURE_JWT_SECRET = "local-dev-only-not-a-real-secret"  # noqa: S105 - known dev default, rejected in production


@lru_cache
def get_settings() -> Settings:
    return Settings()
