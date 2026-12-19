from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class Claim(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid", frozen=True)
    target: str = Field(min_length=1, max_length=120)
    dimension: str = Field(min_length=1, max_length=120)
    condition: str = Field(default="", max_length=200)
    value: str = Field(min_length=1, max_length=1000)
    unit: str = Field(default="", max_length=32)
    kind: Literal["DECISION", "CONSTRAINT"] = "DECISION"

    @property
    def content(self) -> str:
        condition = f" ({self.condition})" if self.condition else ""
        return f"{self.target} {self.dimension}{condition} {self.value}{self.unit}"


class MemoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    proposal_id: UUID
    event_id: UUID
    actor_id: UUID | None
    version: int
    seq: int
    until: int | None
    action: str
    status: str
    fact_id: UUID | None
    topic_id: UUID | None
    source_ids: list[UUID]
    claim: dict[str, str]
    created_at: datetime
    preferred: bool = False

    @property
    def is_decision_basis(self) -> bool:
        return self.preferred and self.status == "CONFIRMED" and self.action == "approve"
