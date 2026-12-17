"""Run the real Agent and scheduler against disposable PostgreSQL schemas."""

import asyncio
import hashlib
import json
import os
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from time import perf_counter
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from langsmith import tracing_context
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import ws_room_event
from app.core.config import settings
from app.model import Base
from app.service.websocket.connection_manager import RoomConnectionManager
from scripts.meeting_replay.budget import ROOM, USERS, BudgetMeeting
from scripts.meeting_replay.runner import Event, first_failure, replay, write_results
from scripts.run_middle_school_invention_meeting import (
    ScenarioStep,
    required_reflection_facts_present,
    validate_step_guides,
)

DATA = Path("tests/fixtures/meeting_replay")
URL = "postgresql+psycopg://test:test@127.0.0.1:5432/test"


@contextmanager
def isolated_sessions():
    # The scheduler needs its own advisory-lock connection while the next speaker commits.
    schema = f"replay_{uuid4().hex}"
    admin = create_engine(URL)
    engine = create_engine(URL, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        with admin.begin() as conn:
            conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
            conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
        try:
            Base.metadata.create_all(engine, checkfirst=False)
            yield sessionmaker(bind=engine, autoflush=False)
        finally:
            engine.dispose()
            with admin.begin() as conn:
                conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
    finally:
        admin.dispose()


async def run_meeting(sessions, events):
    with tracing_context(enabled=False):
        meeting = BudgetMeeting(sessions)
        try:
            return await replay(events, meeting.dispatch)
        finally:
            await meeting.close()


def legacy_failure(rows):
    # Compare the existing two checks, without starting the live demo.
    facts = [{"fact_type": name} for name in rows[6]["observed"]["facts"]]
    if not required_reflection_facts_present({"facts": facts}):
        return "6.facts"
    for i, row in enumerate(rows):
        if row["kind"] != "utterance":
            continue
        step = ScenarioStep("", "constraint_violation" if i == 8 else "ordinary", "", "")
        guides = [{"guide_type": name} for name in row["observed"]["guides"]]
        try:
            validate_step_guides(step, {"guides": guides})
        except RuntimeError:
            return f"{i}.guides"
    return None


def compare(rows, labels):
    # Corrupt captured observations, never the labels or the service inputs.
    faults = [
        (6, "facts", ["DECISION", "RATIONALE"]),
        (8, "guides", []),
        (6, "sources", [["CONSTRAINT", 1], ["DECISION", 1], ["RATIONALE", 0]]),
        (6, "pending", []),
        (6, "graph", [False]),
        (7, "route", []),
        (8, "retrieval", ["DECISION"]),
        (8, "alerts", []),
        (7, "error", "TimeoutError"),
    ]
    cases = []
    for index, key, value in [(0, None, None), *faults]:
        trace = deepcopy(rows)
        if key == "error":
            trace[index]["error"] = value
        elif key:
            trace[index]["observed"][key] = value
        cases.append(
            {
                "injected": f"{index}.{key}" if key else None,
                "baseline": legacy_failure(trace),
                "candidate": first_failure(trace, labels),
            }
        )
    return cases


pytestmark = pytest.mark.skipif(
    os.getenv("NODEXR_CI_POSTGRES") != "1", reason="requires test pgvector"
)


@pytest.fixture(autouse=True)
def fixed_settings(monkeypatch):
    for key, value in {
        "AGENT_ASYNC_DISPATCH_ENABLED": False,
        "AGENT_WAKE_WORD_REQUIRED": True,
        "AGENT_GUARD_GATING_MODE": "llm",
        "TOPIC_ROUTING_MODE": "embedding",
        "TOPIC_SIMILARITY_THRESHOLD": 0.25,
        "AGENT_RETRIEVAL_TOP_K": 5,
        "AGENT_RETRIEVAL_MIN_SIMILARITY": 0.0,
        "AGENT_RETRIEVAL_FALLBACK_ENABLED": False,
        "MEMORY_GUARD_ALERT_THRESHOLD": 0.8,
        "BATCH_TOPIC_RESEGMENT_ENABLED": False,
        "LANGSMITH_TRACING": False,
    }.items():
        monkeypatch.setattr(settings, key, value)


def test_budget_replay_detects_first_divergence():
    events_data = (DATA / "budget.json").read_bytes()
    events = [Event(**item) for item in json.loads(events_data)]
    fingerprints = []
    for run in range(1, 4):
        with isolated_sessions() as sessions:
            started = perf_counter()
            rows = asyncio.run(run_meeting(sessions, events))
            elapsed = perf_counter() - started
        labels_data = (DATA / "budget.labels.json").read_bytes()
        labels = json.loads(labels_data)
        fingerprint = hashlib.sha256(
            json.dumps(
                [{k: v for k, v in r.items() if k != "elapsed_ms"} for r in rows],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        fingerprints.append(fingerprint)
        failure = first_failure(rows, labels)
        cases = [] if failure else compare(rows, labels)
        metrics = {
            method: {
                "detected": sum(c[method] is not None for c in cases[1:]),
                "localized": sum(c[method] == c["injected"] for c in cases[1:]),
                "injected": len(cases) - 1,
                "false_positive": cases[0][method] is not None,
            }
            for method in ("baseline", "candidate")
            if cases
        }
        # Separate the desired amount after the leader changes it from the legacy batch snapshot.
        probes = [rows[i]["observed"].get("retrieved_budget") for i in (7, 8)]
        result = {
            "latest_budget": {
                "expected": 12000,
                "hits": probes.count([12000]),
                "queries": len(probes),
            },
            "experiment": "NX-E09-budget-v1",
            "run": run,
            "split": "synthetic-dev",
            "review": "pending",
            "level": "L2-fixed",
            "dataset_sha256": hashlib.sha256(events_data + labels_data).hexdigest(),
            "state_sha256": fingerprint,
            "elapsed_s": round(elapsed, 6),
            "metrics": metrics,
            "failure": failure,
            "trace": rows,
            "cases": cases,
        }
        write_results(Path(f"artifacts/meeting-replay/run-{run}"), result)
        assert failure is None, (failure, rows)
        assert all(case["candidate"] == case["injected"] for case in cases)
        assert cases[0]["baseline"] is None
    assert len(set(fingerprints)) == 1


@pytest.mark.parametrize("broadcast", [False, True])
def test_budget_guide_delivery_to_same_room_once(monkeypatch, broadcast):
    manager = RoomConnectionManager()
    monkeypatch.setattr(ws_room_event, "room_ws_manager", manager)
    monkeypatch.setattr(settings, "ROOM_EVENT_BROADCAST_ENABLED", broadcast)
    timeline = [Event(**item) for item in json.loads((DATA / "budget.json").read_bytes())]

    async def run(sessions):
        meeting = BudgetMeeting(sessions)
        try:
            rows = await replay(timeline, meeting.dispatch)
            assert not any(row["error"] for row in rows)
            events = meeting.last_events
            assert [e["event_type"] for e in events] == ["UTTERANCE_CREATED", "AGENT_GUIDE"]
            speaker = timeline[-1].actor
            sockets = {name: AsyncMock() for name in [*USERS, "other"]}
            for name, socket in sockets.items():
                await manager.connect(
                    room_id=UUID(int=5) if name == "other" else ROOM,
                    user_id=USERS.get(name, UUID(int=6)),
                    websocket=socket,
                )

            def received():
                return {
                    name: [call.args[0] for call in socket.send_json.await_args_list]
                    for name, socket in sockets.items()
                }

            expected = {
                name: deepcopy(events) if name == speaker or (broadcast and name in USERS) else []
                for name in sockets
            }
            await ws_room_event.send_server_events(websocket=sockets[speaker], server_events=events)
            # Corrupt the captured trace only. A future deduplicating sender should still pass.
            at_ms = timeline[-1].at_ms
            delivery = {"at_ms": at_ms, "error": None, "observed": received()}
            label = {"at_ms": at_ms, **expected}
            assert first_failure([delivery], [label]) is None
            for name in (speaker, "other"):
                corrupted = deepcopy(delivery)
                corrupted["observed"][name].append(events[-1])
                assert first_failure([corrupted], [label]) == f"0.{name}"
        finally:
            await meeting.close()

    with isolated_sessions() as sessions, tracing_context(enabled=False):
        asyncio.run(run(sessions))
