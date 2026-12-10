"""Dead-letter queue records for exhausted tasks."""

import uuid

from sqlalchemy import ForeignKey, Index, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.infrastructure.database.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin


class DeadLetterTask(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "dead_letter_tasks"
    __table_args__ = (
        Index("idx_dead_letter_tenant_created", "tenant_id", "created_at"),
        Index("idx_dead_letter_correlation", "correlation_id"),
    )

    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tenants.id", ondelete="SET NULL")
    )
    task_name: Mapped[str] = mapped_column(Text, nullable=False)
    celery_task_id: Mapped[str] = mapped_column(Text, nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(Text)
    trace_id: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[str | None] = mapped_column(Text)
    exception_type: Mapped[str | None] = mapped_column(Text)
    exception_message: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
