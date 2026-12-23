"""DB나 소켓에 의존하지 않는 알림 시점 결정."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from app.agent.schema.conflict_schema import ConflictCandidate


@dataclass(frozen=True)
class Context:
    resolved: bool = False
    recent: bool = False
    pending: bool = False
    busy: bool = False
    off_topic: bool = False
    threshold: float = 0.8


@dataclass(frozen=True)
class Decision:
    action: Literal["immediate", "defer", "bundle", "suppress"]
    reason: str
    due: datetime
    deadline: datetime


def decide(candidate: ConflictCandidate, context: Context, now: datetime) -> Decision:
    deadline = now + timedelta(seconds=30)
    if context.resolved or candidate.outcome != "violation" or not candidate.basis:
        return Decision("suppress", "inactive", now, deadline)
    if candidate.confidence < context.threshold:
        return Decision("suppress", "uncertain", now, deadline)
    if candidate.severity == "high":
        return Decision("immediate", "critical", now, now + timedelta(seconds=10))
    if context.pending:
        return Decision("bundle", "pending_same_fact", now, deadline)
    if context.recent:
        return Decision("suppress", "cooldown", now, deadline)
    if context.busy or context.off_topic:
        return Decision("defer", "wait_for_pause", now + timedelta(seconds=5), deadline)
    return Decision("immediate", "eligible", now, deadline)
