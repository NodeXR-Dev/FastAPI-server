"""Fixed external responses for the synthetic Korean shelf meeting, never a quality model."""

import asyncio
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

from langchain_core.runnables import RunnableLambda
from sqlalchemy import select

from app.agent.graph.realtime_agent_graph import RealtimeAgentGraph
from app.agent.graph.reflection_batch_graph import ReflectionBatchGraph
from app.agent.node.trigger_router_node import TriggerRouterNode
from app.agent.schema.realtime_agent_schema import GuardResult, GuardTriggerResult
from app.agent.schema.reflection_batch_schema import (
    BatchAnalysisResult,
    FactCandidate,
    FactDedupJudgeResult,
    FactReference,
    SemanticMemoryProposal,
    SemanticMemoryProposalBundle,
    TopicSummaryProposalBundle,
)
from app.agent.schema.replay_schema import StepObservation
from app.agent.subgraph.conflict_recall_graph import ConflictRecallGraph
from app.agent.subgraph.memory_guard_graph import MemoryGuardGraph
from app.agent.subgraph.rationale_recall_graph import RationaleRecallGraph
from app.model import (
    AgentAlert,
    DesignFact,
    DesignFactUtteranceLink,
    GraphEvent,
    GraphSnapshot,
    Room,
    RoomMember,
    SemanticMemory,
    Topic,
    User,
    Utterance,
)
from app.model.enum import NodeType
from app.service.agent.memory_retrieval_service import MemoryRetrievalService
from app.service.agent.realtime_agent_result_service import RealtimeAgentResultService
from app.service.agent.reflection_batch_service import ReflectionBatchService
from app.service.agent.reflection_scheduler import ReflectionScheduler
from app.service.graph.graph_interaction_service import GraphInteractionService
from app.service.utterance.auto_utterance_service import AutoUtteranceService
from scripts.meeting_replay.runner import Event

ROOM = UUID(int=1)
USERS = {"leader": UUID(int=2), "designer": UUID(int=3), "engineer": UUID(int=4)}


class FixedEmbedding:
    def embed_text(self, text):
        return [1.0] + [0.0] * 767


class FixedChat:
    calls = 0

    def with_structured_output(self, schema):
        def answer(prompt):
            self.calls += 1
            message = prompt.messages[-1].content
            if schema is GuardTriggerResult:
                return schema(memory_guard="짜리" in message)
            if schema is GuardResult:
                match = re.search(r"id=([0-9a-f-]+); type=CONSTRAINT;", message)
                if "15000원" in message and match:
                    return schema(
                        violated=True,
                        violation_type="CONSTRAINT",
                        confidence=0.95,
                        related_fact_ids=[match.group(1)],
                        reason="예산 초과",
                    )
                return schema()
            raise AssertionError("unexpected classification")

        return RunnableLambda(answer)


class PausedBatch:
    """Pause after the scheduler has read the input, without a real five-minute sleep."""

    def __init__(self):
        self.loaded = asyncio.Event()
        self.resume = asyncio.Event()
        self.inputs = []

    async def analyze(self, context):
        self.inputs = [item.utterance_id for item in context.utterances]
        self.loaded.set()
        await self.resume.wait()
        facts = []
        for item in context.utterances:
            for word, kind in (
                ("가볍고", "RATIONALE"),
                ("재료는", "DECISION"),
                ("10000원", "CONSTRAINT"),
            ):
                if word in item.normalized_text:
                    facts.append(
                        FactCandidate(
                            temp_id=kind,
                            topic_id=item.topic_id,
                            fact_type=kind,
                            content=item.normalized_text,
                            confidence=1,
                            source_utterance_ids=[item.utterance_id],
                        )
                    )
        return BatchAnalysisResult(facts=facts)

    async def judge_dedup(self, comparisons):
        if comparisons:
            raise AssertionError("no prior facts in this room")
        return FactDedupJudgeResult()

    async def generate_memories(self, prepared, context):
        return SemanticMemoryProposalBundle(
            memories=[
                SemanticMemoryProposal(
                    topic_id=f.topic_id,
                    memory_type="CONSTRAINT",
                    content=f.content,
                    source_fact_refs=[
                        FactReference(
                            reference_type="CANDIDATE", reference_id=f.temp_id
                        )
                    ],
                )
                for f in prepared.facts
                if f.fact_type == "CONSTRAINT"
            ]
        )

    async def summarize_topics(self, topic_context_json):
        return TopicSummaryProposalBundle(
            topics=[
                {"topic_id": topic["topic_id"], "summary": "선반 재료와 예산"}
                for topic in json.loads(topic_context_json)["topics"]
            ]
        )


class RecordedGuard(MemoryGuardGraph):
    async def judge_violation(self, state):
        result = await super().judge_violation(state)
        self.last_decision = result.get("guard_result")
        return result


class RecordedAgent(RealtimeAgentGraph):
    async def run_memory_guard(self, state, config):
        self.executed.append("memory_guard")
        return await super().run_memory_guard(state, config)

    async def ainvoke(self, **kwargs):
        self.executed = []
        self.last = await super().ainvoke(**kwargs)
        return self.last


def unexpected_call(_):
    raise AssertionError("unexpected recall")


class BudgetMeeting:
    def __init__(self, sessions, *, intent=None, embedding=None):
        self.intent = intent
        self.topic_steps = {}
        self.responses = {}
        self.sessions = sessions
        self.step = 0
        self.utterance_steps = {}
        self.worker = None
        self.batch = PausedBatch()
        self.embedding = embedding or FixedEmbedding()
        service = ReflectionBatchService(
            session_factory=sessions, embedding_service=self.embedding
        )
        self.scheduler = ReflectionScheduler(
            session_factory=sessions,
            service=service,
            graph=ReflectionBatchGraph(service=service, node=self.batch),
        )
        self.chat = chat = FixedChat()
        retrieval = MemoryRetrievalService(session_factory=sessions)
        offline = RunnableLambda(unexpected_call)
        self.guard = RecordedGuard(retrieval_service=retrieval, llm=chat)
        self.agent = RecordedAgent(
            trigger_router=TriggerRouterNode(llm=chat),
            memory_guard=self.guard,
            rationale_recall=RationaleRecallGraph(
                retrieval_service=retrieval, llm=offline
            ),
            conflict_recall=ConflictRecallGraph(
                retrieval_service=retrieval, llm=offline
            ),
            result_service=RealtimeAgentResultService(
                session_factory=sessions,
                asset_adapter=SimpleNamespace(
                    enqueue=AsyncMock(side_effect=AssertionError)
                ),
            ),
        )
        with sessions.begin() as db:
            db.add(Room(room_id=ROOM, topic="선반"))
            for name, user in USERS.items():
                db.add(User(user_id=user, nickname=name))
                db.add(
                    RoomMember(
                        room_id=ROOM,
                        user_id=user,
                        state="JOINED",
                        role="LEADER" if name == "leader" else "TEAMMATE",
                    )
                )
            # An equally close foreign constraint must never enter the Guard context.
            other = UUID(int=5)
            db.add(Room(room_id=other, topic="책상"))
            db.flush()
            db.add(
                DesignFact(
                    room_id=other,
                    fact_type="CONSTRAINT",
                    status="ACTIVE",
                    content="다른 방 예산",
                    embedding=self.embedding.embed_text("다른 방 예산"),
                )
            )

    async def dispatch(self, event: Event) -> dict:
        index = self.step
        self.step += 1
        output = {}
        if event.kind == "part":
            with self.sessions() as db:
                GraphInteractionService(db).create_independent_node(
                    room_id=ROOM,
                    user_id=USERS[event.actor],
                    node_text=event.text,
                    node_type=NodeType.PART,
                    position=(0, 0, 0),
                )
        elif event.kind == "batch_start":
            if self.worker is not None:
                raise ValueError("duplicate batch")
            self.worker = asyncio.create_task(self.scheduler.run_once())
            ready = asyncio.create_task(self.batch.loaded.wait())
            try:
                await asyncio.wait(
                    [ready, self.worker], return_when=asyncio.FIRST_COMPLETED
                )
                if self.worker.done():
                    await self.worker
                    raise RuntimeError("batch returned before analysis")
            finally:
                ready.cancel()
                await asyncio.gather(ready, return_exceptions=True)
            output["batch_inputs"] = sorted(
                self.utterance_steps[u] for u in self.batch.inputs
            )
        elif event.kind == "batch_finish":
            if self.worker is None or self.worker.done():
                raise ValueError("no paused batch")
            self.batch.resume.set()
            await self.worker
        elif event.kind == "utterance":
            output = await self._submit(index, event)
        else:
            raise ValueError("unsupported meeting event")
        snapshot = self._snapshot()
        if event.kind == "utterance":
            state = self.agent.last
            decision = self.guard.last_decision
            step = StepObservation(
                room=0,
                seq=index,
                at_ms=event.at_ms,
                topic={
                    "primary": self.topic_steps.setdefault(state["topic_id"], index)
                },
                memory={k: snapshot[k] for k in ("pending", "reflected", "budget")},
                evidence={
                    "retrieved": output["retrieved_steps"],
                    "cited": output["cited_steps"],
                },
                guard={"kind": decision.violation_type, "violated": decision.violated}
                if decision
                else None,
                intervention={"guides": output["guides"]},
            )
            output["modules"] = step.model_dump()
        return {**output, **snapshot}

    async def close(self):
        if self.worker is not None:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)

    async def _submit(self, index, event):
        self.guard.last_decision = None
        if self.intent:
            self.intent.seq = index
        calls_before = self.chat.calls
        self.last_events = []
        self.agent.last = None
        with self.sessions() as db:
            events = await AutoUtteranceService(
                db,
                embedding_service=self.embedding,
                realtime_agent_graph=self.agent,
                intent_classifier=self.intent,
            ).handle_auto_utterance(
                room_id=ROOM,
                user_id=USERS[event.actor],
                payload={"utterance": event.text},
            )
        self.last_events = events
        state = self.agent.last
        if (
            not state
            or state["errors"]
            or len([e for e in events if e["event_type"] == "UTTERANCE_CREATED"]) != 1
        ):
            raise RuntimeError("realtime path failed")
        if any(UUID(str(e["room_id"])) != ROOM for e in events):
            raise ValueError("wrong room")
        if any(UUID(str(e["user_id"])) != USERS[event.actor] for e in events):
            raise ValueError("wrong speaker")
        created = next(
            e["payload"] for e in events if e["event_type"] == "UTTERANCE_CREATED"
        )
        if (
            UUID(str(created["utterance_id"])) != state["utterance_id"]
            or UUID(str(created["topic_id"])) != state["topic_id"]
        ):
            raise ValueError("inconsistent utterance acknowledgement")
        self.utterance_steps[state["utterance_id"]] = index
        guides = [e["payload"] for e in events if e["event_type"] == "AGENT_GUIDE"]
        retrieved = state["retrieved_facts"]
        with self.sessions() as db:
            local = set(
                db.scalars(
                    select(DesignFact.design_fact_id).where(DesignFact.room_id == ROOM)
                )
            )
            if any(f.design_fact_id not in local for f in retrieved):
                raise ValueError("foreign fact retrieved")

            def source_steps(ids):
                # Fact의 ID 순서와 관계없이 실제 원발화 순번으로 대조한다.
                return sorted(
                    {
                        self.utterance_steps[uid]
                        for uid in db.scalars(
                            select(DesignFactUtteranceLink.utterance_id).where(
                                DesignFactUtteranceLink.design_fact_id.in_(ids),
                                DesignFactUtteranceLink.link_role == "SOURCE",
                            )
                        )
                    }
                )

            retrieved_steps = source_steps([f.design_fact_id for f in retrieved])
            cited_ids = []
            for guide in guides:
                alert = db.get(AgentAlert, UUID(guide["guide_id"]))
                evidence = [
                    UUID(f["design_fact_id"])
                    for f in guide["evidence"]["related_facts"]
                ]
                cited_ids.extend(evidence)
                if (
                    alert is None
                    or alert.room_id != ROOM
                    or evidence != [alert.related_fact_id]
                ):
                    raise ValueError("guide does not match stored alert")
            cited_steps = source_steps(cited_ids)
            if guides:
                # 검수용 원문은 메모리에만 유지한다. JSON과 외부 trace에는 쓰지 않는다.
                self.responses[index] = (
                    [g["message"] for g in guides],
                    [event.text]
                    + [f.content for f in retrieved if f.design_fact_id in cited_ids],
                )
        annotation = state.get("annotation")
        return {
            "move": annotation.dialogue_move if annotation else None,
            "stance": annotation.stance if annotation else None,
            "target": getattr(self.intent, "target", None),
            "classifier_and_guard_calls": self.chat.calls - calls_before,
            "retrieved_steps": retrieved_steps,
            "cited_steps": cited_steps,
            "route": self.agent.executed,
            "retrieved_budget": sorted(
                int(v)
                for f in retrieved
                if f.fact_type == "CONSTRAINT"
                for v in re.findall(r"(\d+)원", f.content)
            ),
            "retrieval": sorted(f.fact_type for f in state["retrieved_facts"]),
            "guides": [g["guide_type"] for g in guides],
            "evidence": [
                f["fact_type"] for g in guides for f in g["evidence"]["related_facts"]
            ],
        }

    def _snapshot(self):
        with self.sessions() as db:

            def records(model):
                return db.scalars(select(model).where(model.room_id == ROOM)).all()

            entities = records(DesignFact)
            facts = {f.design_fact_id: f.fact_type.value for f in entities}
            memories = {m.semantic_memory_id: m for m in records(SemanticMemory)}
            sources = db.scalars(
                select(DesignFactUtteranceLink).where(
                    DesignFactUtteranceLink.design_fact_id.in_(facts),
                )
            ).all()
            utterances = records(Utterance)

            def steps(state):
                return sorted(
                    self.utterance_steps[u.utterance_id]
                    for u in utterances
                    if u.state == state
                )

            return {
                "pending": steps("NOREFLECT"),
                "reflected": steps("REFLECT"),
                "topics": len(records(Topic)),
                "graph": sorted(
                    e.processed_at is not None for e in records(GraphEvent)
                ),
                "snapshots": len(records(GraphSnapshot)),
                "facts": sorted(facts.values()),
                "memory_count": len(memories),
                "budget": sorted(
                    [
                        int(value)
                        for f in entities
                        if f.semantic_memory_id in memories
                        and f.status == "ACTIVE"
                        and f.fact_type == "CONSTRAINT"
                        and memories[f.semantic_memory_id].status == "ACTIVE"
                        and memories[f.semantic_memory_id].content == f.content
                        for value in re.findall(r"(\d+)원", f.content)
                    ]
                ),
                "sources": sorted(
                    [facts[s.design_fact_id], self.utterance_steps[s.utterance_id]]
                    for s in sources
                    if s.link_role == "SOURCE"
                ),
                "alerts": sorted(
                    [
                        self.utterance_steps[a.triggering_utterance_id],
                        a.alert_type.value,
                        facts[a.related_fact_id],
                    ]
                    for a in records(AgentAlert)
                ),
            }
