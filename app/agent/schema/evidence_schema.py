"""실서비스의 UUID와 시각은 재생기용 익명 순번과 구분한다."""

from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    model_validator,
)

from app.agent.schema.conflict_schema import GuardBasis
from app.agent.schema.realtime_agent_schema import (
    FactLinkRecord,
    FactRecord,
    SourceUtteranceRecord,
)


class EvidenceQuery(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    room_id: UUID
    requester_id: UUID
    purpose: Literal["guard", "rationale", "conflict"]
    mode: Literal["internal", "direct", "proposal"]
    cutoff: AwareDatetime
    text: str = Field(min_length=1)
    embedding: tuple[float, ...] = ()
    utterance_id: UUID | None = None
    topic_context: tuple[UUID, ...] = ()
    proposal_id: UUID | None = None
    history: bool = False
    memory_seq: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_scope(self):
        if (self.mode == "internal") != (self.purpose == "guard") or (
            self.history and self.mode == "internal"
        ):
            raise ValueError("internal retrieval is for current guard checks only")
        if (self.mode == "proposal") != (self.proposal_id is not None):
            raise ValueError("proposal requires a distinct identifier")
        if not self.text.strip() or self.cutoff > datetime.now(timezone.utc):
            raise ValueError("invalid question or cutoff")
        return self

    @classmethod
    def from_state(cls, state, purpose):
        text = state.get("command_text") or state["normalized_text"]
        return cls(
            room_id=state["room_id"],
            requester_id=state["user_id"],
            purpose=purpose,
            mode="internal" if purpose == "guard" else "direct",
            text=text,
            embedding=state["embedding"],
            topic_context=(state["topic_id"],),
            utterance_id=state["utterance_id"],
            cutoff=state.get("created_at") or datetime.now(timezone.utc),
            history=purpose != "guard"
            and any(
                w in text for w in ("이전", "과거", "변경 전", "예전", "번복", "원래")
            ),
        )


class Candidate(BaseModel):
    kind: Literal["fact", "utterance"]
    id: UUID
    text: str
    topic_id: UUID | None
    score: float = 0.0
    similarity: float | None = None


class RawSource(BaseModel):
    utterance_id: UUID
    original_text: str
    user_id: UUID
    created_at: datetime
    status: str | None = None


class SourceCheck(BaseModel):
    source: SourceUtteranceRecord
    relation: Literal["support", "oppose", "neutral"]
    verified: bool


class CitationChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_ids: list[UUID]
    fact_ids: list[UUID]
    sufficient: StrictBool
    confirmed_pairs: list[tuple[UUID, UUID]] = Field(default_factory=list)


class EvidenceBundle(BaseModel):
    guard_bases: list[GuardBasis] = Field(default_factory=list, exclude=True)
    candidates: list[Candidate] = Field(default_factory=list)
    facts: list[FactRecord] = Field(default_factory=list)
    links: list[FactLinkRecord] = Field(default_factory=list)
    checks: list[SourceCheck] = Field(default_factory=list)
    raw: list[RawSource] = Field(default_factory=list)
    cited_ids: list[UUID] = Field(default_factory=list)
    recipient_id: UUID | None = None
