"""승인·취소 이벤트를 고정 순서로 주입하는 오프라인 계약 검사."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID

from scripts.meeting_replay.contracts import Observation, contract_failure
from scripts.meeting_replay.runner import Event, replay


def job_timeline(asset: str, *, cancellation_first: bool) -> list[Event]:
    if asset not in ("2D", "3D"):
        raise ValueError("invalid asset")
    race = ["cancel", "result"] if cancellation_first else ["result", "cancel"]
    return [
        Event(ms, kind, "member", job)
        for ms, kind, job in [
            (0, "start", "a"),
            (1, "start", "b"),
            (2, "cancel", "a"),
            (3, "result", "b"),
            (4, "result", "a"),
            (5, "start", "c"),
            (6, race[0], "c"),
            (6, race[1], "c"),
        ]
    ]


class JobProbe:
    """외부 계산이 계속되는 경우를 재현한다. 저장·발행은 메모리 대역이다."""

    def __init__(self, asset):
        self.asset = asset
        self.states = {}
        self.records = []

    async def dispatch(self, event):
        job = event.text

        def observe(action):
            self.records.append(
                Observation(action, job, "room", event.actor, self.asset)
            )

        if event.kind == "start":
            observe("PENDING")
            observe("RUNNING")
            self.states[job] = "RUNNING"
        elif event.kind == "cancel":
            if self.states[job] == "RUNNING":
                observe("CANCEL_REQUESTED")
                self.states[job] = "CANCEL_REQUESTED"
        elif event.kind == "result":
            observe("provider_result")
            if self.states[job] == "CANCEL_REQUESTED":
                observe("CANCELLED")
                self.states[job] = "CANCELLED"
            elif self.states[job] == "RUNNING":
                for action in (
                    "store",
                    "snapshot",
                    "COMPLETED",
                    f"{self.asset}_GENERATED",
                ):
                    observe(action)
                self.states[job] = "COMPLETED"
        else:
            raise ValueError("unknown provider event")
        return {"job": job, "state": self.states[job]}


async def race(asset, cancellation_first):
    probe = JobProbe(asset)
    rows = await replay(
        job_timeline(asset, cancellation_first=cancellation_first), probe.dispatch
    )
    records = probe.records
    cancelled = {r.request for r in records if r.action == "CANCEL_REQUESTED"}
    terminal = [
        r.request for r in records if r.action in ("CANCELLED", "COMPLETED", "FAILED")
    ]
    return {
        "level": "L0",
        "asset": asset,
        "cancel_first": cancellation_first,
        "states": probe.states,
        "error": contract_failure(records, leader="leader"),
        "failed_steps": sum(bool(r["error"]) for r in rows),
        "accepted": len(cancelled),
        "duplicate_finals": len(terminal) - len(set(terminal)),
        "late_effects": sum(
            r.request in cancelled
            and r.action in ("store", "snapshot", f"{asset}_GENERATED")
            for r in records
        ),
    }


async def dispatch_probe(asset: str):
    """실제 그래프에 두 분기를 강제하고 Guard 응답 전에 작업을 넘기는지 관측한다."""
    from app.agent.graph.realtime_agent_graph import RealtimeAgentGraph
    from app.agent.schema.realtime_agent_schema import TriggerResult
    from app.service.agent.asset_generation_adapter import AssetGenerationAdapter
    from app.service.agent.realtime_agent_result_service import (
        RealtimeAgentResultService,
    )

    started = asyncio.Event()
    release = asyncio.Event()
    waiting = asyncio.Event()
    calls = []

    async def provider(**kwargs):
        calls.append(kwargs)
        started.set()

    async def guard(state, config):
        waiting.set()
        await release.wait()
        return {}

    async def triggers(state):
        return {
            "triggers": TriggerResult(
                memory_guard=True,
                asset_generation=True,
                asset_type=asset,
                source_asset_id=UUID(int=20) if asset == "MODEL_3D" else None,
            )
        }

    adapter = AssetGenerationAdapter(
        image_2d_task_service=SimpleNamespace(generate_from_features=provider),
        model_3d_service=SimpleNamespace(run=provider),
    )
    adapter._validate_3d_request = Mock()
    unused = SimpleNamespace(graph=AsyncMock())
    agent = RealtimeAgentGraph(
        trigger_router=SimpleNamespace(classify_triggers=triggers),
        memory_guard=SimpleNamespace(graph=SimpleNamespace(ainvoke=guard)),
        rationale_recall=unused,
        conflict_recall=unused,
        result_service=RealtimeAgentResultService(asset_adapter=adapter),
    )
    async with asyncio.timeout(5):
        task = asyncio.create_task(
            agent.ainvoke(
                room_id=UUID(int=1),
                user_id=UUID(int=2),
                utterance_id=UUID(int=3),
                topic_id=UUID(int=4),
                original_text="생성",
                normalized_text="생성",
                embedding=[1.0] * 768,
            )
        )
        try:
            await waiting.wait()
            try:
                await asyncio.wait_for(started.wait(), timeout=0.1)
            except TimeoutError:
                pass
            before = started.is_set()
        finally:
            release.set()
            state = await task
        await asyncio.sleep(0)
    job_id = calls[0]["job_id"] if calls else None
    return {
        "asset": asset,
        "level": "L0",
        "calls": len(calls),
        "agent_errors": len(state["errors"]),
        "before_guard_release": before,
        "id_present": job_id is not None,
        "id_at_client": bool(
            job_id
            and any(str(e.get("job_id")) == str(job_id) for e in state["ws_events"])
        ),
    }
