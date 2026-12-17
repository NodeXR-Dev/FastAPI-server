import asyncio
import json
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from scripts.meeting_replay.contracts import Observation, contract_failure
from scripts.meeting_replay.runner import Event, first_failure, replay, write_results


def test_open_loop_hides_future_and_labels_even_after_failure(tmp_path):
    inputs = [Event(0, "utterance", "a", "비공개"), Event(0, "part"), Event(300000, "batch")]
    seen = []

    async def dispatch(event):
        seen.append(event)
        if len(seen) == 1:
            raise RuntimeError("비공개")
        if len(seen) == 2:
            await asyncio.sleep(1)
        return {"count": 1}

    rows = asyncio.run(replay(inputs, dispatch, timeout_s=0.01))
    assert seen == inputs
    assert [r["error"] for r in rows] == ["RuntimeError", "TimeoutError", None]
    assert first_failure(rows, [{"at_ms": e.at_ms, "count": 1} for e in inputs]) == "0.error"
    write_results(tmp_path, {"trace": rows, "cases": []})
    raw = (tmp_path / "trace.json").read_text(encoding="utf-8")
    assert "비공개" not in raw
    assert json.loads(raw)["trace"] == rows
    with pytest.raises(TypeError):
        Event(at_ms=0, kind="utterance", expected="leak")


@pytest.mark.parametrize("events", [[], [Event(1, "part"), Event(0, "part")]])
def test_invalid_timeline_fails_before_dispatch(events):
    dispatch = AsyncMock()
    with pytest.raises(ValueError):
        asyncio.run(replay(events, dispatch))
    dispatch.assert_not_called()


def test_missing_and_extra_steps_and_empty_labels_never_pass():
    row = {"at_ms": 1, "error": None, "observed": {}}
    labels = [{"at_ms": 1, "source": None}]
    with pytest.raises(ValueError):
        first_failure([], [])
    assert first_failure([], labels) == "0.timeline"
    assert first_failure([row], labels) == "0.source"
    row["observed"]["source"] = None
    assert first_failure([row, row], labels) == "1.timeline"


def test_auto_retrieval_requires_same_room_leader_approval():
    def obs(action, actor="member", room="A"):
        return Observation(action, "q", room, actor)

    start = obs("auto_search")
    approval = obs("approve", "host")
    search = obs("retrieve")
    expose = obs("expose")

    def check(records):
        return contract_failure(records, leader="host")

    assert check([start, approval, search, expose]) is None
    assert check([obs("explicit_search"), search, expose]) is None
    assert check([start, search]) == "1.retrieve"
    assert check([start, expose]) == "1.expose"
    assert check([start, obs("approve")]) == "1.approval"
    assert check([start, obs("approve", "host", "B")]) == "1.scope"
    assert check([start, obs("reject", "host"), search]) == "2.retrieve"


@pytest.mark.parametrize("asset", ["2D", "3D"])
def test_cancel_a_complete_b_and_late_provider_result(asset):
    def obs(action, job="a", actor="member"):
        return Observation(action, job, "room", actor, asset)

    pending = obs("PENDING")
    running = obs("RUNNING")
    cancel = obs("CANCEL_REQUESTED")
    cancelled = obs("CANCELLED")
    complete = [
        obs(action, "b")
        for action in (
            "PENDING",
            "RUNNING",
            "store",
            "snapshot",
            "COMPLETED",
            f"{asset}_GENERATED",
        )
    ]
    trace = [pending, running, cancel, cancelled, *complete, obs("provider_result")]
    assert contract_failure(trace, leader="host") is None
    assert contract_failure([pending, cancel, cancelled], leader="host") is None
    assert contract_failure([pending], leader="host") == "incomplete"
    assert (
        contract_failure([pending, obs("CANCEL_REQUESTED", actor="other")], leader="host")
        == "1.scope"
    )
    for action in ("store", "snapshot", "COMPLETED", "CANCELLED", f"{asset}_GENERATED"):
        assert contract_failure(trace + [obs(action)], leader="host") == f"{len(trace)}.{action}"
    assert contract_failure([pending, running, cancel, obs("store")], leader="host") == "3.store"
    assert (
        contract_failure(complete + [obs("CANCEL_REQUESTED", "b")], leader="host")
        == "6.CANCEL_REQUESTED"
    )


@pytest.mark.parametrize("asset", ["IMAGE_2D", "MODEL_3D"])
def test_generation_dispatch_probe(asset, monkeypatch, request):
    from app.agent.schema.realtime_agent_schema import GenerationRequest
    from app.service.agent.asset_generation_adapter import AssetGenerationAdapter

    images, models = Mock(), Mock()
    images.generate_from_features = AsyncMock()
    models.run = AsyncMock()
    adapter = AssetGenerationAdapter(image_2d_task_service=images, model_3d_service=models)
    monkeypatch.setattr(adapter, "_validate_3d_request", Mock())
    room, user = uuid4(), uuid4()
    generation = GenerationRequest(
        asset_type=asset, source_asset_id=uuid4() if asset == "MODEL_3D" else None
    )

    async def dispatch():
        await adapter.enqueue(room_id=room, user_id=user, request=generation)
        await asyncio.sleep(0)

    asyncio.run(dispatch())
    task = images.generate_from_features if asset == "IMAGE_2D" else models.run
    task.assert_awaited_once()
    args = task.await_args.kwargs
    assert (args["room_id"], args["user_id"]) == (room, user)
    if asset == "MODEL_3D":
        assert args["source_asset_id"] == generation.source_asset_id
    # Measure missing IDs without making the current gap a required behavior.
    request.node.user_properties.append(("job_id_present", bool(args.get("job_id"))))
