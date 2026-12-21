from uuid import UUID, uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.model import (
    DesignFact,
    DesignFactUtteranceLink,
    MemoryEvent,
    SemanticMemory,
    Topic,
    Utterance,
)


class WorkingMemoryRepository:
    @staticmethod
    def sequence(db: Session, room_id: UUID) -> int:
        return (
            db.scalar(select(func.max(MemoryEvent.seq)).where(MemoryEvent.room_id == room_id)) or 0
        )

    @staticmethod
    def visible(
        db: Session, room_id: UUID, cutoff: int, *, history: bool = False, actions=None
    ) -> list[MemoryEvent]:
        stmt = (
            select(MemoryEvent)
            .where(
                MemoryEvent.room_id == room_id,
                MemoryEvent.seq <= cutoff,
                True if history else or_(MemoryEvent.until.is_(None), MemoryEvent.until > cutoff),
            )
            .order_by(MemoryEvent.seq.desc(), MemoryEvent.event_id)
        )
        if actions is not None:
            stmt = stmt.where(MemoryEvent.action.in_(actions))
        return list(db.scalars(stmt.execution_options(populate_existing=True)))

    @staticmethod
    def decision_cursor(db: Session, room_id: UUID) -> int:
        return (
            db.scalar(
                select(func.max(MemoryEvent.seq)).where(
                    MemoryEvent.room_id == room_id, MemoryEvent.action != "infer"
                )
            )
            or 0
        )

    @staticmethod
    def confirmations(db: Session, room_id: UUID, topic_id: UUID, kinds, limit: int):
        return list(
            db.scalars(
                select(DesignFact)
                .join(MemoryEvent, MemoryEvent.fact_id == DesignFact.design_fact_id)
                .where(
                    DesignFact.room_id == room_id,
                    MemoryEvent.room_id == room_id,
                    MemoryEvent.action == "approve",
                    MemoryEvent.until.is_(None),
                    DesignFact.status == "CONFIRMED",
                    DesignFact.fact_type.in_(kinds),
                )
                .order_by((DesignFact.topic_id == topic_id).desc(), MemoryEvent.seq.desc())
                .limit(limit)
            )
        )

    @staticmethod
    def source(db: Session, room_id: UUID, source_id: UUID) -> Utterance:
        source = db.scalar(
            select(Utterance)
            .join(Topic)
            .where(
                Utterance.room_id == room_id,
                Topic.room_id == room_id,
                Utterance.utterance_id == source_id,
            )
        )
        if not source or source.state == "SKIP":
            raise ValueError("유효한 같은 방의 출처 발화가 필요합니다.")
        return source

    @staticmethod
    def snapshot_batch(db: Session, room_id: UUID, seq: int, facts: list[DesignFact]) -> None:
        """Fact 수정 후에도 과거 순번에서 그때의 내용과 출처만 읽도록 한다."""
        by_id = {f.design_fact_id: f for f in facts if f.status != "CONFIRMED"}
        if not by_id:
            return
        db.flush()
        links = db.execute(
            select(DesignFactUtteranceLink.design_fact_id, Utterance.utterance_id)
            .join(Utterance)
            .where(
                DesignFactUtteranceLink.design_fact_id.in_(by_id),
                DesignFactUtteranceLink.link_role == "SOURCE",
                Utterance.room_id == room_id,
            )
            .order_by(Utterance.created_at, Utterance.utterance_id)
        )
        sources = {key: [] for key in by_id}
        for key, uid in links:
            sources[key].append(str(uid))
        for old in db.scalars(
            select(MemoryEvent).where(
                MemoryEvent.room_id == room_id,
                MemoryEvent.fact_id.in_(by_id),
                MemoryEvent.action == "batch",
                MemoryEvent.until.is_(None),
            )
        ):
            old.until = seq
        for key, fact in by_id.items():
            db.add(
                MemoryEvent(
                    room_id=room_id,
                    seq=seq,
                    event_id=uuid4(),
                    proposal_id=key,
                    version=0,
                    action="batch",
                    status=fact.status.value,
                    fact_id=key,
                    topic_id=fact.topic_id,
                    source_ids=sources[key],
                    claim={
                        "target": fact.target_scope or "",
                        "dimension": fact.design_dimension or "",
                        "condition": "",
                        "value": fact.content,
                        "unit": "",
                        "kind": fact.fact_type.value,
                    },
                )
            )

    @staticmethod
    def retire(db: Session, event: MemoryEvent, seq: int) -> None:
        event.until = seq
        fact = db.get(DesignFact, event.fact_id)
        if fact is None or fact.room_id != event.room_id:
            raise ValueError("결정과 방이 일치하지 않습니다.")
        fact.status = "SUPERSEDED"
        if fact.semantic_memory_id:
            memory = db.get(SemanticMemory, fact.semantic_memory_id)
            if memory and memory.room_id == event.room_id:
                memory.status = "SUPERSEDED"

    @staticmethod
    def pending_confirmations(
        db: Session, room_id: UUID | None = None, topics: list[UUID] | None = None
    ):
        stmt = (
            select(DesignFact)
            .join(MemoryEvent, MemoryEvent.fact_id == DesignFact.design_fact_id)
            .where(
                MemoryEvent.action == "approve",
                MemoryEvent.until.is_(None),
                MemoryEvent.room_id == DesignFact.room_id,
                DesignFact.status == "CONFIRMED",
                DesignFact.semantic_memory_id.is_(None),
            )
        )
        if room_id is not None:
            stmt = stmt.where(DesignFact.room_id == room_id)
        if topics is not None:
            stmt = stmt.where(DesignFact.topic_id.in_(topics))
        return list(db.scalars(stmt))

    @staticmethod
    def project_confirmations(db: Session, facts: list[DesignFact]) -> None:
        for fact in facts:
            memory = SemanticMemory(
                room_id=fact.room_id,
                topic_id=fact.topic_id,
                memory_type=fact.fact_type.value,
                status="ACTIVE",
                content=fact.content,
                embedding=fact.embedding,
                target_scope=fact.target_scope,
                design_dimension=fact.design_dimension,
            )
            db.add(memory)
            db.flush()
            fact.semantic_memory_id = memory.semantic_memory_id
