"""모듈 간 전달값의 비식별 평가 형태. ID는 회의 안에서만 유효한 순번이다."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class TopicContext(Record):
    primary: int
    related: list[int] = Field(default_factory=list)


class MemoryView(Record):
    pending: list[int]
    reflected: list[int]
    budget: list[int]


class EvidenceBundle(Record):
    retrieved: list[int]
    cited: list[int]


class ConflictCandidate(Record):
    kind: Literal["DECISION", "CONSTRAINT", "NONE"]
    violated: bool


class InterventionDecision(Record):
    guides: list[str]


class StepObservation(Record):
    room: int = Field(ge=0)
    seq: int = Field(ge=0)
    at_ms: int = Field(ge=0)
    topic: TopicContext
    memory: MemoryView
    evidence: EvidenceBundle
    guard: ConflictCandidate | None
    intervention: InterventionDecision

    @model_validator(mode="after")
    def check_scope(self):
        for ids in (self.evidence.retrieved, self.evidence.cited):
            if len(set(ids)) != len(ids) or any(i < 0 or i > self.seq for i in ids):
                raise ValueError("duplicate or future source")
        if not set(self.evidence.cited) <= set(self.evidence.retrieved):
            raise ValueError("unretrieved citation")
        if set(self.memory.pending) & set(self.memory.reflected):
            raise ValueError("inconsistent reflection")
        if self.topic.primary in self.topic.related:
            raise ValueError("duplicate primary topic")
        return self
