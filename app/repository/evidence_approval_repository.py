import hashlib
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.agent.schema.evidence_schema import EvidenceQuery
from app.model.agent import EvidenceProposal
from app.model.room import Room, RoomMember


def require_member(
    db: Session, room_id: UUID, user_id: UUID, *, leader: bool = False
) -> None:
    role = db.scalar(
        select(RoomMember.role)
        .join(Room)
        .where(
            Room.room_id == room_id,
            Room.is_active.is_(True),
            RoomMember.user_id == user_id,
            RoomMember.state == "JOINED",
        )
    )
    if role is None or (leader and role != "LEADER"):
        raise PermissionError("inactive room or insufficient membership")


def _digest(query: EvidenceQuery) -> str:
    if query.mode != "proposal":
        raise ValueError("expected a proposed search")
    return hashlib.sha256(query.model_dump_json().encode()).hexdigest()


def propose(db: Session, query: EvidenceQuery, *, expires_at: datetime) -> None:
    require_member(db, query.room_id, query.requester_id)
    if expires_at <= datetime.now(timezone.utc):
        raise ValueError("proposal expired")
    db.add(
        EvidenceProposal(
            proposal_id=query.proposal_id,
            room_id=query.room_id,
            requester_id=query.requester_id,
            scope_digest=_digest(query),
            status="pending",
            expires_at=expires_at,
        )
    )
    db.flush()


def transition(
    db: Session, query: EvidenceQuery, *, actor_id: UUID, action: str
) -> None:
    """승인과 소비 모두 동일한 제안·요청자·시간·질의에만 허용한다."""
    if action not in ("approved", "rejected", "consumed"):
        raise ValueError("invalid transition")
    consume = action == "consumed"
    require_member(db, query.room_id, actor_id, leader=not consume)
    if consume and actor_id != query.requester_id:
        raise PermissionError("wrong requester")
    values = {"status": action}
    if not consume:
        values["leader_id"] = actor_id
    leader = db.scalar(
        update(EvidenceProposal)
        .where(
            EvidenceProposal.room_id == query.room_id,
            EvidenceProposal.requester_id == query.requester_id,
            EvidenceProposal.proposal_id == query.proposal_id,
            EvidenceProposal.scope_digest == _digest(query),
            EvidenceProposal.expires_at > datetime.now(timezone.utc),
            EvidenceProposal.status == ("approved" if consume else "pending"),
        )
        .values(**values)
        .returning(EvidenceProposal.leader_id)
    )
    if leader is None:
        raise PermissionError("proposal unavailable")
    if consume:
        require_member(db, query.room_id, leader, leader=True)
