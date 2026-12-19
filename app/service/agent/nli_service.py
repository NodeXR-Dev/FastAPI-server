"""#79와 공용인 문장쌍 판정. 판단 정책과 출처의 신뢰 여부는 호출자가 정한다."""

from collections.abc import Callable
from functools import lru_cache
from typing import Annotated

from pydantic import BaseModel, Field, model_validator

Probability = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class NliScores(BaseModel):
    entailment: Probability
    neutral: Probability
    contradiction: Probability

    @model_validator(mode="after")
    def total(self):
        if abs(self.entailment + self.neutral + self.contradiction - 1) > 1e-4:
            raise ValueError("invalid NLI distribution")
        return self


class NliService:
    def __init__(self, predictor: Callable | None = None):
        self.predictor = predictor

    def predict_pairs(self, pairs: list[tuple[str, str]]) -> list[NliScores]:
        if not pairs:
            return []
        if self.predictor is None:
            # 모델이 없을 때 원문과 완전히 같은 문장만 인정하고 나머지는 보류한다.
            return [
                NliScores(
                    entailment=int(a.strip() == b.strip() and bool(a.strip())),
                    neutral=int(a.strip() != b.strip() or not a.strip()),
                    contradiction=0,
                )
                for a, b in pairs
            ]
        return [
            NliScores.model_validate(result)
            for _, result in zip(pairs, self.predictor(pairs), strict=True)
        ]

    @classmethod
    def local(cls, path: str) -> "NliService":
        from transformers import (
            AutoModelForSequenceClassification,
            AutoTokenizer,
            pipeline,
        )

        model = AutoModelForSequenceClassification.from_pretrained(
            path, local_files_only=True
        )
        tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True)
        classify = pipeline(
            "text-classification", model=model, tokenizer=tokenizer, device=-1
        )

        def predict(pairs):
            results = classify(
                [{"text": a, "text_pair": b} for a, b in pairs],
                top_k=None,
                truncation=True,
            )
            return [{s["label"].lower(): s["score"] for s in row} for row in results]

        return cls(predict)


@lru_cache(maxsize=1)
def get_nli_service(path: str | None = None) -> NliService:
    return NliService.local(path) if path else NliService()
