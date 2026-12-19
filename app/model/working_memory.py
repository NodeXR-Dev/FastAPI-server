"""발화의 해석과 방장의 명시적 결정을 구별하는 방별 이력."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class MemoryEvent(Base):
    __tablename__ = "memory_events"
    __table_args__ = (
        Index("ix_memory_room_order", "room_id", "seq"),
        Index("ix_memory_room_proposal", "room_id", "proposal_id"),
    )

    room_id: Mapped[UUID] = mapped_column(ForeignKey("rooms.room_id"), primary_key=True)
    event_id: Mapped[UUID] = mapped_column(primary_key=True)
    seq: Mapped[int]
    until: Mapped[int | None]
    proposal_id: Mapped[UUID]
    actor_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.user_id"))
    version: Mapped[int]
    action: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32))
    fact_id: Mapped[UUID | None] = mapped_column(ForeignKey("design_facts.design_fact_id"))
    topic_id: Mapped[UUID | None] = mapped_column(ForeignKey("topics.topic_id"))
    source_ids: Mapped[list[str]] = mapped_column(JSON)
    claim: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReflectionRequest(Base):
    __tablename__ = "reflection_requests"
    __table_args__ = (Index("ix_reflection_pending", "processed_at", "room_id"),)

    room_id: Mapped[UUID] = mapped_column(ForeignKey("rooms.room_id"), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    topic_id: Mapped[UUID | None] = mapped_column(ForeignKey("topics.topic_id"))
    reason: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
