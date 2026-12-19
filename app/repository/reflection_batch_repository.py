import hashlib
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.model import Base, ReflectionRequest, Topic


class ReflectionBatchRepository:
    """Session-scoped PostgreSQL advisory lock for one room reflection run."""

    _LOCK_NAMESPACE = b"nodexr-reflection-batch"

    @classmethod
    def lock_key(cls, room_id: UUID) -> int:
        digest = hashlib.blake2b(
            cls._LOCK_NAMESPACE + room_id.bytes,
            digest_size=8,
        ).digest()
        return int.from_bytes(digest, byteorder="big", signed=True)

    def try_acquire_room_lock(self, db: Session, *, room_id: UUID) -> bool:
        connection = db.connection(
            execution_options={"isolation_level": "AUTOCOMMIT"},
        )
        return bool(connection.scalar(select(func.pg_try_advisory_lock(self.lock_key(room_id)))))

    def release_room_lock(self, db: Session, *, room_id: UUID) -> bool:
        connection = db.connection()
        return bool(connection.scalar(select(func.pg_advisory_unlock(self.lock_key(room_id)))))

    @staticmethod
    def enqueue(
        db: Session, *, room_id: UUID, request_id: UUID, topic_id: UUID | None, reason: str
    ) -> None:
        """방 잠금을 소유한 트랜잭션에 추가한다. 처리 후 재전송도 무시한다."""
        request = db.get(ReflectionRequest, (room_id, request_id))
        if request:
            if (request.topic_id, request.reason) != (topic_id, reason):
                raise ValueError("요청 ID가 다른 요청에 사용되었습니다.")
            return
        if topic_id is not None:
            topic = db.get(Topic, topic_id)
            if not topic or topic.room_id != room_id:
                raise ValueError("다른 방의 Topic입니다.")
        db.add(
            ReflectionRequest(
                room_id=room_id, request_id=request_id, topic_id=topic_id, reason=reason
            )
        )
        db.flush()

    @staticmethod
    def pending(db: Session) -> list[ReflectionRequest]:
        # #80은 별도 브랜치다. 연동 시 관측과 요청 키를 맞춰 재시작 후에도 한 번만 소비한다.
        observations = Base.metadata.tables.get("topic_observations")
        if observations is not None:
            col = observations.c
            stmt = (
                select(col.room_id, col.utterance_id, col.reflection_topic_id)
                .join(
                    Topic,
                    (Topic.topic_id == col.reflection_topic_id) & (Topic.room_id == col.room_id),
                )
                .where(
                    col.reflection_topic_id.is_not(None),
                    ~select(ReflectionRequest.request_id)
                    .where(
                        ReflectionRequest.room_id == col.room_id,
                        ReflectionRequest.request_id == col.utterance_id,
                    )
                    .exists(),
                )
                .limit(200)
            )
            for room, key, topic in db.execute(stmt):
                db.execute(
                    insert(ReflectionRequest)
                    .values(room_id=room, request_id=key, topic_id=topic, reason="unresolved_shift")
                    .on_conflict_do_nothing()
                )
        return list(
            db.scalars(
                select(ReflectionRequest)
                .where(ReflectionRequest.processed_at.is_(None))
                .order_by(ReflectionRequest.created_at)
            )
        )

    @staticmethod
    def complete(db: Session, room_id: UUID, request_ids: list[UUID]) -> None:
        db.execute(
            update(ReflectionRequest)
            .where(
                ReflectionRequest.room_id == room_id,
                ReflectionRequest.request_id.in_(request_ids),
                ReflectionRequest.processed_at.is_(None),
            )
            .values(processed_at=func.now())
        )
