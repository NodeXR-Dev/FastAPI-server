"""NX-E02/E03 synthetic dev. Fixed 768d input, real PostgreSQL and WS service."""

import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter_ns
from unittest.mock import AsyncMock, patch

import pytest
from langsmith import tracing_context

from app.core.config import settings
from app.service.utterance.auto_utterance_service import AutoUtteranceService
from scripts.bench_topic_tracker import CASES, summarize
from scripts.meeting_replay.budget import ROOM, USERS, BudgetMeeting
from scripts.meeting_replay.database import FIXED_SETTINGS, isolated_sessions
from scripts.meeting_replay.runner import Event, replay

pytestmark = pytest.mark.skipif(
    os.getenv("NODEXR_CI_POSTGRES") != "1", reason="pgvector"
)
# A/B/C are embedding directions. X is a mixed roof/lock turn.
WORDS = {
    "A": "잠금장치를 보강하자",
    "B": "지붕에 방수포를 쓰자",
    "C": "바닥은 원목으로 하자",
    "X": "지붕과 잠금장치 사이의 간격을 늘리자",
}


class Vectors:
    def embed_text(self, text):
        return [float("잠금" in text), float("지붕" in text), float("바닥" in text)] + [
            0.0
        ] * 765


async def run_meeting(stream, mode):
    enabled = mode != "baseline"
    config = dict(FIXED_SETTINGS)
    config.update(
        TOPIC_TRACKING_ENABLED=enabled,
        TOPIC_CONTEXT_RERANK=mode != "cosine",
        TOPIC_CONFIRM_NEW=mode != "immediate",
        TOPIC_AMBIGUITY_LLM=False,
        TOPIC_TRACKER_MODE="rule",
        TOPIC_CENTROID_MODE="mean",
    )
    names = {}
    with (
        patch.multiple(settings, **config),
        tracing_context(enabled=False),
        isolated_sessions() as sessions,
    ):
        BudgetMeeting(sessions)
        agent = AsyncMock()
        agent.ainvoke.return_value = {}

        async def dispatch(event):
            with sessions() as db:
                service = AutoUtteranceService(
                    db,
                    clock=lambda: datetime.fromtimestamp(
                        1700000000 + event.at_ms / 1000, UTC
                    ),
                    embedding_service=Vectors(),
                    realtime_agent_graph=agent,
                )
                start = perf_counter_ns()
                events = await service.handle_auto_utterance(
                    room_id=ROOM,
                    user_id=USERS[event.actor],
                    payload={"utterance": event.text},
                )
                ms = round((perf_counter_ns() - start) / 1e6, 4)
                uid = events[0]["payload"]["utterance_id"]
                primary = events[0]["payload"]["topic_id"]

                def key(x):
                    return names.setdefault(str(x), len(names))

                data = {"primary": key(primary), "ms": ms}
                if enabled:
                    from uuid import UUID

                    from app.model.topic_tracking import TopicObservation

                    row = (
                        db.query(TopicObservation)
                        .filter_by(utterance_id=UUID(uid))
                        .one()
                    )
                    data.update(
                        active=key(row.active_id),
                        transition=row.transition,
                        related=[key(i) for i in row.related_ids],
                    )
                return data

        rows = await replay(
            [
                Event(i * 7000, "utterance", list(USERS)[i % 3], WORDS[c] + f" {i}")
                for i, c in enumerate(stream)
            ],
            dispatch,
        )
        assert not any(x["error"] for x in rows), rows
        return [x["observed"] for x in rows]


def test_topic_replay():
    folder = Path("artifacts/meeting-replay/topic")
    folder.mkdir(exist_ok=True, parents=True)
    for mode in ("baseline", "immediate", "cosine", "tracked"):
        results = []
        for _ in range(3):
            for stream, truth, shifts in CASES:
                assert len(stream) == len(truth)
                rows = asyncio.run(run_meeting(stream, mode))
                if mode == "tracked":
                    assert [
                        i for i, x in enumerate(rows) if x["transition"] == "shift"
                    ] == [i + 1 for i in shifts]
                    if "X" in stream:
                        assert (
                            rows[2]["transition"] == "pending"
                            and rows[3]["transition"] == "return"
                        )
                        assert rows[10]["related"] == [0] and rows[10]["active"] == 1
                    else:
                        assert (
                            rows[6]["transition"] == "parallel"
                            and rows[6]["active"] == 1
                        )
                results.append(rows)

        def decisions(rows):
            return [{k: v for k, v in r.items() if k != "ms"} for r in rows]

        assert all(
            decisions(r) == decisions(results[i % 2]) for i, r in enumerate(results)
        )
        (folder / f"{mode}.json").write_text(json.dumps(results))

    summarize(folder)


@pytest.fixture
def room():
    with (
        patch.multiple(
            settings,
            **{
                **FIXED_SETTINGS,
                "TOPIC_TRACKING_ENABLED": True,
                "TOPIC_AMBIGUITY_LLM": False,
                "AGENT_GUARD_GATING_MODE": "annotation",
            },
        ),
        tracing_context(enabled=False),
        isolated_sessions() as sessions,
    ):
        BudgetMeeting(sessions)
        yield sessions


def submit(room, text, vector=None, user="designer"):
    agent = AsyncMock()
    agent.ainvoke.return_value = {}
    with room() as db:
        service = AutoUtteranceService(
            db, embedding_service=vector or Vectors(), realtime_agent_graph=agent
        )
        events = asyncio.run(
            service.handle_auto_utterance(
                room_id=ROOM, user_id=USERS[user], payload={"utterance": text}
            )
        )
        return events, agent.ainvoke


def test_noise_reply_command_contract(room):
    from unittest.mock import Mock
    from uuid import UUID

    from app.core.response.exceptions import NotFoundException
    from app.model.memory import Topic, Utterance
    from app.model.topic_tracking import TopicObservation

    blocked = Mock()
    blocked.embed_text.side_effect = AssertionError()
    with (
        patch.dict(USERS, {"foreign": UUID(int=500)}),
        pytest.raises(NotFoundException),
    ):
        submit(room, "음", blocked, "foreign")
    for text in ("음", "네"):
        assert submit(room, text, blocked)[0] == []
    events, agent = submit(room, WORDS["A"])
    assert agent.call_args.kwargs["annotation"].dialogue_move == "PROPOSE"
    reply, agent = submit(room, "네.", blocked, "engineer")
    agent.assert_not_awaited()
    blocked.embed_text.assert_not_called()
    assert reply[0]["payload"]["topic_id"] == events[0]["payload"]["topic_id"]
    _, command = submit(room, "노드베어 지붕 그림 만들어 줘")
    assert command.call_args.kwargs["is_agent_command"]
    with room() as db:
        assert db.query(Utterance).count() == 3
        assert db.query(Utterance).filter_by(state="SKIP").count() == 2
        row = db.query(TopicObservation).filter_by(transition="response").one()
        assert str(row.reply_to) == events[0]["payload"]["utterance_id"]
        assert list(db.query(Topic).one().centroid_embedding) == Vectors().embed_text(
            WORDS["A"]
        )


def test_shift_with_conflict_and_pending_retrieval(room):
    from uuid import UUID

    from app.model.memory import DesignFact, Topic
    from app.model.topic_tracking import TopicObservation
    from app.repository.topic_repository import TopicRepository

    submit(room, WORDS["A"])
    with room.begin() as db:
        old = db.query(Topic).one().topic_id
        db.add(
            DesignFact(
                room_id=ROOM,
                topic_id=old,
                fact_type="CONFLICT",
                status="ACTIVE",
                content="잠금장치 이견",
            )
        )
    submit(room, WORDS["B"])
    with room() as db:
        pending = db.query(TopicObservation).filter_by(transition="pending").one()
        repo = TopicRepository()
        assert repo.search_context(
            db, room_id=ROOM, utterance_id=pending.utterance_id
        ) == ([old], [WORDS["B"]])
        assert (
            repo.search_context(
                db, room_id=UUID(int=5), utterance_id=pending.utterance_id
            )
            is None
        )
        assert len(repo.find_utterance_embeddings(db, room_id=ROOM, topic_id=old)) == 1
    submit(room, "지붕을 다시 검토하자")
    submit(room, "지붕 높이")
    with room() as db:
        row = db.query(TopicObservation).filter_by(reflection_topic_id=old).one()
        assert row.transition == "shift" and row.active_id != old
        assert db.query(Topic).filter_by(status="ACTIVE").count() == 2


def test_room_lock_and_rollback(room):
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import Mock

    from app.model.memory import Topic, Utterance
    from app.model.topic_tracking import TopicObservation
    from app.repository.topic_repository import TopicRepository

    with ThreadPoolExecutor(max_workers=4) as workers:
        futures = []
        for i in range(6):
            vec = Mock()
            vec.embed_text.return_value = [1.0, i / 10] + [0.0] * 766
            futures.append(workers.submit(submit, room, f"설계 {i}", vec))
        for f in futures:
            f.result(timeout=15)
    with (
        patch.object(TopicRepository, "observe", side_effect=ValueError),
        pytest.raises(ValueError),
    ):
        submit(room, WORDS["A"])
    with room() as db:
        assert db.query(Utterance).count() == db.query(TopicObservation).count() == 6
        assert db.query(Topic).one().centroid_embedding[1] == pytest.approx(0.25)


def test_ambiguity_only_in_gray_band(room):
    from unittest.mock import Mock

    from app.model.topic_tracking import TopicObservation

    with (
        patch.object(settings, "TOPIC_AMBIGUITY_LLM", True),
        patch(
            "app.service.utterance.topic_observation_service.judge_pair",
            new_callable=AsyncMock,
            return_value=True,
        ) as judge,
    ):
        submit(room, WORDS["A"])
        submit(room, WORDS["B"])
        vec = Mock()
        vec.embed_text.return_value = [0, 0.5, 0.75**0.5] + [0] * 765
        submit(room, "지붕 바닥", vec)
        judge.assert_awaited_once_with(WORDS["B"], "지붕 바닥")
    with room() as db:
        assert db.query(TopicObservation).filter_by(transition="shift").count() == 1


def test_roundtrip_migration(room):
    from importlib import import_module

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect

    migration = import_module("app.alembic.versions.20261219_01_topic_observations")
    with room.begin() as db:
        conn = db.connection()
        with Operations.context(MigrationContext.configure(conn)):
            migration.downgrade()
            migration.upgrade()
        assert "topic_observations" in inspect(conn).get_table_names()
    submit(room, WORDS["A"])


def test_duplicate_route_keeps_original_and_closed_topic_is_excluded(room):
    from app.model.memory import Topic, Utterance
    from app.model.topic_tracking import TopicObservation
    from app.service.utterance.topic_observation_service import TopicObservationService
    from app.service.utterance.topic_routing_service import TopicRoutingService

    submit(room, WORDS["A"])
    with room.begin() as db:
        router = TopicRoutingService()
        router.lock_room(db, room_id=ROOM)
        item = db.query(Utterance).one()
        old = item.topic_id
        assert (
            TopicObservationService(router).route(
                db,
                item,
                embedding=Vectors().embed_text(WORDS["B"]),
                now=datetime.now(UTC),
            )
            == old
        )
        assert db.query(TopicObservation).count() == 1
        db.query(Topic).one().status = "CLOSED"
    new, _ = submit(room, WORDS["A"])
    assert new[0]["payload"]["topic_id"] != str(old)


def test_provisional_primary_survives_interruption_without_moving_focus(room):
    from app.model.memory import Topic
    from app.model.topic_tracking import TopicObservation
    from app.repository.topic_repository import TopicRepository

    for symbol in "ABAB":
        submit(room, WORDS[symbol])
    with room() as db:
        rows = db.query(TopicObservation).order_by(TopicObservation.seq).all()
        initial, candidate = rows[0].primary_id, rows[1].primary_id
        assert initial != candidate == rows[3].primary_id
        assert all(r.active_id == initial for r in rows)
        assert [
            t.topic_id for t in TopicRepository().find_active_topics(db, room_id=ROOM)
        ] == [initial]
        assert db.get(Topic, candidate).centroid_embedding is None
    submit(room, WORDS["B"])
    with room() as db:
        last = db.query(TopicObservation).order_by(TopicObservation.seq.desc()).first()
        assert last.primary_id == last.active_id == candidate
        assert db.get(Topic, candidate).status == "ACTIVE"
        assert db.query(Topic).count() == 2
