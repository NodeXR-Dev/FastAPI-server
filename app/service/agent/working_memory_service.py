"""신뢰된 호출자가 전달한 참여자와 명시적 승인 이벤트만 사용한다."""

from uuid import UUID

from sqlalchemy.orm import Session

from app.agent.schema.working_memory_schema import Claim, MemoryItem
from app.model import DesignFact, MemoryEvent, ReflectionRequest, Room
from app.repository.memory_repository import MemoryRepository
from app.repository.room_repository import RoomRepository
from app.repository.topic_repository import TopicRepository
from app.repository.working_memory_repository import WorkingMemoryRepository


def scope(claim: dict) -> tuple[str, str, str]:
    return claim["target"], claim["dimension"], claim["condition"]


class WorkingMemoryService:
    """한 명령의 커밋과 롤백은 호출자가 소유한다. 방 잠금 뒤 버전을 비교한다."""

    def __init__(self, db: Session, *, room_id: UUID, actor_id: UUID):
        self.db = db
        self.room_id = room_id
        self.actor_id = actor_id
        self.repo = WorkingMemoryRepository()
        self.memory = MemoryRepository()

    def _member(self, *, write: bool):
        room = (
            TopicRepository().lock_room(self.db, room_id=self.room_id)
            if write
            else self.db.get(Room, self.room_id)
        )
        member = RoomRepository().find_joined_member_by_user_id(
            self.db, room_id=self.room_id, user_id=self.actor_id, lock=write
        )
        if not room or not room.is_active or not member:
            raise PermissionError("현재 회의 참가자만 접근할 수 있습니다.")
        return member

    def observe(self, *, utterance_id: UUID) -> None:
        """자동 분류된 최근 주장은 원문만 재사용한다. 명시적 제안·승인과 분리한다."""
        self._member(write=True)
        source = self.repo.source(self.db, self.room_id, utterance_id)
        if source.user_id != self.actor_id:
            raise PermissionError("발화자가 일치하지 않습니다.")
        if self.db.get(MemoryEvent, (self.room_id, utterance_id)):
            return
        self.db.add(
            MemoryEvent(
                room_id=self.room_id,
                event_id=utterance_id,
                seq=self.repo.sequence(self.db, self.room_id) + 1,
                proposal_id=utterance_id,
                action="infer",
                actor_id=self.actor_id,
                version=0,
                topic_id=source.topic_id,
                status="PROPOSED",
                source_ids=[str(utterance_id)],
                claim={
                    "target": "",
                    "dimension": "",
                    "condition": "",
                    "kind": "PROPOSAL",
                    "value": source.normalized_text or source.original_text,
                    "unit": "",
                },
            )
        )
        self.db.flush()

    def propose(
        self, *, event_id: UUID, utterance_id: UUID, claim: Claim, expected_version: int
    ) -> MemoryItem:
        return self._apply(
            "propose", event_id, event_id, expected_version, claim=claim, utterance_id=utterance_id
        )

    def request_confirmation(
        self, *, event_id: UUID, proposal_id: UUID, expected_version: int
    ) -> MemoryItem:
        return self._apply("request", event_id, proposal_id, expected_version)

    def decide(
        self, *, event_id: UUID, proposal_id: UUID, expected_version: int, approve: bool
    ) -> MemoryItem:
        if type(approve) is not bool:
            raise ValueError("승인 여부를 명시해야 합니다.")
        return self._apply(
            "approve" if approve else "reject", event_id, proposal_id, expected_version
        )

    def withdraw(self, *, event_id: UUID, proposal_id: UUID, expected_version: int) -> MemoryItem:
        return self._apply("withdraw", event_id, proposal_id, expected_version)

    def _apply(
        self, action, event_id, proposal_id, expected_version, *, claim=None, utterance_id=None
    ):
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("유효한 버전이 필요합니다.")
        member = self._member(write=True)
        if action in ("approve", "reject") and member.role != "LEADER":
            raise PermissionError("방장만 승인하거나 거절할 수 있습니다.")
        db, room = self.db, self.room_id
        old = db.get(MemoryEvent, (room, event_id))
        if old:
            if (
                old.action != action
                or old.proposal_id != proposal_id
                or old.actor_id != self.actor_id
                or old.version != expected_version + 1
                or (
                    claim
                    and (old.claim != claim.model_dump() or old.source_ids != [str(utterance_id)])
                )
            ):
                raise ValueError("이미 처리한 이벤트와 요청이 다릅니다.")
            return MemoryItem.model_validate(old)

        seq = self.repo.sequence(db, room) + 1
        active = self.repo.visible(
            db, room, seq - 1, actions=("propose", "request", "approve", "withdraw", "reject")
        )
        if action == "propose":
            source = self.repo.source(db, room, utterance_id)
            if source.user_id != self.actor_id and member.role != "LEADER":
                raise PermissionError("원발화자 또는 방장만 제안할 수 있습니다.")
            data = claim.model_dump()
            prior = self.repo.visible(db, room, seq - 1, history=True, actions=("propose",))
            if any(
                e.source_ids == [str(utterance_id)] and scope(e.claim) == scope(data) for e in prior
            ):
                raise ValueError("같은 출처의 중복 제안입니다.")
        else:
            current = next((e for e in active if e.proposal_id == proposal_id), None)
            required = {
                "request": {"PROPOSED"},
                "withdraw": {"PROPOSED", "PENDING_CONFIRMATION"},
                "reject": {"PENDING_CONFIRMATION"},
                "approve": {"PENDING_CONFIRMATION"},
            }
            if not current or current.status not in required[action]:
                raise ValueError("허용되지 않은 상태 전이입니다.")
            original = db.get(MemoryEvent, (room, proposal_id))
            if (
                action in ("withdraw", "request")
                and self.actor_id != original.actor_id
                and member.role != "LEADER"
            ):
                raise PermissionError("제안자 또는 방장만 변경할 수 있습니다.")
            source = self.repo.source(db, room, UUID(current.source_ids[0]))
            data = current.claim

        same = [e for e in active if scope(e.claim) == scope(data)]
        version = max((e.version for e in same), default=0)
        if version != expected_version:
            raise ValueError("최신 버전으로 다시 요청하세요.")
        previous = next((e for e in same if e.status == "CONFIRMED"), None)
        if action == "approve" and previous and previous.seq > original.seq:
            raise ValueError("이후 확정된 결정이 있습니다.")
        status = {
            "propose": "PROPOSED",
            "request": "PENDING_CONFIRMATION",
            "approve": "CONFIRMED",
            "reject": "REJECTED",
            "withdraw": "REJECTED",
        }[action]
        event = MemoryEvent(
            room_id=room,
            event_id=event_id,
            proposal_id=proposal_id,
            seq=seq,
            actor_id=self.actor_id,
            version=version + 1,
            action=action,
            status=status,
            topic_id=source.topic_id,
            source_ids=[str(source.utterance_id)],
            claim=data,
        )
        if action in ("reject", "withdraw", "approve"):
            # 이미 반영된 동일 출처의 배치 추론은 거절 후에도 Guard 근거가 될 수 없다.
            for row in self.repo.visible(db, room, seq - 1, actions=("batch",)):
                if (
                    str(source.utterance_id) in row.source_ids
                    and row.claim["kind"] == data["kind"]
                    and (scope(row.claim) == scope(data) or not all(scope(row.claim)[:2]))
                    and row.status == "ACTIVE"
                ):
                    self.repo.retire(db, row, seq)
        if action != "propose":
            current.until = seq
        if action == "approve":
            self._confirm(event, source, previous)
        db.add(event)
        db.flush()
        return MemoryItem.model_validate(event)

    def _confirm(self, event, source, previous):
        claim = Claim.model_validate(event.claim)
        fact = DesignFact(
            room_id=self.room_id,
            topic_id=source.topic_id,
            fact_type=claim.kind,
            status="CONFIRMED",
            target_scope=claim.target,
            design_dimension=claim.dimension,
            content=claim.content,
            embedding=source.embedding,
        )
        self.db.add(fact)
        self.db.flush()
        event.fact_id = fact.design_fact_id
        self.memory.ensure_fact_utterance_link(
            self.db, fact_id=event.fact_id, utterance_id=source.utterance_id
        )
        for row in self.repo.visible(self.db, self.room_id, event.seq - 1, actions=("batch",)):
            if (
                row.status == "ACTIVE"
                and scope(row.claim) == scope(event.claim)
                and row.claim["kind"] in ("DECISION", "CONSTRAINT")
            ):
                self.repo.retire(self.db, row, event.seq)
        if previous:
            self.repo.retire(self.db, previous, event.seq)
            self.memory.ensure_fact_link(
                self.db,
                room_id=self.room_id,
                from_fact_id=event.fact_id,
                to_fact_id=previous.fact_id,
                link_type="SUPERSEDES",
            )
            self.db.add(
                ReflectionRequest(
                    room_id=self.room_id,
                    request_id=event.event_id,
                    topic_id=source.topic_id,
                    reason="decision_changed",
                )
            )

    def read_as_of(self, cutoff: int | None = None, *, history: bool = False) -> list[MemoryItem]:
        self._member(write=False)
        now = self.repo.sequence(self.db, self.room_id)
        cutoff = now if cutoff is None else min(now, cutoff)
        rows = self.repo.visible(self.db, self.room_id, cutoff, history=history)
        items = []
        for row in rows:
            item = MemoryItem.model_validate(row)
            if item.until is not None and item.until > cutoff:
                item.until = None
            if item.until is not None and item.status in ("CONFIRMED", "ACTIVE"):
                item.status = "SUPERSEDED"
            if history or item.status in (
                "ACTIVE",
                "PROPOSED",
                "PENDING_CONFIRMATION",
                "CONFIRMED",
            ):
                items.append(item)
        priority = {"approve": 0, "batch": 1, "request": 2, "propose": 2, "infer": 3}
        claimed = {UUID(uid) for e in rows if e.action != "infer" for uid in e.source_ids}
        seen, evidence, result = set(), set(), []
        for item in sorted(items, key=lambda i: priority.get(i.action, 3)):
            if not history and item.action == "infer" and claimed.intersection(item.source_ids):
                continue
            key = scope(item.claim)
            if not all(key[:2]):
                key = (item.proposal_id,)
            if item.until is None and item.status not in ("SUPERSEDED", "REJECTED", "RESOLVED"):
                sources = {(s, item.claim["kind"], key) for s in item.source_ids}
                if not history and sources and sources <= evidence:
                    continue
                item.preferred = key not in seen
                seen.add(key)
                evidence.update(sources)
            result.append(item)
        return result
