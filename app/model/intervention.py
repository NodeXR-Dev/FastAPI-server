from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Intervention(Base):
    __tablename__ = "interventions"
    __table_args__ = (
        UniqueConstraint(
            "room_id",
            "user_id",
            "utterance_id",
            "fact_id",
            "version",
            "kind",
            name="uq_intervention_event",
        ),
        Index("ix_intervention_due", "state", "due"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    room_id: Mapped[UUID] = mapped_column(ForeignKey("rooms.room_id"))
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.user_id"))
    fact_id: Mapped[UUID] = mapped_column(ForeignKey("design_facts.design_fact_id"))
    utterance_id: Mapped[UUID] = mapped_column(ForeignKey("utterances.utterance_id"))
    version: Mapped[int]
    kind: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(String(40))
    state: Mapped[str] = mapped_column(String(16))
    due: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sent: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    guide_id: Mapped[UUID]
    attempts: Mapped[list] = mapped_column(JSON)
    feedback: Mapped[list] = mapped_column(JSON)
