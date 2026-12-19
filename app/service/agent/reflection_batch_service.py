import asyncio
import json
import re
from collections.abc import Callable
from datetime import datetime, timezone
from uuid import UUID, uuid4

from langsmith import trace
from sqlalchemy.orm import Session

from app.agent.node.reflection_batch_node import ReflectionBatchNode
from app.agent.schema.reflection_batch_schema import (
    BatchAnalysisResult,
    BatchContext,
    BatchFactRecord,
    BatchGraphEventRecord,
    BatchMemoryRecord,
    BatchTopicRecord,
    BatchUtteranceRecord,
    DedupComparison,
    DedupExistingFact,
    FactCandidate,
    FactDedupDecision,
    FactLinkCandidate,
    FactReference,
    PreparedFactDecision,
    PreparedReflection,
    ReflectionPersistenceResult,
    SemanticMemoryProposal,
    TopicResegmentResult,
    TopicSummaryProposal,
)
from app.agent.state.reflection_batch_state import BatchPlan
from app.core.config import settings
from app.core.logger import get_logger
from app.db.session import SessionLocal
from app.model.enum import (
    DesignFactLinkType,
    DesignFactType,
    SemanticMemoryType,
    TopicStatus,
)
from app.model.memory import DesignFact, Topic, Utterance
from app.repository.graph_repository import GraphRepository
from app.repository.memory_repository import MemoryRepository
from app.repository.topic_repository import TopicRepository
from app.repository.utterance_repository import UtteranceRepository
from app.repository.working_memory_repository import WorkingMemoryRepository
from app.service.utterance.embedding_service import EmbeddingService
from app.service.utterance.topic_routing_service import TopicRoutingService

logger = get_logger(__name__)


class StaleReflectionError(RuntimeError):
    """분석 중 결정 이력이 바뀌었으므로 입력부터 다시 읽어야 한다."""


class InvalidFactRelationshipError(ValueError):
    pass


class ReflectionBatchService:
    _GRAPH_EVENT_PAYLOAD_KEYS = {
        "interaction_type",
        "node_id",
        "node_type",
        "node_text",
        "created_node_id",
        "parent_node_id",
        "edge_id",
        "created_edge_id",
        "from_node_id",
        "to_node_id",
        "from_node_type",
        "to_node_type",
        "label",
        "position",
        "before_text",
        "after_text",
        "before_position",
        "after_position",
        "deleted_node_ids",
        "deleted_edge_ids",
        "reference_node_id",
        "reference_id",
    }

    _ALLOWED_LINK_TYPES: dict[
        DesignFactLinkType,
        tuple[set[DesignFactType], set[DesignFactType]],
    ] = {
        DesignFactLinkType.SUPPORTS: (
            {DesignFactType.ARGUMENT_FOR, DesignFactType.RATIONALE},
            {
                DesignFactType.PROPOSAL,
                DesignFactType.DECISION,
                DesignFactType.CONFLICT,
                DesignFactType.ISSUE,
            },
        ),
        DesignFactLinkType.CONTRADICTS: (
            {DesignFactType.PROPOSAL, DesignFactType.DECISION, DesignFactType.CONSTRAINT},
            {DesignFactType.PROPOSAL, DesignFactType.DECISION, DesignFactType.CONSTRAINT},
        ),
        DesignFactLinkType.CHALLENGES: (
            {DesignFactType.ARGUMENT_AGAINST, DesignFactType.ISSUE},
            {DesignFactType.PROPOSAL, DesignFactType.DECISION, DesignFactType.CONSTRAINT},
        ),
        # SUPERSEDES는 실제 교체 트랜잭션만 발행한다.
        DesignFactLinkType.SUPERSEDES: (set(), set()),
        DesignFactLinkType.OPPOSES: (
            {DesignFactType.ARGUMENT_AGAINST},
            {
                DesignFactType.PROPOSAL,
                DesignFactType.DECISION,
                DesignFactType.CONFLICT,
                DesignFactType.ISSUE,
            },
        ),
        DesignFactLinkType.CONSTRAINS: (
            {DesignFactType.CONSTRAINT},
            {DesignFactType.PROPOSAL, DesignFactType.DECISION},
        ),
        DesignFactLinkType.CONFLICTS_WITH: (
            {
                DesignFactType.PROPOSAL,
                DesignFactType.DECISION,
                DesignFactType.CONSTRAINT,
                DesignFactType.CONFLICT,
            },
            {
                DesignFactType.PROPOSAL,
                DesignFactType.DECISION,
                DesignFactType.CONSTRAINT,
                DesignFactType.CONFLICT,
            },
        ),
        DesignFactLinkType.RATIONALE_OF: (
            {DesignFactType.RATIONALE},
            {DesignFactType.PROPOSAL, DesignFactType.DECISION},
        ),
        DesignFactLinkType.RESOLVES: (
            {DesignFactType.DECISION},
            {DesignFactType.CONFLICT, DesignFactType.ISSUE},
        ),
        DesignFactLinkType.VIOLATES: (
            {DesignFactType.PROPOSAL, DesignFactType.DECISION},
            {DesignFactType.CONSTRAINT},
        ),
    }

    _MEMORY_SOURCE_TYPES: dict[SemanticMemoryType, set[DesignFactType]] = {
        SemanticMemoryType.DECISION: {DesignFactType.DECISION},
        SemanticMemoryType.CONSTRAINT: {DesignFactType.CONSTRAINT},
        SemanticMemoryType.CONFLICT: {
            DesignFactType.CONFLICT,
            DesignFactType.ISSUE,
            DesignFactType.ARGUMENT_FOR,
            DesignFactType.ARGUMENT_AGAINST,
        },
        SemanticMemoryType.RATIONALE: {DesignFactType.RATIONALE},
        SemanticMemoryType.SUMMARY: set(DesignFactType),
    }

    def __init__(
        self,
        *,
        session_factory: Callable[[], Session] = SessionLocal,
        utterance_repository: UtteranceRepository | None = None,
        graph_repository: GraphRepository | None = None,
        topic_repository: TopicRepository | None = None,
        memory_repository: MemoryRepository | None = None,
        embedding_service: EmbeddingService | None = None,
        topic_routing_service: TopicRoutingService | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.utterance_repository = utterance_repository or UtteranceRepository()
        self.graph_repository = graph_repository or GraphRepository()
        self.topic_repository = topic_repository or TopicRepository()
        self.memory_repository = memory_repository or MemoryRepository()
        self.embedding_service = embedding_service or EmbeddingService()
        self.topic_routing_service = topic_routing_service or TopicRoutingService(
            topic_repository=self.topic_repository,
            utterance_repository=self.utterance_repository,
        )

    def find_pending_room_ids(self) -> list[UUID]:
        db = self.session_factory()
        try:
            room_ids = set(self.utterance_repository.find_unprocessed_room_ids(db))
            room_ids.update(self.graph_repository.find_unprocessed_event_room_ids(db))
            room_ids.update(f.room_id for f in WorkingMemoryRepository.pending_confirmations(db))
            return sorted(room_ids, key=str)
        finally:
            db.close()

    def load_batch_data(
        self,
        *,
        room_id: UUID,
        plan: BatchPlan | None = None,
    ) -> tuple[list[BatchUtteranceRecord], list[BatchGraphEventRecord], list[UUID]]:
        db = self.session_factory()
        try:
            plan = plan or BatchPlan()
            plan.sequence = WorkingMemoryRepository.decision_cursor(db, room_id)
            for event in WorkingMemoryRepository.visible(db, room_id, plan.sequence, history=True, actions=("propose", "approve")):
                if event.action == "propose":
                    plan.protected_sources.update(UUID(uid) for uid in event.source_ids)
                if event.action == "approve" and event.until is None and not event.claim["condition"]:
                    plan.confirmed_keys.add((event.claim["target"], event.claim["dimension"]))
            plan.confirmations = [f.design_fact_id for f in
                WorkingMemoryRepository.pending_confirmations(db, room_id, plan.topic_filter)]
            utterances = self.utterance_repository.find_unprocessed_by_room(
                db,
                room_id=room_id,
                limit=settings.REFLECTION_BATCH_MAX_UTTERANCES,
                topic_ids=plan.topic_filter,
            )
            plan.original = {u.utterance_id: u.topic_id for u in utterances}
            if any(item.topic_id is None for item in utterances):
                self._route_unassigned_utterances(
                    db,
                    room_id=room_id,
                    utterances=utterances,
                    plan=plan,
                )
            graph_events = self.graph_repository.find_unprocessed_events_by_room(
                db,
                room_id=room_id,
                limit=settings.REFLECTION_BATCH_MAX_GRAPH_EVENTS,
                topic_ids=plan.topic_filter,
            )
            utterance_records = [
                BatchUtteranceRecord(
                    utterance_id=item.utterance_id,
                    user_id=item.user_id,
                    topic_id=item.topic_id,
                    normalized_text=(item.normalized_text or item.original_text).strip(),
                    created_at=item.created_at,
                )
                for item in utterances
            ]
            event_records = [
                BatchGraphEventRecord(
                    graph_event_id=item.graph_event_id,
                    event_type=self._enum_value(item.event_type),
                    node_id=item.node_id,
                    edge_id=item.edge_id,
                    related_fact_id=item.related_fact_id,
                    payload=self._minimal_graph_event_payload(item.payload),
                    created_at=item.created_at,
                )
                for item in graph_events
            ]
            topic_ids = sorted(
                {
                    item.topic_id
                    for item in utterance_records
                    if item.topic_id is not None
                },
                key=str,
            )
            return utterance_records, event_records, topic_ids
        finally:
            db.close()

    def _route_unassigned_utterances(
        self,
        db: Session,
        *,
        room_id: UUID,
        utterances: list[Utterance],
        plan: BatchPlan,
    ) -> None:
        # 같은 라우터를 짧은 임시 트랜잭션에서 실행한다. 세션 종료 시 롤백하고
        # 최종 저장에서는 배정 결과만 적용해 분석 중 들어온 발화의 중심을 보존한다.
        for item in utterances:
            if item.topic_id is None:
                plan.embeddings[item.utterance_id] = (
                    list(item.embedding) if item.embedding is not None else
                    self.embedding_service.embed_text((item.normalized_text or item.original_text).strip())
                )
        self.topic_routing_service.lock_room(db, room_id=room_id)
        for item in utterances:
            if item.topic_id is not None:
                continue
            uid = item.utterance_id
            text = (item.normalized_text or item.original_text).strip()
            vector = plan.embeddings[uid]
            self.utterance_repository.update(db, utterance_id=uid, normalized_text=text, embedding=vector)
            self.topic_routing_service.route_topic(db, room_id=room_id, utterance_id=uid,
                normalized_text=text, embedding=vector, room_locked=True)
        plan.topics = [BatchTopicRecord(topic_id=t.topic_id, summary=t.summary, status=t.status)
            for t in self.topic_repository.find_by_ids(db, room_id=room_id,
                topic_ids=[u.topic_id for u in utterances if u.utterance_id in plan.embeddings])]

    def retrieve_related_context(
        self,
        *,
        room_id: UUID,
        topic_ids: list[UUID],
        graph_events: list[BatchGraphEventRecord],
    ) -> tuple[list[BatchTopicRecord], list[BatchFactRecord], list[BatchMemoryRecord]]:
        db = self.session_factory()
        try:
            related_fact_ids = [
                item.related_fact_id
                for item in graph_events
                if item.related_fact_id is not None
            ]
            topics = self.topic_repository.find_by_ids(
                db,
                room_id=room_id,
                topic_ids=topic_ids,
            )
            facts = self.memory_repository.find_batch_facts(
                db,
                room_id=room_id,
                topic_ids=topic_ids,
                related_fact_ids=related_fact_ids,
                limit=settings.REFLECTION_FACT_TOP_K,
            )
            memories = self.memory_repository.find_batch_memories(
                db,
                room_id=room_id,
                topic_ids=topic_ids,
                limit=settings.REFLECTION_MEMORY_TOP_K,
            )
            return (
                [
                    BatchTopicRecord(
                        topic_id=item.topic_id,
                        summary=item.summary,
                        status=item.status,
                    )
                    for item in topics
                ],
                [self._batch_fact_record(item) for item in facts],
                [
                    BatchMemoryRecord(
                        semantic_memory_id=item.semantic_memory_id,
                        topic_id=item.topic_id,
                        memory_type=item.memory_type,
                        content=item.content,
                    )
                    for item in memories
                ],
            )
        finally:
            db.close()

    @staticmethod
    def build_context(
        *,
        room_id: UUID,
        utterances: list[BatchUtteranceRecord],
        graph_events: list[BatchGraphEventRecord],
        topics: list[BatchTopicRecord],
        existing_facts: list[BatchFactRecord],
        semantic_memories: list[BatchMemoryRecord],
    ) -> BatchContext:
        return BatchContext(
            room_id=room_id,
            utterances=utterances,
            graph_events=graph_events,
            topics=topics,
            existing_facts=existing_facts,
            semantic_memories=semantic_memories,
        )

    def apply_topic_resegmentation(
        self,
        *,
        context: BatchContext,
        result: TopicResegmentResult,
    ) -> tuple[BatchContext, int]:
        """배치 발화의 topic 변경을 계획한다. 실제 저장은 persist_reflection에서 한다.

        기존 topic은 합치거나 이름을 바꾸지 않는다. 이미 design_fact와
        semantic_memory가 그 topic을 가리키고 있어서, 여기서 손대면 그것들이
        고아가 된다. 이번 배치 발화의 소속만 다시 정한다.
        """
        if not result.assignments:
            return context, 0

        by_utterance = {item.utterance_id: item for item in context.utterances}
        topics_by_number = {
            number: item.topic_id
            for number, item in enumerate(context.topics, start=1)
        }
        moved = 0
        new_topic_records: list[BatchTopicRecord] = []
        group_topic_id: dict[str, UUID] = {}
        assigned = set()
        for assignment in result.assignments:
            record = by_utterance.get(assignment.utterance_id)
            if record is None or record.utterance_id in assigned:
                continue
            assigned.add(record.utterance_id)
            target_id = topics_by_number.get(assignment.topic_number)
            if target_id is None:
                if assignment.topic_number != 0:
                    continue
                group = assignment.new_topic_group or str(record.utterance_id)
                if group not in group_topic_id:
                    group_topic_id[group] = uuid4()
                    new_topic_records.append(BatchTopicRecord(
                        topic_id=group_topic_id[group],
                        summary=assignment.new_topic_summary or record.normalized_text,
                        status=TopicStatus.ACTIVE,
                    ))
                target_id = group_topic_id[group]
            if record.topic_id != target_id:
                by_utterance[record.utterance_id] = record.model_copy(update={"topic_id": target_id})
                moved += 1

        updated = context.model_copy(
            update={
                "utterances": [
                    by_utterance[item.utterance_id] for item in context.utterances
                ],
                "topics": [*context.topics, *new_topic_records],
            }
        )
        logger.info(
            "[reflection_resegment_applied] room_id=%s | moved_count=%s "
            "| new_topic_count=%s",
            context.room_id,
            moved,
            len(new_topic_records),
        )
        return updated, moved

    def _apply_topics(self, db, room_id, plan, context, locked):
        records = {u.utterance_id: u for u in context.utterances}
        if set(records) != set(plan.original):
            raise StaleReflectionError("배치 입력이 달라졌습니다.")
        targets = {r.topic_id for r in records.values() if r.topic_id is not None}
        existing = {t.topic_id: t for t in self.topic_repository.find_by_ids(
            db, room_id=room_id, topic_ids=list(targets))}
        for topic in context.topics:
            if topic.topic_id in targets and topic.topic_id not in existing:
                row = Topic(topic_id=topic.topic_id, room_id=room_id, summary=topic.summary, status=topic.status)
                db.add(row)
                existing[topic.topic_id] = row
        db.flush()
        changed = set()
        for u in locked:
            uid = u.utterance_id
            record = records[uid]
            if u.topic_id != plan.original[uid] or (u.normalized_text or u.original_text).strip() != record.normalized_text:
                raise StaleReflectionError("발화가 변경되었습니다.")
            if uid in plan.embeddings:
                u.embedding = plan.embeddings[uid]
                u.normalized_text = record.normalized_text
            if u.topic_id != record.topic_id:
                changed.update([u.topic_id, record.topic_id])
                u.topic_id = record.topic_id
        db.flush()
        for topic in self.topic_repository.find_by_ids(db, room_id=room_id,
                topic_ids=[tid for tid in changed if tid is not None]):
            vectors = self.topic_repository.find_utterance_embeddings(db, room_id=room_id, topic_id=topic.topic_id)
            if vectors:
                self.topic_repository.update_centroid(db, topic=topic, centroid_embedding=self._mean_embedding(vectors))

    @staticmethod
    def _log_candidate_discarded(candidate: FactCandidate, *, reason: str) -> None:
        logger.warning(
            "[reflection_candidate_discarded] temp_id=%s | reason=%s | content=%s",
            candidate.temp_id,
            reason,
            candidate.content[:60],
        )

    @staticmethod
    def _log_candidate_repaired(candidate: FactCandidate, *, field: str) -> None:
        logger.info(
            "[reflection_candidate_repaired] temp_id=%s | field=%s | content=%s",
            candidate.temp_id,
            field,
            candidate.content[:60],
        )

    def validate_analysis(
        self,
        *,
        context: BatchContext,
        analysis: BatchAnalysisResult,
        discard_invalid_relationships: bool = False,
    ) -> BatchAnalysisResult:
        utterance_topic = {
            item.utterance_id: item.topic_id for item in context.utterances
        }
        existing_by_id = {
            item.design_fact_id: item for item in context.existing_facts
        }
        accepted_facts: list[FactCandidate] = []
        seen_temp_ids: set[str] = set()
        discarded_count = 0
        repaired_count = 0

        for candidate in analysis.facts:
            # LLM 출력 한 항목이 배치 전체를 죽이지 않게 한다. 발화 구간 하나를
            # 통째로 잃는 손실이, 흠 있는 fact 하나를 버리는 손실보다 크다.
            if candidate.temp_id in seen_temp_ids:
                discarded_count += 1
                self._log_candidate_discarded(candidate, reason="duplicate_temp_id")
                continue
            seen_temp_ids.add(candidate.temp_id)
            if candidate.confidence < settings.BATCH_FACT_MIN_CONFIDENCE:
                continue

            known_source_ids = [
                source_id
                for source_id in candidate.source_utterance_ids
                if source_id in utterance_topic
            ]
            if not known_source_ids:
                discarded_count += 1
                self._log_candidate_discarded(candidate, reason="no_source_in_batch")
                continue
            if len(known_source_ids) != len(candidate.source_utterance_ids):
                # 배치 밖 발화 id만 떼어내고 fact 자체는 살린다.
                repaired_count += 1
                self._log_candidate_repaired(candidate, field="source_utterance_ids")
                candidate = candidate.model_copy(
                    update={"source_utterance_ids": known_source_ids},
                )

            source_topics = {utterance_topic[source_id] for source_id in known_source_ids}
            if len(source_topics) > 1:
                # 출처가 여러 topic에 걸치면 옳은 topic_id가 없다.
                discarded_count += 1
                self._log_candidate_discarded(candidate, reason="source_topic_conflict")
                continue
            source_topic = next(iter(source_topics))
            if source_topic != candidate.topic_id:
                # 정답이 출처 발화에 이미 있다. 버리지 말고 그 값으로 맞춘다.
                repaired_count += 1
                self._log_candidate_repaired(candidate, field="topic_id")
                candidate = candidate.model_copy(update={"topic_id": source_topic})

            unknown_related_ids = [
                fact_id
                for fact_id in candidate.related_existing_fact_ids
                if fact_id not in existing_by_id
            ]
            if unknown_related_ids:
                # 이 필드는 저장에 쓰이지 않으므로 batch 전체를 실패시키지 않고 버린다.
                logger.warning(
                    "[reflection_unknown_related_fact_discarded] temp_id=%s "
                    "| unknown_ids=%s",
                    candidate.temp_id,
                    [str(fact_id) for fact_id in unknown_related_ids],
                )
                candidate = candidate.model_copy(
                    update={
                        "related_existing_fact_ids": [
                            fact_id
                            for fact_id in candidate.related_existing_fact_ids
                            if fact_id in existing_by_id
                        ]
                    }
                )
            accepted_facts.append(candidate)

        candidate_by_id = {item.temp_id: item for item in accepted_facts}
        accepted_links: list[FactLinkCandidate] = []
        for link in analysis.links:
            if link.confidence < settings.BATCH_LINK_MIN_CONFIDENCE:
                continue
            if not self._reference_available(
                link.source,
                candidate_by_id=candidate_by_id,
                existing_by_id=existing_by_id,
            ) or not self._reference_available(
                link.target,
                candidate_by_id=candidate_by_id,
                existing_by_id=existing_by_id,
            ):
                # 근거 fact가 없는 링크는 저장할 수 없다. 링크 하나만 버린다.
                discarded_count += 1
                logger.warning(
                    "[reflection_link_discarded] reason=unknown_fact_reference "
                    "| source=%s:%s | target=%s:%s",
                    link.source.reference_type,
                    link.source.reference_id,
                    link.target.reference_type,
                    link.target.reference_id,
                )
                continue
            if link.source == link.target:
                discarded_count += 1
                logger.warning(
                    "[reflection_link_discarded] reason=self_link | reference=%s:%s",
                    link.source.reference_type,
                    link.source.reference_id,
                )
                continue
            source_type = self._reference_fact_type(
                link.source,
                candidate_by_id=candidate_by_id,
                existing_by_id=existing_by_id,
            )
            target_type = self._reference_fact_type(
                link.target,
                candidate_by_id=candidate_by_id,
                existing_by_id=existing_by_id,
            )
            allowed_source, allowed_target = self._ALLOWED_LINK_TYPES[link.link_type]
            if source_type not in allowed_source or target_type not in allowed_target:
                message = (
                    f"invalid fact relationship {source_type.value} "
                    f"-{link.link_type.value}-> {target_type.value}"
                )
                if discard_invalid_relationships:
                    logger.warning(
                        "[reflection_invalid_relationship_discarded] "
                        "source_type=%s | link_type=%s | target_type=%s | "
                        "source_reference=%s:%s | target_reference=%s:%s",
                        source_type.value,
                        link.link_type.value,
                        target_type.value,
                        link.source.reference_type,
                        link.source.reference_id,
                        link.target.reference_type,
                        link.target.reference_id,
                    )
                    continue
                raise InvalidFactRelationshipError(message)
            accepted_links.append(link)

        if discarded_count or repaired_count:
            # 배치가 "성공"해도 얼마나 버렸는지 한 줄로 보이게 한다.
            logger.warning(
                "[reflection_analysis_degraded] room_id=%s | discarded_count=%s "
                "| repaired_count=%s | accepted_fact_count=%s | accepted_link_count=%s",
                context.room_id,
                discarded_count,
                repaired_count,
                len(accepted_facts),
                len(accepted_links),
            )
        return BatchAnalysisResult(facts=accepted_facts, links=accepted_links)

    async def deduplicate_facts(
        self,
        *,
        room_id: UUID,
        context: BatchContext,
        analysis: BatchAnalysisResult,
        node: ReflectionBatchNode,
    ) -> PreparedReflection:
        with trace(
            name="vector candidate search",
            run_type="retriever",
            inputs={"room_id": str(room_id), "candidate_count": len(analysis.facts)},
        ):
            deterministic, comparisons, embeddings = await asyncio.to_thread(
                self._build_dedup_inputs,
                room_id=room_id,
                facts=analysis.facts,
            )
        judged = await node.judge_dedup(comparisons)
        judged_by_id = self._validate_dedup_judgements(
            comparisons=comparisons,
            decisions=judged.decisions,
        )
        deterministic_by_id = {item.temp_id: item for item in deterministic}
        prepared_decisions: list[PreparedFactDecision] = []
        changed_topic_ids: set[UUID] = set()
        fact_by_id = {item.temp_id: item for item in analysis.facts}
        for fact in analysis.facts:
            decision = deterministic_by_id.get(fact.temp_id) or judged_by_id[fact.temp_id]
            prepared_decisions.append(
                PreparedFactDecision(
                    **decision.model_dump(),
                    embedding=embeddings[fact.temp_id],
                )
            )
            if decision.action != "KEEP_EXISTING":
                changed_topic_ids.add(fact.topic_id)
        if analysis.links:
            existing_topic_by_id = {
                item.design_fact_id: item.topic_id for item in context.existing_facts
            }
            for link in analysis.links:
                for reference in (link.source, link.target):
                    if reference.reference_type == "CANDIDATE":
                        changed_topic_ids.add(
                            fact_by_id[reference.reference_id].topic_id
                        )
                    else:
                        topic_id = existing_topic_by_id.get(
                            self._parse_uuid(reference.reference_id)
                        )
                        if topic_id is not None:
                            changed_topic_ids.add(topic_id)
        return PreparedReflection(
            facts=analysis.facts,
            links=analysis.links,
            decisions=prepared_decisions,
            changed_topic_ids=sorted(changed_topic_ids, key=str),
        )

    def validate_memory_updates(
        self,
        *,
        context: BatchContext,
        prepared: PreparedReflection,
        proposals: list[SemanticMemoryProposal],
    ) -> list[SemanticMemoryProposal]:
        if not proposals:
            return []
        candidate_by_id = {item.temp_id: item for item in prepared.facts}
        existing_by_id = {
            item.design_fact_id: item for item in context.existing_facts
        }
        decision_existing = {
            item.existing_fact_id: candidate_by_id[item.temp_id]
            for item in prepared.decisions
            if item.existing_fact_id is not None
        }
        seen: set[tuple[UUID, object]] = set()
        changed_topics = set(prepared.changed_topic_ids)
        accepted: list[SemanticMemoryProposal] = []

        for proposal in proposals:
            reason = self._memory_proposal_rejection(
                proposal,
                candidate_by_id=candidate_by_id,
                existing_by_id=existing_by_id,
                decision_existing=decision_existing,
                changed_topics=changed_topics,
                seen=seen,
            )
            if reason is not None:
                # 메모리는 fact에서 파생된 요약이라 다음 batch에서 다시 제안될 수 있다.
                # 제안 하나 때문에 발화 구조화 전체를 롤백하지 않는다.
                logger.warning(
                    "[reflection_memory_proposal_discarded] topic_id=%s "
                    "| memory_type=%s | reason=%s",
                    proposal.topic_id,
                    self._enum_value(proposal.memory_type),
                    reason,
                )
                continue

            seen.add((proposal.topic_id, proposal.memory_type))
            if any(
                ref.reference_type == "EXISTING"
                and existing_by_id.get(self._parse_uuid(ref.reference_id)) is not None
                and existing_by_id[self._parse_uuid(ref.reference_id)].status == "CONFIRMED"
                for ref in proposal.source_fact_refs
            ):
                # 승인된 내용은 모델 요약과 분리하여 원문 근거 그대로 투영한다.
                continue
            accepted.append(proposal)

        return accepted

    def _memory_proposal_rejection(
        self,
        proposal: SemanticMemoryProposal,
        *,
        candidate_by_id: dict[str, FactCandidate],
        existing_by_id: dict[UUID, BatchFactRecord],
        decision_existing: dict[UUID, FactCandidate],
        changed_topics: set[UUID],
        seen: set[tuple[UUID, object]],
    ) -> str | None:
        """메모리 제안을 버려야 하는 이유를 돌려준다. 문제가 없으면 None."""
        if proposal.topic_id not in changed_topics:
            return "unchanged_topic"
        if (proposal.topic_id, proposal.memory_type) in seen:
            return "duplicate_topic_and_type"

        source_types: set[DesignFactType] = set()
        for reference in proposal.source_fact_refs:
            if reference.reference_type == "CANDIDATE":
                fact = candidate_by_id.get(reference.reference_id)
            else:
                try:
                    fact_id = self._parse_uuid(reference.reference_id)
                except ValueError:
                    return "invalid_source_fact_reference"
                fact = existing_by_id.get(fact_id) or decision_existing.get(fact_id)
            if fact is None or fact.topic_id != proposal.topic_id:
                return "invalid_source_fact"
            source_types.add(fact.fact_type)

        if not source_types.intersection(
            self._MEMORY_SOURCE_TYPES[proposal.memory_type]
        ):
            return "memory_type_not_grounded"

        return None

    @staticmethod
    def build_topic_summary_context(
        *,
        context: BatchContext,
        prepared: PreparedReflection,
        memory_updates: list[SemanticMemoryProposal],
    ) -> str:
        changed = set(prepared.changed_topic_ids)
        payload = {
            "topics": [
                item.model_dump(mode="json")
                for item in context.topics
                if item.topic_id in changed
            ],
            "facts": [
                item.model_dump(mode="json")
                for item in prepared.facts
                if item.topic_id in changed
            ],
            "dedup_decisions": [
                item.model_dump(mode="json") for item in prepared.decisions
            ],
            "existing_facts": [
                item.model_dump(mode="json")
                for item in context.existing_facts
                if item.topic_id in changed
            ],
            "links": [item.model_dump(mode="json") for item in prepared.links],
            "memories": [
                item.model_dump(mode="json") for item in memory_updates
            ],
            "existing_memories": [
                item.model_dump(mode="json")
                for item in context.semantic_memories
                if item.topic_id in changed
            ],
        }
        return json.dumps(payload, ensure_ascii=False)

    @staticmethod
    def validate_topic_updates(
        *,
        changed_topic_ids: list[UUID],
        proposals: list[TopicSummaryProposal],
    ) -> list[TopicSummaryProposal]:
        expected = set(changed_topic_ids)
        actual = [item.topic_id for item in proposals]
        if len(actual) != len(set(actual)) or set(actual) != expected:
            raise ValueError("topic summary output must contain each changed topic exactly once")
        return proposals

    def persist_reflection(
        self,
        *,
        room_id: UUID,
        utterance_ids: list[UUID],
        graph_event_ids: list[UUID],
        prepared: PreparedReflection,
        memory_updates: list[SemanticMemoryProposal],
        topic_updates: list[TopicSummaryProposal],
        plan: BatchPlan | None = None,
        context: BatchContext | None = None,
    ) -> ReflectionPersistenceResult:
        memory_embeddings = {
            index: self.embedding_service.embed_text(item.content)
            for index, item in enumerate(memory_updates)
        }
        db = self.session_factory()
        result = ReflectionPersistenceResult()
        try:
            if self.topic_repository.lock_room(db, room_id=room_id) is None:
                raise ValueError(f"room does not exist: {room_id}")
            locked_utterances = self.utterance_repository.lock_unprocessed_by_ids(
                db,
                room_id=room_id,
                utterance_ids=utterance_ids,
            )
            locked_events = self.graph_repository.lock_unprocessed_events_by_ids(
                db,
                room_id=room_id,
                graph_event_ids=graph_event_ids,
            )
            if len(locked_utterances) != len(utterance_ids):
                raise ValueError("one or more utterances were already reflected")
            if len(locked_events) != len(graph_event_ids):
                raise ValueError("one or more graph events were already processed")

            if plan is not None:
                if context is None or context.room_id != room_id:
                    raise ValueError("저장 대상 방의 배치 맥락이 필요합니다.")
                if WorkingMemoryRepository.decision_cursor(db, room_id) != plan.sequence:
                    raise StaleReflectionError("결정 이력이 변경되었습니다.")
                self._apply_topics(db, room_id, plan, context, locked_utterances)

            decision_by_temp = {item.temp_id: item for item in prepared.decisions}
            required_existing_ids = {
                item.existing_fact_id
                for item in prepared.decisions
                if item.existing_fact_id is not None
            }
            required_existing_ids.update(
                self._existing_reference_ids(prepared.links, memory_updates)
            )
            existing_entities = self.memory_repository.find_fact_entities_by_ids(
                db,
                room_id=room_id,
                fact_ids=list(required_existing_ids),
            )
            existing_by_id = {
                item.design_fact_id: item for item in existing_entities
            }
            if set(existing_by_id) != required_existing_ids:
                raise ValueError("an existing fact disappeared before persistence")

            resolved_candidate_facts: dict[str, DesignFact] = {}
            for candidate in prepared.facts:
                decision = decision_by_temp[candidate.temp_id]
                if decision.existing_fact_id and existing_by_id[decision.existing_fact_id].status in ("CONFIRMED", "SUPERSEDED"):
                    raise StaleReflectionError("배치는 승인된 결정을 수정할 수 없습니다.")
                if decision.action == "CREATE":
                    entity = self.memory_repository.create_fact(
                        db,
                        room_id=room_id,
                        topic_id=candidate.topic_id,
                        fact_type=candidate.fact_type,
                        content=candidate.content,
                        embedding=decision.embedding,
                        target_scope=candidate.target_scope,
                        design_dimension=candidate.design_dimension,
                    )
                    result.created_fact_count += 1
                elif decision.action == "KEEP_EXISTING":
                    entity = existing_by_id[decision.existing_fact_id]
                elif decision.action == "UPDATE_EXISTING":
                    entity = self.memory_repository.update_fact(
                        db,
                        fact=existing_by_id[decision.existing_fact_id],
                        content=candidate.content,
                        embedding=decision.embedding,
                    )
                    result.updated_fact_count += 1
                else:
                    self.memory_repository.mark_fact_superseded(
                        existing_by_id[decision.existing_fact_id]
                    )
                    entity = self.memory_repository.create_fact(
                        db,
                        room_id=room_id,
                        topic_id=candidate.topic_id,
                        fact_type=candidate.fact_type,
                        content=candidate.content,
                        embedding=decision.embedding,
                        target_scope=candidate.target_scope,
                        design_dimension=candidate.design_dimension,
                    )
                    result.created_fact_count += 1
                    result.superseded_fact_count += 1
                    if self.memory_repository.ensure_fact_link(db, room_id=room_id, from_fact_id=entity.design_fact_id,
                            to_fact_id=decision.existing_fact_id, link_type=DesignFactLinkType.SUPERSEDES):
                        result.fact_link_count += 1
                resolved_candidate_facts[candidate.temp_id] = entity
                for utterance_id in candidate.source_utterance_ids:
                    if self.memory_repository.ensure_fact_utterance_link(
                        db,
                        fact_id=entity.design_fact_id,
                        utterance_id=utterance_id,
                    ):
                        result.fact_utterance_link_count += 1

            for link in prepared.links:
                source = self._resolve_entity_reference(
                    link.source,
                    candidate_facts=resolved_candidate_facts,
                    existing_facts=existing_by_id,
                )
                target = self._resolve_entity_reference(
                    link.target,
                    candidate_facts=resolved_candidate_facts,
                    existing_facts=existing_by_id,
                )
                if source.design_fact_id == target.design_fact_id:
                    continue
                if self.memory_repository.ensure_fact_link(
                    db,
                    room_id=room_id,
                    from_fact_id=source.design_fact_id,
                    to_fact_id=target.design_fact_id,
                    link_type=link.link_type,
                ):
                    result.fact_link_count += 1

            for index, proposal in enumerate(memory_updates):
                memory = self.memory_repository.upsert_semantic_memory(
                    db,
                    room_id=room_id,
                    topic_id=proposal.topic_id,
                    memory_type=proposal.memory_type,
                    content=proposal.content,
                    embedding=memory_embeddings[index],
                )
                source_facts = [
                    self._resolve_entity_reference(
                        reference,
                        candidate_facts=resolved_candidate_facts,
                        existing_facts=existing_by_id,
                    )
                    for reference in proposal.source_fact_refs
                ]
                self.memory_repository.attach_facts_to_memory(
                    [f for f in source_facts if f.status != "CONFIRMED"],
                    semantic_memory_id=memory.semantic_memory_id,
                )
                result.memory_update_count += 1

            topic_by_id = {
                item.topic_id: item
                for item in self.topic_repository.find_by_ids(
                    db,
                    room_id=room_id,
                    topic_ids=prepared.changed_topic_ids,
                )
            }
            for update in topic_updates:
                embeddings = self.topic_repository.find_utterance_embeddings(
                    db,
                    room_id=room_id,
                    topic_id=update.topic_id,
                )
                self.topic_repository.update_summary_and_centroid(
                    db,
                    topic=topic_by_id[update.topic_id],
                    summary=update.summary,
                    centroid_embedding=self._mean_embedding(embeddings),
                )
                result.topic_update_count += 1

            if plan is not None:
                touched = [*resolved_candidate_facts.values(), *(
                    existing_by_id[d.existing_fact_id] for d in prepared.decisions
                    if d.action == "SUPERSEDE_EXISTING")]
                WorkingMemoryRepository.snapshot_batch(db, room_id, WorkingMemoryRepository.sequence(db, room_id) + 1, touched)
                approvals = WorkingMemoryRepository.pending_confirmations(db, room_id, plan.topic_filter)
                if {f.design_fact_id for f in approvals} != set(plan.confirmations):
                    raise StaleReflectionError("확정 목록이 달라졌습니다.")
                WorkingMemoryRepository.project_confirmations(db, approvals)
                result.memory_update_count += len(approvals)
            processed_at = datetime.now(timezone.utc)
            self.graph_repository.mark_events_processed(
                locked_events,
                processed_at=processed_at,
            )
            self.utterance_repository.mark_reflected(locked_utterances)
            result.processed_graph_event_count = len(locked_events)
            result.reflected_utterance_count = len(locked_utterances)
            db.flush()
            db.commit()
            return result
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _build_dedup_inputs(
        self,
        *,
        room_id: UUID,
        facts: list[FactCandidate],
    ) -> tuple[list[FactDedupDecision], list[DedupComparison], dict[str, list[float]]]:
        db = self.session_factory()
        deterministic: list[FactDedupDecision] = []
        comparisons: list[DedupComparison] = []
        embeddings: dict[str, list[float]] = {}
        try:
            for fact in facts:
                embedding = self.embedding_service.embed_text(fact.content)
                embeddings[fact.temp_id] = embedding
                matches = self.memory_repository.find_similar_facts(
                    db,
                    room_id=room_id,
                    topic_id=fact.topic_id,
                    fact_type=fact.fact_type,
                    embedding=embedding,
                )
                matches = [(f, score) for f, score in matches if f.status != "CONFIRMED"]
                exact = next(
                    (
                        item
                        for item, _similarity in matches
                        if self._normalize_fact_text(item.content)
                        == self._normalize_fact_text(fact.content)
                    ),
                    None,
                )
                if exact is not None:
                    deterministic.append(
                        FactDedupDecision(
                            temp_id=fact.temp_id,
                            action="KEEP_EXISTING",
                            existing_fact_id=exact.design_fact_id,
                            confidence=1.0,
                        )
                    )
                    continue
                ambiguous = [
                    DedupExistingFact(
                        design_fact_id=item.design_fact_id,
                        topic_id=item.topic_id,
                        fact_type=item.fact_type,
                        status=item.status,
                        content=item.content,
                        similarity=similarity,
                    )
                    for item, similarity in matches
                    if similarity >= settings.FACT_DEDUP_SIMILARITY_THRESHOLD
                ]
                if ambiguous:
                    comparisons.append(
                        DedupComparison(
                            temp_id=fact.temp_id,
                            topic_id=fact.topic_id,
                            fact_type=fact.fact_type,
                            content=fact.content,
                            existing_facts=ambiguous,
                        )
                    )
                else:
                    deterministic.append(
                        FactDedupDecision(
                            temp_id=fact.temp_id,
                            action="CREATE",
                            confidence=1.0,
                        )
                    )
            return deterministic, comparisons, embeddings
        finally:
            db.close()

    @staticmethod
    def _validate_dedup_judgements(
        *,
        comparisons: list[DedupComparison],
        decisions: list[FactDedupDecision],
    ) -> dict[str, FactDedupDecision]:
        expected = {item.temp_id: item for item in comparisons}
        actual = {item.temp_id: item for item in decisions}
        if len(actual) != len(decisions) or set(actual) != set(expected):
            raise ValueError("dedup judge must return exactly one decision per comparison")
        for temp_id, decision in actual.items():
            allowed_ids = {
                item.design_fact_id for item in expected[temp_id].existing_facts
            }
            if decision.action == "CREATE":
                if decision.existing_fact_id is not None:
                    raise ValueError("CREATE dedup decision cannot reference an existing fact")
            elif decision.existing_fact_id not in allowed_ids:
                raise ValueError("dedup judge selected an unknown existing fact")
        return actual

    @classmethod
    def _reference_available(
        cls,
        reference: FactReference,
        *,
        candidate_by_id: dict[str, FactCandidate],
        existing_by_id: dict[UUID, BatchFactRecord],
    ) -> bool:
        if reference.reference_type == "CANDIDATE":
            return reference.reference_id in candidate_by_id
        try:
            return cls._parse_uuid(reference.reference_id) in existing_by_id
        except ValueError:
            return False

    @classmethod
    def _reference_fact_type(
        cls,
        reference: FactReference,
        *,
        candidate_by_id: dict[str, FactCandidate],
        existing_by_id: dict[UUID, BatchFactRecord],
    ) -> DesignFactType:
        if reference.reference_type == "CANDIDATE":
            return candidate_by_id[reference.reference_id].fact_type
        return existing_by_id[cls._parse_uuid(reference.reference_id)].fact_type

    @classmethod
    def _resolve_entity_reference(
        cls,
        reference: FactReference,
        *,
        candidate_facts: dict[str, DesignFact],
        existing_facts: dict[UUID, DesignFact],
    ) -> DesignFact:
        if reference.reference_type == "CANDIDATE":
            return candidate_facts[reference.reference_id]
        return existing_facts[cls._parse_uuid(reference.reference_id)]

    @classmethod
    def _existing_reference_ids(
        cls,
        links: list[FactLinkCandidate],
        memories: list[SemanticMemoryProposal],
    ) -> set[UUID]:
        references = [
            reference
            for link in links
            for reference in (link.source, link.target)
        ]
        references.extend(
            reference
            for memory in memories
            for reference in memory.source_fact_refs
        )
        return {
            cls._parse_uuid(reference.reference_id)
            for reference in references
            if reference.reference_type == "EXISTING"
        }

    @staticmethod
    def _mean_embedding(embeddings: list[list[float]]) -> list[float] | None:
        if not embeddings:
            return None
        dimension = len(embeddings[0])
        if dimension == 0 or any(len(item) != dimension for item in embeddings):
            raise ValueError("topic utterance embeddings have inconsistent dimensions")
        count = len(embeddings)
        return [sum(values) / count for values in zip(*embeddings)]

    @classmethod
    def _minimal_graph_event_payload(cls, raw_payload: str | None) -> dict:
        if not raw_payload:
            return {}
        try:
            value = json.loads(raw_payload)
        except (TypeError, json.JSONDecodeError):
            return {}
        if not isinstance(value, dict):
            return {}
        return {
            key: value[key]
            for key in cls._GRAPH_EVENT_PAYLOAD_KEYS
            if key in value
        }

    @staticmethod
    def _normalize_fact_text(value: str) -> str:
        return re.sub(r"\s+", " ", value).strip().casefold()

    @staticmethod
    def _parse_uuid(value: str) -> UUID:
        return UUID(value)

    @staticmethod
    def _batch_fact_record(fact: DesignFact) -> BatchFactRecord:
        return BatchFactRecord(
            design_fact_id=fact.design_fact_id,
            topic_id=fact.topic_id,
            fact_type=fact.fact_type,
            status=fact.status,
            content=fact.content,
            target_scope=fact.target_scope,
            design_dimension=fact.design_dimension,
        )

    @staticmethod
    def _enum_value(value) -> str:
        return value.value if hasattr(value, "value") else str(value)
