"""고정 회의에서 검색 실행, 근거 연결과 실제 수신자를 별도로 관측한다."""

import asyncio
import importlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from sqlalchemy import inspect, update

from app.agent.schema.evidence_schema import Candidate, CitationChoice, EvidenceQuery
from app.agent.subgraph.rationale_recall_graph import RationaleRecallGraph
from app.agent.subgraph.recall_context import cite
from app.api import ws_room_event
from app.core.config import settings
from app.model import (
    DesignFact,
    DesignFactLink,
    Room,
    RoomMember,
    SemanticMemory,
    User,
    Utterance,
)
from app.model.agent import EvidenceProposal
from app.repository.memory_repository import MemoryRepository
from app.service.agent.evidence_ranking_service import EvidenceRankingService
from app.service.agent.memory_retrieval_service import MemoryRetrievalService
from app.service.agent.nli_service import NliService
from app.service.agent.realtime_agent_result_service import RealtimeAgentResultService
from app.service.utterance.auto_utterance_service import AutoUtteranceService
from app.service.websocket.connection_manager import RoomConnectionManager
from scripts.bench_evidence import CUTOFF, DATA, ROOM, TOPIC, USER, scores, seed, vector
from scripts.bench_evidence_index import ann_recall
from scripts.meeting_replay.database import isolated_sessions

OTHER = UUID(int=150)
MEMBER = UUID(int=151)


def query(**overrides):
    return EvidenceQuery(
        **(
            dict(
                room_id=ROOM,
                requester_id=MEMBER,
                purpose="rationale",
                mode="direct",
                text="A사 번호키 왜 제외했지",
                embedding=vector(1),
                cutoff=CUTOFF,
            )
            | overrides
        )
    )


@pytest.fixture
def sessions():
    if os.getenv("NODEXR_CI_POSTGRES") != "1":
        pytest.skip("requires isolated PostgreSQL")
    with isolated_sessions() as factory:
        seed(factory, json.loads((DATA / "evidence.json").read_bytes()))
        with factory.begin() as db:
            db.add(Room(room_id=OTHER, topic="다른 회의"))
            db.add(User(user_id=MEMBER, nickname="member"))
            db.flush()
            db.add(
                RoomMember(
                    room_id=ROOM, user_id=MEMBER, state="JOINED", role="TEAMMATE"
                )
            )
            db.add(
                DesignFact(
                    room_id=OTHER,
                    design_fact_id=OTHER,
                    fact_type="RATIONALE",
                    status="ACTIVE",
                    content="A사 번호키",
                    created_at=CUTOFF,
                    embedding=vector(1),
                )
            )
            db.add(
                Utterance(
                    room_id=OTHER,
                    user_id=MEMBER,
                    utterance_id=OTHER,
                    original_text="A사 번호키",
                    created_at=CUTOFF,
                    embedding=vector(1),
                )
            )
            db.flush()
            db.add(
                DesignFactLink(
                    room_id=ROOM,
                    from_fact_id=OTHER,
                    to_fact_id=UUID(int=1),
                    link_type="SUPPORTS",
                    created_at=CUTOFF,
                )
            )
        yield factory


def test_rank_and_metrics():
    item = Candidate(kind="fact", id=uuid4(), text="a", topic_id=None)
    other = item.model_copy(update={"kind": "utterance", "text": "b"})
    rank = EvidenceRankingService()
    result = rank.rank("a", [item, item, other], [other, item], top_k=5)
    assert len(result) == 2 and result[0].score == result[1].score
    rank = EvidenceRankingService(
        reranker=lambda q, texts: [0.9 if x == "b" else 0.2 for x in texts], minimum=0.6
    )
    assert [x.text for x in rank.rank("a", [item, other], [], top_k=1)] == ["b"]
    assert scores([3, 1], [1])[:2] == [1, 0.5]
    assert scores([1], []) is None
    assert ann_recall([1, 2], [2, 2]) == 0.5
    assert ann_recall([], []) is None


def test_nli_abstains_and_validates():
    assert NliService().predict_pairs([("a", "b")])[0].neutral == 1
    with pytest.raises(ValueError):
        NliService(lambda pairs: []).predict_pairs([("a", "a")])
    with pytest.raises(ValueError):
        NliService(
            lambda pairs: [dict(entailment=0.9, neutral=0.3, contradiction=0)]
        ).predict_pairs([("a", "a")])
    for invalid in [
        dict(mode="internal"),
        dict(purpose="guard"),
        dict(mode="proposal"),
        dict(mode="internal", purpose="guard", history=True),
        dict(cutoff=datetime.now(timezone.utc) + timedelta(days=1)),
    ]:
        with pytest.raises(ValueError):
            query(**invalid)


def test_forbidden_requests_do_not_search(sessions):
    service = MemoryRetrievalService(session_factory=sessions)
    service.search_repository.context = Mock(
        side_effect=AssertionError("retrieval entered")
    )
    request = query(mode="proposal", proposal_id=uuid4())
    service.propose(
        request, expires_at=datetime.now(timezone.utc) + timedelta(minutes=1)
    )
    with pytest.raises(PermissionError):
        service.search(request)
    with pytest.raises(PermissionError):
        service.decide(request, leader_id=MEMBER, approve=True)
    service.decide(request, leader_id=USER, approve=False)
    with pytest.raises(PermissionError):
        service.decide(request, leader_id=USER, approve=True)
    for q in [request, query(room_id=OTHER), query(requester_id=uuid4())]:
        with pytest.raises(PermissionError):
            service.search(q)
    for model, changes in [
        (RoomMember, dict(state="LEFT")),
        (Room, dict(is_active=False)),
    ]:
        with sessions.begin() as db:
            db.execute(update(model).where(model.room_id == ROOM).values(**changes))
        with pytest.raises(PermissionError):
            service.search(query())
    service.search_repository.context.assert_not_called()


def test_scope_expiry_concurrent_consumption(sessions):
    service = MemoryRetrievalService(session_factory=sessions)

    def approved():
        q = query(mode="proposal", proposal_id=uuid4())
        service.propose(q, expires_at=datetime.now(timezone.utc) + timedelta(minutes=1))
        service.decide(q, leader_id=USER, approve=True)
        return q

    expired = approved()
    with sessions.begin() as db:
        db.execute(update(EvidenceProposal).values(expires_at=CUTOFF))
    q = approved()
    for changed in [
        expired,
        q.model_copy(update={"history": True}),
        q.model_copy(update={"text": "변경"}),
        q.model_copy(update={"requester_id": USER}),
        q.model_copy(update={"topic_context": (TOPIC,)}),
    ]:
        with pytest.raises(PermissionError):
            service.search(changed)

    def execute(_):
        try:
            return service.search(q).recipient_id
        except PermissionError:
            return None

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(execute, range(2)))
    assert results.count(MEMBER) == 1 and results.count(None) == 1
    with pytest.raises(PermissionError):
        service.search(q)


def test_temporal_scope_history_graph_and_fallback(sessions, monkeypatch):
    service = MemoryRetrievalService(session_factory=sessions, top_k=20, minimum=0)
    q = query()
    current = service.search(q)
    assert not {12, 212, 150, 5, 205} & {c.id.int for c in current.candidates}
    assert not any(OTHER in (l.from_fact_id, l.to_fact_id) for l in current.links)
    assert all(
        s.source.created_at <= CUTOFF and s.source.user_id == USER
        for s in current.checks
    )
    assert all(s.source.utterance_id.int not in (150, 205, 212) for s in current.checks)
    past = query(text="이전 결정", embedding=vector(3), history=True)
    bundle = service.search(past)
    result = cite(
        past,
        bundle,
        CitationChoice(
            sufficient=True, fact_ids=[UUID(int=5)], source_ids=[UUID(int=205)]
        ),
    )
    assert "이전 이력" in result["responses"][0].message
    guard = service.search(query(purpose="guard", mode="internal"))
    assert guard.recipient_id is None and not guard.checks and not guard.raw
    assert {f.fact_type for f in guard.facts} == {"DECISION", "CONSTRAINT"}
    with pytest.raises(PermissionError):
        cite(q, guard, CitationChoice(sufficient=True, fact_ids=[], source_ids=[]))
    monkeypatch.setattr(settings, "AGENT_RETRIEVAL_FALLBACK_ENABLED", True)
    with sessions.begin() as db:
        db.add(
            SemanticMemory(
                room_id=ROOM,
                memory_type="DECISION",
                content="later",
                time_window_end=CUTOFF + timedelta(seconds=1),
                created_at=CUTOFF,
            )
        )
        db.flush()
        args = dict(
            room_id=ROOM, topic_id=TOPIC, embedding=vector(1), top_k=20, cutoff=CUTOFF
        )
        assert not MemoryRepository().retrieve_memories(
            db, **args, memory_types=["DECISION"]
        )
        assert {
            f.design_fact_id.int
            for f in MemoryRepository().retrieve_facts(
                db, **args, fact_types=["DECISION"], statuses=["CONFIRMED"]
            )
        } == {1}


def test_one_hop_no_unrelated_citations_and_no_reason(sessions):
    q = query()
    service = MemoryRetrievalService(
        session_factory=sessions, top_k=1, targets=("fact",), channels=("lexical",)
    )
    with sessions.begin() as db:
        db.add(
            DesignFactLink(
                room_id=ROOM,
                from_fact_id=UUID(int=8),
                to_fact_id=UUID(int=2),
                link_type="SUPPORTS",
                created_at=CUTOFF,
            )
        )
    q = query(text="제외 결정")
    bundle = service.search(q)
    assert bundle.candidates[0].id == UUID(int=1)
    assert {f.design_fact_id.int for f in bundle.facts} == {1, 2, 3}

    def choose(facts, sources):
        return CitationChoice(
            sufficient=True,
            fact_ids=[UUID(int=i) for i in facts],
            source_ids=[UUID(int=i + 200) for i in sources],
        )

    result = cite(query(), bundle, choose([1, 2], [2, 2]))
    assert bundle.cited_ids == [UUID(int=202)]
    assert result["responses"][0].source_utterance_ids == bundle.cited_ids
    for choice in [
        choose([1], [1]),
        choose([1, 2], [2, 8]),
        choose([1, 2], [2, 12]),
        choose([1, 8], [8]),
    ]:
        assert not cite(query(), bundle, choice)["responses"][0].source_utterance_ids
    with sessions.begin() as db:
        db.execute(
            update(DesignFact)
            .where(DesignFact.design_fact_id == UUID(int=2))
            .values(status="SUPERSEDED")
        )
    no_reason = service.search(q)
    assert not cite(query(), no_reason, choose([1], [1]))["responses"][
        0
    ].source_utterance_ids


@pytest.mark.parametrize("broadcast", [True, False])
@pytest.mark.parametrize("background", [True, False])
def test_recall_only_to_requester(sessions, monkeypatch, broadcast, background):
    manager = RoomConnectionManager()
    monkeypatch.setattr(settings, "ROOM_EVENT_BROADCAST_ENABLED", broadcast)
    monkeypatch.setattr(ws_room_event, "room_ws_manager", manager)
    sockets = [AsyncMock() for _ in range(3)]

    async def run():
        for socket, (room, user) in zip(
            sockets, [(ROOM, MEMBER), (ROOM, USER), (OTHER, USER)]
        ):
            await manager.connect(room_id=room, user_id=user, websocket=socket)
        answer = dict(
            sufficient=True,
            fact_ids=[str(UUID(int=i)) for i in (1, 2)],
            source_ids=[str(UUID(int=202))],
        )
        recall = RationaleRecallGraph(
            retrieval_service=MemoryRetrievalService(session_factory=sessions),
            llm=RunnableLambda(lambda _: AIMessage(content=json.dumps(answer))),
        )
        result = await recall.answer(query())
        assert not result.get("errors")
        assert len(result["source_utterances"]) == 1
        events = await RealtimeAgentResultService(
            session_factory=sessions, asset_adapter=Mock()
        ).persist_and_build_events(
            room_id=ROOM,
            user_id=MEMBER,
            topic_id=TOPIC,
            utterance_id=uuid4(),
            alerts=[],
            generation_requests=[],
            responses=result["responses"],
            retrieved_facts=result["retrieved_facts"],
            source_utterances=result["source_utterances"],
        )
        if background:
            agent = AsyncMock()
            agent.ainvoke.return_value = {"ws_events": events}
            service = AutoUtteranceService(
                Mock(), realtime_agent_graph=agent, ws_manager=manager
            )
            await service._run_agent_and_push(
                room_id=ROOM,
                user_id=MEMBER,
                topic_id=TOPIC,
                utterance_id=uuid4(),
                original_text="왜",
                normalized_text="왜",
                embedding=vector(1),
            )
        else:
            await ws_room_event.send_server_events(
                websocket=sockets[0], server_events=events
            )
        assert [s.send_json.await_count for s in sockets] == [1, 0, 0]
        evidence = sockets[0].send_json.await_args.args[0]["payload"]["evidence"]
        assert [u["utterance_id"] for u in evidence["related_utterances"]] == [
            str(UUID(int=202))
        ]

    asyncio.run(run())


def test_proposal_schema_roundtrip(sessions):
    revision = importlib.import_module(
        "app.alembic.versions.20261219_03_evidence_proposals"
    )
    with sessions.begin() as db:
        conn = db.connection()
        with Operations.context(MigrationContext.configure(conn)):
            revision.downgrade()
            assert not inspect(conn).has_table("evidence_proposals")
            revision.upgrade()
            assert inspect(conn).has_table("evidence_proposals")


def test_indexes_present_only_after_original_revision(sessions):
    revision = importlib.import_module(
        "app.alembic.versions.20260916_01_vector_hnsw_indexes"
    )
    with sessions.begin() as db:
        conn = db.connection()
        with Operations.context(MigrationContext.configure(conn)):
            revision.upgrade()
            indexes = conn.exec_driver_sql(
                "SELECT tablename FROM pg_indexes WHERE schemaname=current_schema() AND indexdef LIKE '%%USING hnsw%%'"
            ).scalars()
            assert set(indexes) == {"design_facts", "semantic_memories", "topics"}
            revision.downgrade()


def test_invalid_model_citation_or_contradiction_is_not_exposed(sessions):
    bad = NliService(
        lambda pairs: [dict(entailment=0, neutral=0, contradiction=1) for _ in pairs]
    )
    q = query()
    s = MemoryRetrievalService(session_factory=sessions, nli=bad)
    selection = dict(
        sufficient=True,
        source_ids=[str(UUID(int=202))],
        fact_ids=[str(UUID(int=i)) for i in (1, 2)],
        confirmed_pairs=[[str(UUID(int=202)), str(UUID(int=2))]],
    )
    for body in [json.dumps(selection), "invalid output"]:
        graph = RationaleRecallGraph(
            retrieval_service=s, llm=RunnableLambda(lambda _: AIMessage(content=body))
        )
        result = asyncio.run(graph.answer(q))
        assert not result["responses"][0].source_utterance_ids
        assert not result.get("source_utterances")
    with sessions.begin() as db:
        db.execute(
            update(DesignFact)
            .where(DesignFact.design_fact_id == UUID(int=2))
            .values(content="A사 번호키 가격 예산 초과", updated_at=CUTOFF)
        )
    recall = RationaleRecallGraph(
        retrieval_service=MemoryRetrievalService(session_factory=sessions),
        llm=RunnableLambda(lambda _: AIMessage(content=json.dumps(selection))),
    )
    assert asyncio.run(recall.answer(q))["responses"][0].source_utterance_ids == [
        UUID(int=202)
    ]


def test_raw_source_and_denied_proposal_skip_model(sessions):
    service = MemoryRetrievalService(session_factory=sessions)
    q = query(text="지문 인식기", embedding=vector(3))
    result = cite(
        q,
        service.search(q),
        CitationChoice(sufficient=True, source_ids=[UUID(int=211)], fact_ids=[]),
    )
    assert result["responses"][0].source_utterance_ids == [UUID(int=211)]
    llm = Mock(side_effect=AssertionError("unapproved model invocation"))
    graph = RationaleRecallGraph(retrieval_service=service, llm=RunnableLambda(llm))
    denied = query(mode="proposal", proposal_id=uuid4())
    result = asyncio.run(graph.answer(denied))
    assert result == {"errors": ["rationale_retrieval_failed"]}
    llm.assert_not_called()


def test_membership_revoked_during_answer(sessions):
    def leave(_):
        with sessions.begin() as db:
            db.execute(
                update(RoomMember)
                .where(RoomMember.user_id == MEMBER)
                .values(state="LEFT")
            )
        return AIMessage(
            content=json.dumps(
                dict(
                    sufficient=True,
                    source_ids=[str(UUID(int=202))],
                    fact_ids=[str(UUID(int=i)) for i in (1, 2)],
                )
            )
        )

    graph = RationaleRecallGraph(
        retrieval_service=MemoryRetrievalService(session_factory=sessions),
        llm=RunnableLambda(leave),
    )
    assert asyncio.run(graph.answer(query())) == {"errors": ["recall_recipient_left"]}


def test_rejects_cross_supplier_and_disconnected_selections(sessions):
    q = query(text="B사 번호키 대안")
    bundle = MemoryRetrievalService(session_factory=sessions, top_k=20).search(q)

    def selected(*ids):
        return CitationChoice(
            sufficient=True,
            fact_ids=[UUID(int=x) for x in ids],
            source_ids=[UUID(int=x + 200) for x in ids],
        )

    assert cite(q, bundle, selected(4))["responses"][0].source_utterance_ids == [
        UUID(int=204)
    ]
    for choice in (selected(1), selected(1, 4), selected(4, 8)):
        assert not cite(q, bundle, choice)["responses"][0].source_utterance_ids
