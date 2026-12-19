"""격리된 실제 PostgreSQL에서 이력, 배치 충돌과 복구를 검사한다."""

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from importlib import import_module
from threading import Barrier
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select

from app.agent.schema.reflection_batch_schema import (
    TopicResegmentAssignment,
    TopicResegmentResult,
)
from app.agent.schema.working_memory_schema import Claim
from app.core.config import settings
from app.model import (
    DesignFact,
    DesignFactLink,
    DesignFactUtteranceLink,
    GraphEvent,
    MemoryEvent,
    ReflectionRequest,
    RoomMember,
    SemanticMemory,
    Topic,
    Utterance,
)
from app.repository.reflection_batch_repository import ReflectionBatchRepository
from app.service.agent.working_memory_service import WorkingMemoryService
from scripts.meeting_replay.budget import ROOM, USERS, BudgetMeeting
from scripts.meeting_replay.database import isolated_sessions

pytestmark = pytest.mark.skipif(
    os.getenv("NODEXR_CI_POSTGRES") != "1", reason="requires test pgvector"
)
TOPIC = UUID(int=20)
OTHER = UUID(int=21)


@pytest.fixture
def meeting():
    with isolated_sessions() as sessions:
        fixture = BudgetMeeting(sessions)
        fixture.batch.resume.set()
        with sessions.begin() as db:
            db.add_all([Topic(room_id=ROOM, topic_id=t, summary="설계") for t in (TOPIC, OTHER)])
        yield fixture


def utterance(db, text="예산 100000원", *, topic=TOPIC, state="NOREFLECT", actor="leader"):
    u = Utterance(
        room_id=ROOM,
        user_id=USERS[actor],
        original_text=text,
        topic_id=topic,
        state=state,
        created_at=datetime.now(UTC) - timedelta(minutes=10),
    )
    db.add(u)
    db.flush()
    return u.utterance_id


def service(db, actor="leader", room=ROOM):
    return WorkingMemoryService(db, room_id=room, actor_id=USERS[actor])


def propose(db, version=0, amount="100000", condition=""):
    return service(db).propose(
        event_id=uuid4(),
        utterance_id=utterance(db, f"예산 {amount}원"),
        expected_version=version,
        claim=Claim(
            target="선반",
            dimension="총예산",
            condition=condition,
            value=amount,
            unit="원",
            kind="CONSTRAINT",
        ),
    )


def request(db, version=0, amount="100000", condition=""):
    p = propose(db, version, amount, condition)
    return service(db).request_confirmation(
        event_id=uuid4(), proposal_id=p.proposal_id, expected_version=p.version
    )


def decide(db, pending, yes=True):
    return service(db).decide(
        event_id=uuid4(),
        proposal_id=pending.proposal_id,
        expected_version=pending.version,
        approve=yes,
    )


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


def test_history_permissions_conditions_rejection_and_replacement(meeting):
    with meeting.sessions.begin() as db:
        p = propose(db)
        with pytest.raises(ValueError):
            decide(db, p)
        with pytest.raises(ValueError):
            service(db).request_confirmation(
                event_id=uuid4(), proposal_id=p.proposal_id, expected_version=0
            )
        pending = service(db).request_confirmation(
            event_id=uuid4(), proposal_id=p.proposal_id, expected_version=1
        )
        with pytest.raises(PermissionError):
            service(db, "designer").decide(
                event_id=uuid4(), proposal_id=p.proposal_id, expected_version=2, approve=True
            )
        with pytest.raises(PermissionError):
            service(db, room=UUID(int=5)).read_as_of()
        with pytest.raises(ValueError):
            service(db).propose(
                event_id=uuid4(),
                utterance_id=uuid4(),
                claim=Claim.model_validate(p.claim),
                expected_version=2,
            )
        old = decide(db, pending)
        refused = decide(db, request(db, 3, "130000"), False)
        canceled = propose(db, refused.version, "140000")
        withdrawn = service(db).withdraw(
            event_id=uuid4(), proposal_id=canceled.proposal_id, expected_version=canceled.version
        )
        assert refused.status == withdrawn.status == "REJECTED"
        assert service(db).read_as_of()[0].fact_id == old.fact_id
        new = decide(db, request(db, withdrawn.version, "120000"))
        separate = decide(db, request(db, 0, "80000", "소형"))
        view = service(db, "designer").read_as_of()
        assert {e.fact_id for e in view if e.is_decision_basis} == {new.fact_id, separate.fact_id}
        before = service(db).read_as_of(old.seq)
        assert len(before) == 1 and before[0].fact_id == old.fact_id and before[0].until is None
        history = service(db).read_as_of(history=True)
        past = next(e for e in history if e.event_id == old.event_id)
        assert past.status == "SUPERSEDED" and past.until == new.seq and not past.is_decision_basis
        link = db.scalar(select(DesignFactLink))
        assert (link.link_type, link.from_fact_id, link.to_fact_id) == (
            "SUPERSEDES",
            new.fact_id,
            old.fact_id,
        )
        assert count(db, DesignFactUtteranceLink) == 3
        assert count(db, ReflectionRequest) == 1
        member = db.scalar(select(RoomMember).where(RoomMember.user_id == USERS["designer"]))
        member.state = "LEFT"
        db.flush()
        with pytest.raises(PermissionError):
            service(db, "designer").read_as_of()


def test_concurrent_duplicate_is_idempotent_and_payload_is_bound(meeting):
    with meeting.sessions.begin() as db:
        p = request(db)
    barrier = Barrier(2)
    params = {
        "event_id": uuid4(),
        "proposal_id": p.proposal_id,
        "expected_version": 2,
        "approve": True,
    }

    def compete(_):
        with meeting.sessions.begin() as db:
            barrier.wait(timeout=5)
            return service(db).decide(**params).fact_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(compete, range(2))
    assert first == second
    with meeting.sessions.begin() as db:
        assert count(db, MemoryEvent) == 3
        assert count(db, DesignFactUtteranceLink) == 1
        with pytest.raises(ValueError):
            service(db).decide(**{**params, "approve": False})


def test_competing_approval_cannot_resurrect_older_proposal(meeting):
    with meeting.sessions.begin() as db:
        old = request(db)
        latest = decide(db, request(db, 2, "120000"))
        with pytest.raises(ValueError):
            service(db).decide(
                event_id=uuid4(),
                proposal_id=old.proposal_id,
                expected_version=latest.version,
                approve=True,
            )
        assert service(db).read_as_of()[0].fact_id == latest.fact_id


def test_paused_batch_rechecks_approval_and_preserves_new_value(meeting):
    async def scenario():
        with meeting.sessions.begin() as db:
            old = decide(db, request(db))
        meeting.batch.resume.clear()
        worker = asyncio.create_task(meeting.scheduler.run_once())
        await asyncio.wait_for(meeting.batch.loaded.wait(), 5)
        with meeting.sessions.begin() as db:
            new = decide(db, request(db, old.version, "120000"))
        await meeting.scheduler.run_requested()
        with meeting.sessions() as db:
            assert service(db).read_as_of()[0].claim["value"] == "120000"
            assert db.scalar(select(ReflectionRequest)).processed_at is None
        meeting.batch.resume.set()
        await worker
        assert not meeting.scheduler._failure_counts
        await meeting.scheduler.run_requested()
        with meeting.sessions() as db:
            assert db.scalar(select(ReflectionRequest)).processed_at is not None
            fact = db.get(DesignFact, new.fact_id)
            assert db.get(DesignFact, old.fact_id).status == "SUPERSEDED"
            assert db.get(SemanticMemory, fact.semantic_memory_id).content == "선반 총예산 120000원"
            assert set(db.scalars(select(Utterance.state))) == {"REFLECT"}
            assert service(db).read_as_of()[0].source_ids == new.source_ids

    asyncio.run(scenario())


def test_failure_rolls_back_topic_routing_resegmentation_and_markers(meeting, monkeypatch):
    with meeting.sessions.begin() as db:
        uid = utterance(db, "예산 10000원", topic=None)
        db.add(GraphEvent(room_id=ROOM, event_type="NODE_CREATE"))
        pending = request(db)
    monkeypatch.setattr(settings, "BATCH_TOPIC_RESEGMENT_ENABLED", True)
    meeting.batch.resegment_topics = AsyncMock(
        return_value=TopicResegmentResult(
            assignments=[TopicResegmentAssignment(utterance_id=uid, new_topic_group="budget")]
        )
    )
    repository = meeting.scheduler.service.utterance_repository
    real = repository.mark_reflected

    def fail(rows):
        real(rows)
        raise RuntimeError("injected")

    with monkeypatch.context() as patch:
        patch.setattr(repository, "mark_reflected", fail)
        asyncio.run(meeting.scheduler.run_once())
    assert meeting.scheduler._failure_counts == {ROOM: 1}
    with meeting.sessions() as db:
        assert db.get(Utterance, uid).topic_id is None
        assert count(db, Topic) == 2 and count(db, SemanticMemory) == 0
        assert count(db, DesignFactUtteranceLink) == 0
        assert set(db.scalars(select(Utterance.state))) == {"NOREFLECT"}
        assert db.scalar(select(GraphEvent)).processed_at is None
        assert service(db).read_as_of()[0].event_id == pending.event_id
    asyncio.run(meeting.scheduler.run_once())
    with meeting.sessions() as db:
        assert db.get(Utterance, uid).topic_id not in (None, TOPIC, OTHER)
        assert count(db, Topic) == 3 and count(db, SemanticMemory) == 1
        assert count(db, DesignFactUtteranceLink) == 1
        assert db.scalar(select(GraphEvent)).processed_at is not None
        assert set(db.scalars(select(Utterance.state))) == {"REFLECT"}


def test_trigger_scope_merge_restart_skip_and_end_over_five_pages(meeting, monkeypatch):
    monkeypatch.setattr(settings, "REFLECTION_BATCH_MAX_UTTERANCES", 1)
    with meeting.sessions.begin() as db:
        skipped = utterance(db, state="SKIP")
        oldest = utterance(db)
        targets = [utterance(db, topic=OTHER) for _ in range(7)]
        for reason in ["summary_requested", "unresolved_shift"]:
            ReflectionBatchRepository.enqueue(
                db, room_id=ROOM, topic_id=TOPIC, request_id=uuid4(), reason=reason
            )
        db.add(GraphEvent(room_id=ROOM, event_type="NODE_CREATE"))
    asyncio.run(meeting.scheduler.run_requested())
    with meeting.sessions() as db:
        assert db.get(Utterance, oldest).state == "REFLECT"
        assert db.scalar(select(GraphEvent)).processed_at is None
        assert all(db.get(Utterance, u).state == "NOREFLECT" for u in targets)
    # 한도와 정확히 같은 페이지를 읽고 종료되어도 새 워커가 나머지를 확인한다.
    worker = type(meeting.scheduler)(
        session_factory=meeting.sessions,
        service=meeting.scheduler.service,
        graph=meeting.scheduler.graph,
    )
    asyncio.run(worker.run_requested())
    asyncio.run(worker.run_room_until_drained(ROOM, retry_delay_seconds=0))
    with meeting.sessions() as db:
        assert not ReflectionBatchRepository.pending(db)
        assert all(db.get(Utterance, u).state == "REFLECT" for u in targets)
        assert db.get(Utterance, skipped).state == "SKIP"
        assert db.scalar(select(GraphEvent)).processed_at is not None


def test_migration_preserves_legacy_and_restores_new_links(meeting):
    migration = import_module("app.alembic.versions.20261219_02_working_memory")
    with meeting.sessions.begin() as db:
        first = decide(db, request(db))
        second = decide(db, request(db, 3, "120000"))
        with Operations.context(MigrationContext.configure(db.connection())):
            migration.downgrade()
            assert count(db, DesignFactLink) == 0
            assert db.get(DesignFact, first.fact_id).status == "SUPERSEDED"
            migration.upgrade()
        assert count(db, DesignFactLink) == 1
        assert service(db).read_as_of()[0].fact_id == second.fact_id
        assert (
            db.scalar(select(MemoryEvent).where(MemoryEvent.room_id == UUID(int=5))).status
            == "ACTIVE"
        )


def test_observation_does_not_approve_and_batch_source_counts_once(meeting):
    with meeting.sessions.begin() as db:
        uid = utterance(db, "예산 10000원")
        service(db).observe(utterance_id=uid)
        inferred = service(db).read_as_of()
        assert len(inferred) == 1 and not inferred[0].is_decision_basis
    asyncio.run(meeting.scheduler.run_once())
    with meeting.sessions.begin() as db:
        view = service(db).read_as_of()
        assert len(view) == 1 and view[0].action == "batch"
        assert view[0].source_ids == [uid] and not view[0].is_decision_basis
        assert service(db).read_as_of(inferred[0].seq) == inferred
        proposal = service(db).propose(
            event_id=uuid4(),
            utterance_id=uid,
            expected_version=0,
            claim=Claim(
                target="선반", dimension="총예산", value="10000", unit="원", kind="CONSTRAINT"
            ),
        )
        pending = service(db).request_confirmation(
            event_id=uuid4(), proposal_id=proposal.proposal_id, expected_version=1
        )
        approved = decide(db, pending)
        assert [i.fact_id for i in service(db).read_as_of()] == [approved.fact_id]
    # 이미 REFLECT인 출처도 다음 정기 실행 때 장기 기억에 저장된다.
    asyncio.run(meeting.scheduler.run_once())
    with meeting.sessions() as db:
        assert db.get(DesignFact, approved.fact_id).semantic_memory_id is not None
        assert db.get(DesignFact, view[0].fact_id).status == "SUPERSEDED"


def test_rejected_source_cannot_return_as_active_batch_constraint(meeting):
    with meeting.sessions.begin() as db:
        rejected = decide(db, request(db, 0, "10000"), False)
    asyncio.run(meeting.scheduler.run_once())
    with meeting.sessions() as db:
        assert not service(db).read_as_of()
        assert db.get(Utterance, rejected.source_ids[0]).state == "REFLECT"
        assert not db.scalar(select(DesignFact).where(DesignFact.room_id == ROOM))


def test_scope_rejects_foreign_topic_and_skipped_input(meeting):
    with meeting.sessions.begin() as db:
        foreign = Topic(room_id=UUID(int=5), summary="외부")
        db.add(foreign)
        db.flush()
        with pytest.raises(ValueError):
            ReflectionBatchRepository.enqueue(
                db,
                room_id=ROOM,
                topic_id=foreign.topic_id,
                request_id=uuid4(),
                reason="summary_requested",
            )
        for uid in (utterance(db, topic=foreign.topic_id), utterance(db, state="SKIP")):
            with pytest.raises(ValueError):
                service(db).propose(
                    event_id=uuid4(),
                    utterance_id=uid,
                    expected_version=0,
                    claim=Claim(target="의자", dimension="폭", value="30", unit="cm"),
                )
        assert count(db, MemoryEvent) == 0


def test_summary_command_targets_recent_topic_without_reprocessing_command(meeting):
    from unittest.mock import Mock

    from app.service.utterance.auto_utterance_service import AutoUtteranceService

    with meeting.sessions.begin() as db:
        uid = utterance(db)
    with meeting.sessions() as db:
        graph = Mock(ainvoke=AsyncMock(return_value={"events": [], "errors": []}))
        asyncio.run(
            AutoUtteranceService(
                db, embedding_service=meeting.embedding, realtime_agent_graph=graph
            ).handle_auto_utterance(
                room_id=ROOM,
                user_id=USERS["designer"],
                payload={"utterance": "노드베어 이 주제 정리해줘"},
            )
        )
    with meeting.sessions() as db:
        req = db.scalar(select(ReflectionRequest))
        assert req.topic_id == TOPIC and req.reason == "summary_requested"
        assert db.get(Utterance, req.request_id).state == "SKIP"
    asyncio.run(meeting.scheduler.run_requested())
    with meeting.sessions() as db:
        assert db.get(Utterance, uid).state == "REFLECT"
        assert not ReflectionBatchRepository.pending(db)
