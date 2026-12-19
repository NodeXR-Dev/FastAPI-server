"""Immutable online routing observations, separate from batch topic reassignment."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TopicObservation(Base):
    __tablename__ = "topic_observations"

    # Room row lock serializes inserts. PostgreSQL transaction timestamps alone
    # cannot order requests that waited for the same lock.
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    room_id: Mapped[UUID] = mapped_column(ForeignKey("rooms.room_id"))
    utterance_id: Mapped[UUID] = mapped_column(
        ForeignKey("utterances.utterance_id"), unique=True
    )
    primary_id: Mapped[UUID] = mapped_column(ForeignKey("topics.topic_id"))
    active_id: Mapped[UUID] = mapped_column(ForeignKey("topics.topic_id"))
    reply_to: Mapped[UUID | None] = mapped_column(ForeignKey("utterances.utterance_id"))
    related_ids: Mapped[list[str]] = mapped_column(JSON)
    context: Mapped[dict] = mapped_column(JSON)
    reflection_topic_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("topics.topic_id")
    )
    transition: Mapped[str] = mapped_column(String(16))
    similarity: Mapped[float] = mapped_column(Float)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (Index("ix_topic_observations_room_seq", "room_id", "seq"),)
