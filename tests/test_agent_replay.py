import asyncio
import json
from copy import deepcopy
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from app.agent.schema.replay_schema import StepObservation
from scripts.meeting_replay.barriers import dispatch_probe, race
from scripts.meeting_replay.evaluation import classification, review_responses, score
from scripts.meeting_replay.legacy import check_garden, legacy_events
from scripts.meeting_replay.runner import Event, first_failure, replay
from scripts.run_agent_replay import publish_summary


def test_equal_time_uses_sequence_and_snapshots_mutable_values():
    events = [Event(1, "utterance", "leader"), Event(1, "part", "engineer")]
    seen = []

    async def dispatch(e):
        seen.append(e.kind)
        return {"seen": seen}

    trace = asyncio.run(replay(events, dispatch))
    labels = [
        {"at_ms": 1, "seen": ["utterance"]},
        {"at_ms": 1, "seen": ["utterance", "part"]},
    ]
    assert first_failure(trace, labels, events) is None
    assert first_failure(trace[::-1], labels, events) == "0.seq"
    for field, value in (("actor", "leader"), ("kind", "utterance"), ("seq", True)):
        corrupt = deepcopy(trace)
        corrupt[1][field] = value
        assert first_failure(corrupt, labels, events) == f"1.{field}"
    with pytest.raises(ValueError):
        first_failure(trace, labels, events[:1])


def test_failure_is_not_dropped_from_task_or_intent_denominators():
    events = [Event(1, "utterance"), Event(2, "utterance")]
    truth = [{"at_ms": i, "move": "ASK", "route": [], "guides": ["A"]} for i in (1, 2)]

    async def dispatch(e):
        if e.at_ms == 2:
            raise TimeoutError()
        return {"move": "ASK", "route": [], "guides": ["A"]}

    result = score(asyncio.run(replay(events, dispatch)), truth, events, [])
    assert result["timeouts"] == result["missing_responses"] == 1
    assert not result["task_success"] and result["error_rate"] == 0.5
    assert result["move"]["classes"]["ASK"]["recall"] == 0.5
    assert result["grounded_rate"] is None
    assert classification([])["macro_f1"] is None


def test_review_bound_to_answer_and_sources():
    responses = {2: (["A"], ["fact"])}

    def evaluate(reviews):
        return review_responses(
            responses,
            dataset="abc",
            method="rules",
            reviews=reviews,
            judge=lambda a, b: True,
        )[0]

    initial = evaluate({})
    assert initial["human"] is None
    approved = {initial["id"]: False}
    assert evaluate(approved)["human"] is False
    responses[2][1].append("another")
    assert evaluate(approved)["human"] is None
    assert "another" not in json.dumps(evaluate(approved))


def test_only_approved_aggregates_in_langsmith_payload():
    client = Mock()
    stats = {
        "tasks": 2,
        "successes": 1,
        "errors": 0,
        "grounded_rate": None,
        "raw": "private",
    }
    publish_summary(
        {"repetitions": 1, "summary": {"rules": stats, "fixed": stats}}, client
    )
    assert "private" not in str(client.create_run.call_args)
    client.create_run.assert_called_once()


def test_replay_contract_rejects_future_and_unretrieved_evidence():
    step = {
        "room": 0,
        "seq": 4,
        "at_ms": 5,
        "topic": {"primary": 0},
        "memory": {"pending": [4], "reflected": [0], "budget": [10000]},
        "guard": {"violated": True, "kind": "CONSTRAINT"},
        "intervention": {"guides": ["CONSTRAINT_VIOLATION"]},
    }
    for bad in ([5], [1], [0, 0]):
        with pytest.raises(ValidationError):
            StepObservation(**step, evidence={"retrieved": [0], "cited": bad})


def test_existing_scenarios_never_export_purpose_or_labels():
    for name in ("garden", "dummy", "invention"):
        stream = legacy_events(name)
        assert stream and all(
            set(vars(e)) == {"at_ms", "kind", "actor", "text"} for e in stream
        )
        assert [e.at_ms for e in stream] == sorted(e.at_ms for e in stream)
    garden = asyncio.run(check_garden())
    assert len(garden["expected"]) == garden["move"]["n"]


@pytest.mark.parametrize("asset", ["2D", "3D"])
def test_race_with_both_tie_breaks(asset):
    for cancel_first in (True, False):
        result = asyncio.run(race(asset, cancel_first))
        assert result["states"] == {
            "a": "CANCELLED",
            "b": "COMPLETED",
            "c": "CANCELLED" if cancel_first else "COMPLETED",
        }
        assert result["error"] is None
        assert (
            not result["duplicate_finals"]
            and not result["late_effects"]
            and not result["failed_steps"]
        )


@pytest.mark.parametrize("asset", ["IMAGE_2D", "MODEL_3D"])
def test_forced_parallel_generation_is_dispatched_once(asset, request):
    probe = asyncio.run(dispatch_probe(asset))
    assert probe["calls"] == 1 and not probe["agent_errors"]
    for name in ("before_guard_release", "id_present", "id_at_client"):
        request.node.user_properties.append((name, probe[name]))


@pytest.mark.parametrize("failed", [True, False])
def test_classifier_and_embedding_overlap_without_sharing_the_session(
    monkeypatch, failed
):
    from threading import Event as Flag
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from app.agent.schema.realtime_agent_schema import AnnotationDraft
    from app.core.config import settings
    from app.service.utterance.auto_utterance_service import AutoUtteranceService

    monkeypatch.setattr(settings, "TOPIC_ROUTING_MODE", "embedding")
    monkeypatch.setattr(settings, "AGENT_GUARD_GATING_MODE", "annotation")
    monkeypatch.setattr(settings, "AGENT_WAKE_WORD_REQUIRED", True)
    monkeypatch.setattr(settings, "AGENT_ASYNC_DISPATCH_ENABLED", False)
    entering, classified = Flag(), Flag()

    def embed(text):
        entering.set()
        assert classified.wait(3)
        return [1.0] * 768

    async def classify(text):
        while not entering.is_set():
            await asyncio.sleep(0)
        classified.set()
        if failed:
            raise TimeoutError()
        return AnnotationDraft(
            dialogue_move="PROPOSE", stance="FOR", model_version="demo"
        )

    db = Mock()
    graph = SimpleNamespace(ainvoke=AsyncMock(return_value={}))
    service = AutoUtteranceService(
        db,
        room_repository=Mock(),
        topic_routing_service=Mock(),
        embedding_service=SimpleNamespace(embed_text=embed),
        intent_classifier=classify,
        utterance_repository=Mock(),
        realtime_agent_graph=graph,
    )
    service.utterance_repository.create.return_value = SimpleNamespace(
        utterance_id=uuid4()
    )
    service.topic_routing_service.route_topic.return_value = uuid4()

    async def run():
        async with asyncio.timeout(5):
            return await service.handle_auto_utterance(
                room_id=uuid4(), user_id=uuid4(), payload={"utterance": "고무로 하자"}
            )

    assert asyncio.run(run())[0]["event_type"] == "UTTERANCE_CREATED"
    assert classified.is_set()
    annotation = graph.ainvoke.await_args.kwargs["annotation"]
    if failed:
        assert annotation is None
    else:
        assert annotation.dialogue_move == "PROPOSE"
    db.commit.assert_called_once()
