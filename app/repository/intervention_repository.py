"""방별 예약 직렬화와 짧은 작업 선점. 네트워크 호출은 트랜잭션 밖에서 한다."""

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, select

from app.model import (
    AgentAlert,
    DesignFact,
    MemoryEvent,
    Room,
    RoomMember,
    TopicObservation,
    Utterance,
)
from app.model.intervention import Intervention as Job
from app.service.agent.intervention_policy_service import Context, decide


def permitted(db, room, user):
    return (
        db.scalar(
            select(RoomMember.room_member_id)
            .join(Room)
            .where(
                RoomMember.room_id == room,
                RoomMember.user_id == user,
                RoomMember.state == "JOINED",
                Room.is_active.is_(True),
            )
        )
        is not None
    )


def schedule(factory, room, user, utterance, candidates, now, threshold=0.8):
    with factory.begin() as db:
        db.scalar(select(Room).where(Room.room_id == room).with_for_update())
        if not permitted(db, room, user):
            return
        trigger = db.get(Utterance, utterance)
        if not trigger or (trigger.room_id, trigger.user_id) != (room, user):
            return
        active = db.scalar(
            select(TopicObservation.active_id)
            .where(TopicObservation.room_id == room)
            .order_by(TopicObservation.seq.desc())
            .limit(1)
        )
        count = db.scalar(
            select(func.count())
            .select_from(Utterance)
            .where(
                Utterance.room_id == room,
                Utterance.created_at >= now - timedelta(seconds=5),
            )
        )
        for candidate in candidates:
            basis = candidate.basis
            if not basis or basis.room_id != room or candidate.outcome != "violation":
                continue
            same = select(Job).where(
                Job.room_id == room,
                Job.user_id == user,
                Job.fact_id == basis.fact_id,
                Job.version == basis.version,
                Job.kind == basis.kind,
            )
            if db.scalar(same.where(Job.utterance_id == utterance)):
                continue
            pending = db.scalar(
                same.where(Job.state == "waiting", Job.deadline > now).with_for_update()
            )
            recent = db.scalar(
                same.where(
                    Job.state == "sent", Job.sent >= now - timedelta(seconds=30)
                ).limit(1)
            )
            ctx = Context(
                pending=pending is not None,
                recent=recent is not None,
                busy=count >= 4,
                off_topic=active is not None and active != basis.topic_id,
                threshold=threshold,
            )
            decision = decide(candidate, ctx, now)
            grouped = decision.action == "bundle" and pending is not None
            uid = uuid4()
            db.add(
                Job(
                    id=uid,
                    room_id=room,
                    user_id=user,
                    utterance_id=utterance,
                    fact_id=basis.fact_id,
                    version=basis.version,
                    kind=basis.kind,
                    action=decision.action,
                    reason=decision.reason,
                    due=pending.due if grouped else decision.due,
                    deadline=pending.deadline if grouped else decision.deadline,
                    guide_id=pending.guide_id if grouped else uid,
                    created=now,
                    attempts=[],
                    feedback=[],
                    state="suppressed"
                    if decision.action == "suppress"
                    else "bundled"
                    if grouped
                    else "waiting",
                )
            )
            db.flush()


def valid(db, job):
    if not permitted(db, job.room_id, job.user_id):
        return False
    fact = db.get(DesignFact, job.fact_id)
    source = db.get(Utterance, job.utterance_id)
    if (
        not fact
        or not source
        or source.room_id != job.room_id
        or source.user_id != job.user_id
        or source.state == "SKIP"
    ):
        return False
    if (
        fact.room_id != job.room_id
        or fact.fact_type != job.kind
        or fact.status not in ("ACTIVE", "CONFIRMED")
    ):
        return False
    if job.kind == "DECISION" and fact.status != "CONFIRMED":
        return False
    return (
        db.scalar(
            select(MemoryEvent.event_id)
            .where(
                MemoryEvent.room_id == job.room_id,
                MemoryEvent.fact_id == job.fact_id,
                MemoryEvent.version == job.version,
                MemoryEvent.until.is_(None),
                MemoryEvent.action.in_(["approve", "batch"]),
                MemoryEvent.status == fact.status,
            )
            .limit(1)
        )
        is not None
    )


def claim(factory, now, build):
    with factory.begin() as db:
        job = db.scalar(
            select(Job)
            .where(Job.state.in_(["waiting", "sending"]), Job.due <= now)
            .order_by(Job.due, Job.created)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if job is None:
            return None
        group = [
            job,
            *db.scalars(
                select(Job)
                .where(Job.guide_id == job.id, Job.state == "bundled")
                .with_for_update()
            ),
        ]
        alert = db.get(AgentAlert, job.id)
        if now > job.deadline or (alert and alert.status in ("DISMISSED", "RESOLVED")):
            for item in group:
                item.state = "expired" if now > job.deadline else "cancelled"
            return False
        live = []
        for item in group:
            if valid(db, item):
                live.append(item)
            else:
                item.state = "cancelled"
        if not live:
            return False
        chosen = live[0]
        if chosen.id != job.id:
            for item in live:
                item.guide_id = chosen.id
            job = chosen
            alert = db.get(AgentAlert, job.id)
        event = build(db, job, alert, len(live))
        job.state = "sending"
        job.due = now + timedelta(seconds=4)
        job.attempts = [*job.attempts, {"at": now.isoformat(), "status": "started"}]
        return job.id, len(job.attempts), job.room_id, job.user_id, event


def finish(factory, uid, attempt, success, now):
    with factory.begin() as db:
        job = db.get(Job, uid, with_for_update=True)
        if job.state != "sending" or len(job.attempts) != attempt:
            return
        job.attempts = [
            *job.attempts[:-1],
            dict(job.attempts[-1], status="sent" if success else "failed"),
        ]
        job.state = "sent" if success else "waiting"
        if success:
            job.sent = now
            for item in db.scalars(
                select(Job)
                .where(Job.guide_id == uid, Job.state == "bundled")
                .with_for_update()
            ):
                item.sent = now
                item.state = "sent"
        else:
            job.due = now + timedelta(seconds=1)


def feedback(factory, guide_id, room, user, action, now):
    if action not in {"acknowledge", "dismiss", "useful", "unhelpful", "resolve"}:
        raise ValueError("invalid feedback")
    with factory.begin() as db:
        job = db.get(Job, guide_id, with_for_update=True)
        if (
            not job
            or (job.room_id, job.user_id) != (room, user)
            or not permitted(db, room, user)
        ):
            raise PermissionError
        job.feedback = [*job.feedback, {"action": action, "at": now.isoformat()}]
        if action == "resolve" and job.state == "waiting":
            job.state = "cancelled"
            for item in db.scalars(
                select(Job).where(Job.guide_id == guide_id, Job.state == "bundled")
            ):
                item.state = "cancelled"
