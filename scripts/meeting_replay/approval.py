"""검색 승인 경로와 결정 변경 실험을 분리한다."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select

from app.agent.schema.working_memory_schema import Claim
from app.agent.schema.evidence_schema import EvidenceQuery
from app.model import Topic
from app.repository.room_repository import RoomRepository
from app.service.agent.memory_retrieval_service import MemoryRetrievalService
from app.service.agent.working_memory_service import WorkingMemoryService
from scripts.meeting_replay.budget import ROOM, USERS
from scripts.meeting_replay.contracts import Observation, contract_failure
from scripts.meeting_replay.runner import Event, replay


class ApprovalProbe:
    """실제 승인과 조회 경계를 관측하고 노출 대상 ID를 검사한다."""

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
            topic = db.scalar(select(Topic.topic_id).where(Topic.room_id == ROOM))
        key = event.text

        def record(action, actor):
            self.observations.append(Observation(action, key, "shelf", actor))

        if event.kind in ("auto_search", "explicit_search"):
            auto = event.kind == "auto_search"
            text = "왜 합판을 쓰기로 했나요?"
            query = EvidenceQuery(
                room_id=ROOM,
                requester_id=USERS[event.actor],
                purpose="rationale",
                mode="proposal" if auto else "direct",
                proposal_id=uuid4() if auto else None,
                text=text,
                embedding=self.embedding.embed_text(text),
                topic_context=(topic,),
                cutoff=datetime.now(timezone.utc),
            )
            record(event.kind, event.actor)
            if auto:
                self.pending[key] = (event.actor, query)
                self.search.propose(
                    query, expires_at=query.cutoff + timedelta(minutes=2)
                )
            else:
                self.retrieve(key, event.actor, query)
        elif event.kind in ("approve", "reject"):
            owner, query = self.pending[key]
            try:
                self.search.decide(
                    query, leader_id=USERS[event.actor], approve=event.kind == "approve"
                )
            except PermissionError:
                pass
            else:
                record(event.kind, event.actor)
                if event.kind == "approve":
                    self.retrieve(key, owner, query)
        else:
            raise ValueError("unsupported proposal event")
        return {"searches": self.calls, "recipients": self.exposures}

    def retrieve(self, key, owner, query):
        bundle = self.search.search(query)
        self.calls += 1
        self.observations.append(Observation("retrieve", key, "shelf", owner))
        if not any(f.fact_type == "RATIONALE" for f in bundle.facts):
            raise LookupError("missing rationale")
        if bundle.recipient_id != USERS[owner]:
            raise PermissionError("wrong recipient")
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
        "level": "database-approval-real-retrieval",
        "trace": rows,
        "error": contract_failure(probe.observations, leader="leader")
        if probe.observations
        else "empty",
    }


class DecisionAdapter:
    """발화만 있는 원래 재생과 별개로 명시적인 방장 이벤트를 주입한다."""

    def __init__(self, meeting):
        self.meeting = meeting
        self.approved = None
        self.version = 0
        self.checkpoints = []

    def decide(self, actor, approve):
        source = self.meeting.agent.last["utterance_id"]
        with self.meeting.sessions.begin() as db:
            service = WorkingMemoryService(db, room_id=ROOM, actor_id=USERS[actor])
            value = self.meeting.agent.last["normalized_text"].split("원")[0].split()[-1]
            proposal = service.propose(
                event_id=uuid4(),
                utterance_id=source,
                claim=Claim(
                    target="선반", dimension="제작 예산", value=value, unit="원", kind="CONSTRAINT"
                ),
                expected_version=self.version,
            )
            pending = service.request_confirmation(
                event_id=uuid4(),
                proposal_id=proposal.proposal_id,
                expected_version=proposal.version,
            )
            params = dict(
                event_id=uuid4(),
                proposal_id=proposal.proposal_id,
                expected_version=pending.version,
                approve=approve,
            )
            decision = service.decide(**params)
            if service.decide(**params).event_id != decision.event_id:
                raise AssertionError("duplicate decision")
            self.version = decision.version

    def current(self):
        items = MemoryRetrievalService(session_factory=self.meeting.sessions).read_as_of(
            room_id=ROOM, user_id=USERS["engineer"]
        )
        return [int(i.claim["value"]) for i in items if i.is_decision_basis]

    async def dispatch(self, event):
        if event.kind in {"confirm_limit", "reject_limit"}:
            if not self.meeting.worker or self.meeting.worker.done() or self.approved is not None:
                raise ValueError("decision outside paused batch")
            self.approved = event.kind == "confirm_limit"
            self.decide(event.actor, self.approved)
            self.checkpoints.append(self.current())
            return {"approved": self.approved}
        result = await self.meeting.dispatch(event)
        if event.kind == "utterance" and event.at_ms == 299000:
            self.decide(event.actor, True)
        if event.kind == "batch_finish":
            self.checkpoints.append(self.current())
        return result


async def decision_pair(factory, events):
    """동일 발화와 초기 DB를 사용해 승인 여부만 바꾼다."""
    results = []
    for decision in ("confirm_limit", "reject_limit"):
        timeline = [*events[:6], Event(301500, decision, "leader"), *events[6:]]
        with factory() as sessions:
            from scripts.meeting_replay.budget import BudgetMeeting

            meeting = BudgetMeeting(sessions)
            try:
                adapter = DecisionAdapter(meeting)
                rows = await replay(timeline, adapter.dispatch)
            finally:
                await meeting.close()
        expected = 12000 if decision == "confirm_limit" else 10000
        results.append(
            {
                "level": "db-decision-real-retrieval",
                "checkpoints": adapter.checkpoints,
                "decision": decision,
                "accepted": rows[6]["observed"].get("approved"),
                "failed_steps": sum(bool(row["error"]) for row in rows),
                "expected_limit": expected,
                "retrieved": [row["observed"].get("retrieved_budget") for row in rows[-2:]],
                "warnings": [row["observed"].get("guides") for row in rows[-2:]],
                "expected_warnings": [
                    [] if expected == 12000 else ["CONSTRAINT_VIOLATION"],
                    ["CONSTRAINT_VIOLATION"],
                ],
            }
        )
    return results
