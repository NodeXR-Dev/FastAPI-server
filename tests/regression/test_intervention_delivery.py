import asyncio
import json
import os
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from langsmith import tracing_context
from sqlalchemy import select

from app.core.config import settings
from app.model import AgentAlert, DesignFact, Intervention, RoomMember
from app.repository.intervention_repository import feedback, schedule
from app.service.agent.intervention_delivery_service import deliver_one
from app.service.websocket.connection_manager import RoomConnectionManager
from scripts.meeting_replay.approval import DecisionAdapter
from scripts.meeting_replay.budget import ROOM, USERS, BudgetMeeting
from scripts.meeting_replay.database import FIXED_SETTINGS, isolated_sessions
from scripts.meeting_replay.runner import Event
from scripts.meeting_replay.suite import DATA

pytestmark = pytest.mark.skipif(
    os.getenv("NODEXR_CI_POSTGRES") != "1", reason="pgvector"
)


async def check(case):
    user = USERS["engineer"]
    with (
        isolated_sessions() as factory,
        patch.multiple(
            settings,
            **FIXED_SETTINGS,
            AGENT_STRUCTURED_GUARD=True,
            AGENT_INTERVENTION_ENABLED=True,
        ),
        tracing_context(enabled=False),
    ):
        meeting = BudgetMeeting(factory)
        adapter = DecisionAdapter(meeting)
        events = [
            Event(**item) for item in json.loads((DATA / "budget.json").read_text())
        ]
        try:
            for event in [
                *events[:6],
                Event(301500, "reject_limit", "leader"),
                *events[6:8],
            ]:
                result = await adapter.dispatch(event)
            assert result["guides"] == []
            state = meeting.agent.last
            assert state["conflicts"][0].outcome == "violation"
            with factory() as db:
                job = db.scalars(select(Intervention)).one()
                uid = job.id
                now = job.due
                assert job.state == "waiting" and job.sent is None
            schedule(
                factory, ROOM, user, state["utterance_id"], state["conflicts"], now
            )
            manager = RoomConnectionManager()
            client = AsyncMock()
            manager.register(room_id=ROOM, user_id=user, websocket=client)
            with factory.begin() as db:
                assert db.scalars(select(Intervention)).one().id == uid
                if case == "superseded":
                    db.get(DesignFact, job.fact_id).status = "SUPERSEDED"
                if case == "left":
                    db.scalar(
                        select(RoomMember).where(RoomMember.user_id == user)
                    ).state = "LEFT"
            if case == "bundle":
                from dataclasses import replace

                from app.service.agent.intervention_policy_service import decide

                with factory.begin() as db:
                    db.get(Intervention, uid).due = now + timedelta(seconds=5)
                with patch(
                    "app.repository.intervention_repository.decide",
                    side_effect=lambda c, ctx, t: decide(
                        c.model_copy(update={"severity": "normal"}),
                        replace(ctx, busy=True),
                        t,
                    ),
                ):
                    await adapter.dispatch(events[8])
                with factory() as db:
                    assert (
                        db.scalars(
                            select(Intervention).where(Intervention.state == "bundled")
                        )
                        .one()
                        .guide_id
                        == uid
                    )
                assert not await deliver_one(factory, manager, now)
                now += timedelta(seconds=6)
            if case == "resolved":
                feedback(factory, uid, ROOM, user, "resolve", now)
            if case == "expired":
                now += timedelta(seconds=31)
            if case == "retry":
                client.send_json.side_effect = RuntimeError("closed")
                await deliver_one(factory, manager, now)
                assert client.send_json.call_count == 1
                assert client.send_json.call_args.args[0]["payload"]["guide_id"] == str(
                    uid
                )
                client = AsyncMock()
                manager.register(room_id=ROOM, user_id=user, websocket=client)
                now += timedelta(seconds=2)
            await asyncio.gather(
                deliver_one(factory, manager, now), deliver_one(factory, manager, now)
            )
            delivered = case in ("retry", "send", "bundle")
            assert client.send_json.call_count == int(delivered)
            with factory() as db:
                row = db.get(Intervention, uid)
                assert (row.sent is not None) == delivered
                assert bool(db.get(AgentAlert, uid)) == delivered
                if delivered:
                    assert client.send_json.call_args.args[0]["payload"][
                        "guide_id"
                    ] == str(uid)
                    assert len(row.attempts) == (2 if case == "retry" else 1)
                else:
                    assert row.state in ("cancelled", "expired")
        finally:
            await meeting.close()


@pytest.mark.parametrize(
    "case", ["send", "bundle", "retry", "superseded", "left", "resolved", "expired"]
)
def test_delivery(case):
    asyncio.run(check(case))
