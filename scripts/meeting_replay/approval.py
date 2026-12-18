"""#81·#83의 승인 API 연결 전 사용되는 검증용 입력 어댑터."""

from sqlalchemy import select

from app.model import Topic
from app.repository.room_repository import RoomRepository
from app.service.agent.memory_retrieval_service import MemoryRetrievalService
from scripts.meeting_replay.budget import ROOM, USERS
from scripts.meeting_replay.contracts import Observation, contract_failure
from scripts.meeting_replay.runner import Event, replay


class ApprovalProbe:
    """회의실 권한·검색은 실제 서비스, 제안과 승인 이벤트는 시뮬레이션에서 관리한다."""

    def __init__(self, sessions, embedding):
        self.sessions = sessions
        self.embedding = embedding
        self.search = MemoryRetrievalService(session_factory=sessions)
        self.pending = {}
        self.observations = []
        self.calls = 0
        self.exposures = []

    async def dispatch(self, event):
        with self.sessions() as db:
            member = RoomRepository().find_joined_member_by_user_id(
                db, room_id=ROOM, user_id=USERS[event.actor]
            )
            if not member:
                raise PermissionError()
            leader = member.role == "LEADER"
            topic = db.scalar(select(Topic.topic_id).where(Topic.room_id == ROOM))
        key = event.text

        def record(action, actor):
            self.observations.append(Observation(action, key, "shelf", actor))

        if event.kind == "auto_search":
            record(event.kind, event.actor)
            self.pending[key] = event.actor
        elif event.kind in ("approve", "reject"):
            if leader and key in self.pending:
                record(event.kind, event.actor)
                owner = self.pending.pop(key)
                if event.kind == "approve":
                    self.retrieve(key, owner, topic)
        elif event.kind == "explicit_search":
            record(event.kind, event.actor)
            self.retrieve(key, event.actor, topic)
        else:
            raise ValueError("unsupported proposal event")
        return {"searches": self.calls, "recipients": self.exposures}

    def retrieve(self, key, owner, topic):
        self.calls += 1
        self.observations.append(Observation("retrieve", key, "shelf", owner))
        facts, _ = self.search.retrieve_rationale_seeds(
            room_id=ROOM,
            topic_id=topic,
            embedding=self.embedding.embed_text("왜 합판을 쓰기로 했나요?"),
        )
        if not any(f.fact_type == "RATIONALE" for f in facts):
            raise LookupError("missing rationale")
        self.observations.append(Observation("expose", key, "shelf", owner))
        self.exposures.append(owner)


async def check_approvals(meeting):
    probe = ApprovalProbe(meeting.sessions, meeting.embedding)
    events = [
        Event(320000, "auto_search", "designer", "a"),
        Event(321000, "approve", "engineer", "a"),
        Event(322000, "reject", "leader", "a"),
        Event(323000, "approve", "leader", "a"),
        Event(324000, "auto_search", "engineer", "b"),
        Event(325000, "approve", "leader", "b"),
        Event(325000, "approve", "leader", "b"),
        Event(326000, "explicit_search", "designer", "c"),
    ]
    rows = await replay(events, probe.dispatch)
    return {
        "level": "simulated-approval-real-retrieval",
        "trace": rows,
        "error": contract_failure(probe.observations, leader="leader")
        if probe.observations
        else "empty",
    }


class DecisionAdapter:
    """#83의 실제 승인 서비스가 없을 때 발화와 독립적인 방장 입력을 기록한다.

    효과를 검증할 기준 금액은 평가기에만 남기고, Agent 검색 결과는 덮어쓰지 않는다.
    """

    def __init__(self, meeting):
        self.meeting = meeting
        self.approved = None

    async def dispatch(self, event):
        if event.kind not in {"confirm_limit", "reject_limit"}:
            return await self.meeting.dispatch(event)
        with self.meeting.sessions() as db:
            member = RoomRepository().find_joined_member_by_user_id(
                db, room_id=ROOM, user_id=USERS[event.actor]
            )
            if not member or member.role != "LEADER":
                raise PermissionError()
        if (
            not self.meeting.worker
            or self.meeting.worker.done()
            or self.approved is not None
        ):
            raise ValueError("decision outside paused batch")
        self.approved = event.kind == "confirm_limit"
        return {"approved": self.approved}


async def decision_pair(factory, events):
    """동일 발화와 초기 DB를 사용해 승인 여부만 바꾼다."""
    results = []
    for decision in ("confirm_limit", "reject_limit"):
        timeline = [*events[:6], Event(301500, decision, "leader"), *events[6:]]
        with factory() as sessions:
            from scripts.meeting_replay.budget import BudgetMeeting

            meeting = BudgetMeeting(sessions)
            try:
                rows = await replay(timeline, DecisionAdapter(meeting).dispatch)
            finally:
                await meeting.close()
        expected = 12000 if decision == "confirm_limit" else 10000
        results.append(
            {
                "level": "simulated-decision-real-retrieval",
                "decision": decision,
                "accepted": rows[6]["observed"].get("approved"),
                "failed_steps": sum(bool(row["error"]) for row in rows),
                "expected_limit": expected,
                "retrieved": [
                    row["observed"].get("retrieved_budget") for row in rows[-2:]
                ],
                "warnings": [row["observed"].get("guides") for row in rows[-2:]],
                "expected_warnings": [
                    [] if expected == 12000 else ["CONSTRAINT_VIOLATION"],
                    ["CONSTRAINT_VIOLATION"],
                ],
            }
        )
    return results
