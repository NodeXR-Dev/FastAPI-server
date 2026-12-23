"""판정 당시의 근거를 보존한다. 수신자와 발행 상태는 정책 계층이 정한다."""

from typing import Literal
from uuid import UUID
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class GuardBasis(BaseModel):
    model_config = ConfigDict(frozen=True)
    room_id: UUID
    topic_id: UUID | None
    fact_id: UUID
    source_ids: tuple[UUID, ...]
    version: int
    recorded_at: AwareDatetime
    kind: Literal["DECISION", "CONSTRAINT"]
    status: str
    action: str
    target: str
    dimension: str
    condition: str = ""
    value: str
    unit: str = ""


class ConflictCandidate(BaseModel):
    model_config = ConfigDict(frozen=True)
    basis: GuardBasis | None
    judged_at: AwareDatetime
    outcome: Literal["violation", "clear", "abstain", "no_evidence"]
    severity: Literal["high", "normal"] = "normal"
    confidence: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)
    reason: str
    method: str = "rule"
