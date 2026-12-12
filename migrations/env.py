"""Alembic environment. The database URL comes from settings unless overridden."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from backend.application.use_cases.exports import models as export_models  # noqa: F401
from backend.domain.approvals import models as approval_models  # noqa: F401
from backend.domain.audit import models as audit_models  # noqa: F401
from backend.domain.auth import models as auth_models  # noqa: F401
from backend.domain.checklists import models as checklist_models  # noqa: F401
from backend.domain.clients import models as client_models  # noqa: F401
from backend.domain.documents import models as document_models  # noqa: F401
from backend.domain.exceptions import models as exception_models  # noqa: F401
from backend.domain.followups import models as followup_models  # noqa: F401
from backend.domain.idempotency import models as idempotency_models  # noqa: F401
from backend.domain.identity import models as identity_models  # noqa: F401
from backend.domain.integrations import models as integration_models  # noqa: F401
from backend.domain.metrics import models as metric_models  # noqa: F401
from backend.domain.queue import models as queue_models  # noqa: F401
from backend.infrastructure.config import get_settings
from backend.infrastructure.database.base import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

if not config.get_main_option("sqlalchemy.url"):
    config.set_main_option("sqlalchemy.url", get_settings().database_url_sync)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
