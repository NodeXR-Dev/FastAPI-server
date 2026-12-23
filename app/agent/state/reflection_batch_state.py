from dataclasses import dataclass, field
from typing import TypedDict
from uuid import UUID

from app.agent.schema.reflection_batch_schema import (
    BatchAnalysisResult,
    BatchContext,
    BatchFactRecord,
    BatchGraphEventRecord,
    BatchMemoryRecord,
    BatchTopicRecord,
    BatchUtteranceRecord,
    PreparedReflection,
    ReflectionPersistenceResult,
    SemanticMemoryProposal,
    TopicSummaryProposal,
)


@dataclass
class BatchPlan:
    sequence: int = 0
    topic_filter: list[UUID] | None = None
    original: dict[UUID, UUID | None] = field(default_factory=dict)
    embeddings: dict[UUID, list[float]] = field(default_factory=dict)
    topics: list[BatchTopicRecord] = field(default_factory=list)
    protected_sources: set[UUID] = field(default_factory=set)
    confirmed_keys: set[tuple[str, str]] = field(default_factory=set)
    confirmations: list[UUID] = field(default_factory=list)


class ReflectionBatchState(TypedDict):
    plan: BatchPlan
    reason: str
    batch_run_id: UUID
    room_id: UUID
    utterances: list[BatchUtteranceRecord]
    graph_events: list[BatchGraphEventRecord]
    topic_ids: list[UUID]
    topics: list[BatchTopicRecord]
    existing_facts: list[BatchFactRecord]
    semantic_memories: list[BatchMemoryRecord]
    batch_context: BatchContext | None
    analysis_result: BatchAnalysisResult | None
    prepared_reflection: PreparedReflection | None
    memory_updates: list[SemanticMemoryProposal]
    topic_updates: list[TopicSummaryProposal]
    persistence_result: ReflectionPersistenceResult | None
