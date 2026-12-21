from dataclasses import dataclass
from uuid import UUID

from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.model.enum import TopicStatus
from app.model.memory import DesignFact, Topic, Utterance
from app.model.room import Room
from app.model.topic_tracking import TopicObservation


@dataclass(frozen=True)
class TopicMatch:
    topic: Topic
    similarity: float


class TopicRepository:
    def lock_room(self, db: Session, *, room_id: UUID) -> Room | None:
        return db.query(Room).filter(Room.room_id == room_id).with_for_update().first()

    def find_most_similar_active_topic(
        self,
        db: Session,
        *,
        room_id: UUID,
        embedding: list[float],
    ) -> TopicMatch | None:
        distance = Topic.centroid_embedding.cosine_distance(embedding)
        row = (
            db.query(Topic, distance.label("cosine_distance"))
            .filter(
                Topic.room_id == room_id,
                Topic.status == TopicStatus.ACTIVE,
                Topic.centroid_embedding.isnot(None),
            )
            .order_by(distance.asc(), Topic.created_at.asc())
            .first()
        )
        if row is None:
            return None

        topic, cosine_distance = row
        similarity = max(-1.0, min(1.0, 1.0 - float(cosine_distance)))
        return TopicMatch(topic=topic, similarity=similarity)

    def find_active_topics(
        self,
        db: Session,
        *,
        room_id: UUID,
    ) -> list[Topic]:
        """LLM에게 후보로 제시할 topic 목록. 생성 순서를 번호로 쓴다."""
        return list(
            db.query(Topic)
            .filter(Topic.room_id == room_id, Topic.status == TopicStatus.ACTIVE)
            .order_by(Topic.created_at.asc(), Topic.topic_id.asc())
            .all()
        )

    def create(
        self,
        db: Session,
        *,
        room_id: UUID,
        summary: str,
        centroid_embedding: list[float],
    ) -> Topic:
        topic = Topic(
            room_id=room_id,
            summary=summary,
            status=TopicStatus.ACTIVE,
            centroid_embedding=centroid_embedding,
        )
        db.add(topic)
        db.flush()
        return topic

    def count_linked_utterances(
        self,
        db: Session,
        *,
        topic_id: UUID,
    ) -> int:
        return int(
            db.query(func.count(Utterance.utterance_id))
            .filter(Utterance.topic_id == topic_id)
            .scalar()
            or 0
        )

    def update_centroid(
        self,
        db: Session,
        *,
        topic: Topic,
        centroid_embedding: list[float],
    ) -> Topic:
        topic.centroid_embedding = centroid_embedding
        db.flush()
        return topic

    def find_by_ids(
        self,
        db: Session,
        *,
        room_id: UUID,
        topic_ids: list[UUID],
    ) -> list[Topic]:
        if not topic_ids:
            return []
        stmt = (
            select(Topic)
            .where(
                Topic.room_id == room_id,
                Topic.topic_id.in_(topic_ids),
            )
            .order_by(Topic.created_at.asc(), Topic.topic_id.asc())
        )
        return list(db.scalars(stmt).all())

    def find_utterance_embeddings(
        self,
        db: Session,
        *,
        room_id: UUID,
        topic_id: UUID,
    ) -> list[list[float]]:
        stmt = (
            select(Utterance.embedding)
            .where(
                Utterance.room_id == room_id,
                Utterance.topic_id == topic_id,
                Utterance.embedding.isnot(None),
            )
            .order_by(Utterance.created_at.asc(), Utterance.utterance_id.asc())
        )
        if settings.TOPIC_TRACKING_ENABLED:
            stmt = stmt.where(self._centroid_input())
        return [list(value) for value in db.scalars(stmt).all()]

    def update_summary_and_centroid(
        self,
        db: Session,
        *,
        topic: Topic,
        summary: str,
        centroid_embedding: list[float] | None,
    ) -> Topic:
        topic.summary = summary
        if centroid_embedding is not None:
            topic.centroid_embedding = centroid_embedding
        db.flush()
        return topic

    def tracking_candidates(self, db, *, room_id):
        # Refresh after acquiring the room lock, even after an optimistic read.
        stmt = (
            select(Topic)
            .where(Topic.room_id == room_id, Topic.status == TopicStatus.ACTIVE)
            .order_by(Topic.created_at, Topic.topic_id)
            .execution_options(populate_existing=True)
        )
        return list(db.scalars(stmt))

    def provisional(self, db, *, room_id, topic_id):
        """현재 창에서만 미확정 UUID를 재사용한다. 한 번 승격한 주제는 다시 열지 않는다."""
        return db.scalar(
            select(Topic).where(
                Topic.room_id == room_id,
                Topic.topic_id == topic_id,
                Topic.status == TopicStatus.CLOSED,
                Topic.centroid_embedding.is_(None),
                ~select(TopicObservation.seq)
                .where(
                    TopicObservation.primary_id == topic_id,
                    TopicObservation.transition.not_in(("pending", "response")),
                )
                .exists(),
            )
        )

    def create_provisional(self, db, *, room_id, summary):
        # 단발 발화도 독립된 FK를 갖되 확정 전에는 ACTIVE 검색/배치 중심에서 제외한다.
        topic = Topic(room_id=room_id, summary=summary, status=TopicStatus.CLOSED)
        db.add(topic)
        db.flush()
        return topic

    def recent_observations(self, db: Session, *, room_id: UUID, limit: int):
        """Read only focus-bearing turns. Acknowledgements never advance the clock."""

        rows = db.execute(
            select(TopicObservation, Utterance.embedding)
            .join(Utterance, TopicObservation.utterance_id == Utterance.utterance_id)
            .where(
                TopicObservation.room_id == room_id,
                Utterance.room_id == room_id,
                TopicObservation.transition.not_in(("response", "command")),
                Utterance.embedding.isnot(None),
            )
            .order_by(TopicObservation.seq.desc())
            .limit(limit)
        ).all()
        return list(reversed(rows))

    def observe(
        self,
        db: Session,
        *,
        room_id: UUID,
        utterance_id: UUID,
        context: dict,
        observed_at,
        reply_to: UUID | None = None,
    ) -> None:

        # A unique observation doubles as a durable request for #83. The consumer
        # can deduplicate by utterance_id without sending a notification here.
        reflection = None
        if context["transition"] == "shift":
            conflict = (
                select(DesignFact.design_fact_id)
                .where(
                    DesignFact.room_id == room_id,
                    DesignFact.topic_id == context["previous_id"],
                    DesignFact.fact_type == "CONFLICT",
                    DesignFact.status == "ACTIVE",
                )
                .limit(1)
            )
            if db.scalar(conflict) is not None:
                reflection = context["previous_id"]
        db.add(
            TopicObservation(
                context=jsonable_encoder(context),
                reflection_topic_id=reflection,
                room_id=room_id,
                utterance_id=utterance_id,
                primary_id=context["primary_id"],
                active_id=context["active_id"],
                reply_to=reply_to,
                related_ids=[str(topic_id) for topic_id in context["related_ids"]],
                transition=context["transition"],
                similarity=context["similarity"],
                observed_at=observed_at,
            )
        )
        db.flush()

    @staticmethod
    def _centroid_input():
        return (
            ~select(TopicObservation.seq)
            .where(
                TopicObservation.utterance_id == Utterance.utterance_id,
                TopicObservation.transition.in_(("pending", "command", "response")),
            )
            .exists()
        )

    def count_centroid_samples(
        self, db: Session, *, room_id: UUID, topic_id: UUID
    ) -> int:
        return (
            db.scalar(
                select(func.count(Utterance.utterance_id)).where(
                    Utterance.room_id == room_id,
                    Utterance.topic_id == topic_id,
                    Utterance.embedding.isnot(None),
                    self._centroid_input(),
                )
            )
            or 0
        )

    def observation(self, db, *, room_id, utterance_id):
        return db.scalar(
            select(TopicObservation).where(
                TopicObservation.room_id == room_id,
                TopicObservation.utterance_id == utterance_id,
            )
        )

    def search_context(self, db, *, room_id, utterance_id):
        """Resolve references for #81 only after the caller authorizes room access."""
        row = self.observation(db, room_id=room_id, utterance_id=utterance_id)
        if row is None:
            return None
        ids = [UUID(i) for i in row.context["search_ids"]]
        source_ids = [UUID(i) for i in row.context["candidate_utterance_ids"]]
        texts = db.scalars(
            select(Utterance.normalized_text).where(
                Utterance.room_id == room_id, Utterance.utterance_id.in_(source_ids)
            )
        )
        return ids, list(texts)

    def candidate_text(self, db, *, room_id, utterance_id):
        return db.scalar(
            select(Utterance.normalized_text).where(
                Utterance.room_id == room_id, Utterance.utterance_id == utterance_id
            )
        )
