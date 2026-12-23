"""자동 경고 전용 작업자. AGENT_GUIDE와 기존 개인별 소켓 전송을 재사용한다."""

import asyncio
from datetime import UTC, datetime

from app.agent.schema.realtime_agent_schema import FactRecord
from app.core.logger import get_logger
from app.db.session import SessionLocal
from app.model import AgentAlert, DesignFact, Utterance
from app.repository import intervention_repository as queue
from app.service.agent.realtime_agent_result_service import RealtimeAgentResultService
from app.service.websocket.connection_manager import room_ws_manager

logger = get_logger(__name__)


def build(db, job, alert, count):
    fact = db.get(DesignFact, job.fact_id)
    trigger = db.get(Utterance, job.utterance_id)
    kind = "DECISION_CONFLICT" if job.kind == "DECISION" else "CONSTRAINT_VIOLATION"
    if not alert:
        alert = AgentAlert(
            agent_alert_id=job.id,
            room_id=job.room_id,
            topic_id=fact.topic_id,
            related_fact_id=job.fact_id,
            triggering_utterance_id=job.utterance_id,
            alert_type=kind,
            message=f"기존 기준과 충돌하는 발화 {count}건을 확인해 주세요.",
        )
        db.add(alert)
    evidence = RealtimeAgentResultService._evidence(
        current_utterance={
            "text": trigger.original_text,
            "user_id": str(job.user_id),
            "created_at": trigger.created_at.isoformat(),
        },
        facts=[FactRecord.model_validate(fact, from_attributes=True)],
        memories=[],
        utterances=[],
    )
    return RealtimeAgentResultService._guide_event(
        room_id=job.room_id,
        user_id=job.user_id,
        guide_id=job.id,
        guide_type=kind,
        message=alert.message,
        evidence=evidence,
    )


async def deliver_one(factory=SessionLocal, manager=room_ws_manager, now=None):
    item = await asyncio.to_thread(
        queue.claim, factory, now or datetime.now(UTC), build
    )
    if not item:
        return item is False
    uid, attempt, room, user, event = item
    success = False
    try:
        success = await asyncio.wait_for(
            manager.send_to_user(room, user, event), timeout=2
        )
    except (TimeoutError, OSError, RuntimeError):
        logger.warning("intervention delivery failed for %s", uid)
    await asyncio.to_thread(
        queue.finish, factory, uid, attempt, success, now or datetime.now(UTC)
    )
    return True


async def run_worker():
    while True:
        try:
            if await deliver_one():
                continue
        except Exception:
            logger.exception("intervention worker failed")
        await asyncio.sleep(0.25)
