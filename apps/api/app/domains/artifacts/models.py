import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class LinkedSession(Base):
    """Explicitly linked agent session; unlinked sessions cannot upload transcripts."""

    __tablename__ = "linked_agent_sessions"
    __table_args__ = (UniqueConstraint("bridge_id", "session_key", name="uq_linked_session_key"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    bridge_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bridges.id", ondelete="CASCADE"), nullable=False, index=True
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    session_key: Mapped[str] = mapped_column(String(240), nullable=False)
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    unlinked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Artifact(Base):
    """Private object metadata. Blob bytes never live in the relational database."""

    __tablename__ = "artifacts"
    __table_args__ = (
        UniqueConstraint("bridge_id", "client_event_id", name="uq_artifacts_bridge_event"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    bridge_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bridges.id", ondelete="CASCADE"), nullable=False
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    linked_session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("linked_agent_sessions.id", ondelete="SET NULL"), nullable=True
    )
    client_event_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    artifact_type: Mapped[str] = mapped_column(String(32), nullable=False)
    object_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
