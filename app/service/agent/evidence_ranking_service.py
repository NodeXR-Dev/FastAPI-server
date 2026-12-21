"""서로 다른 점수 척도를 섞지 않고 각 목록에서의 순위를 결합한다."""

import math
from collections.abc import Callable, Sequence

from app.agent.schema.evidence_schema import Candidate


class EvidenceRankingService:
    def __init__(
        self,
        *,
        lexical_weight: float = 1.0,
        vector_weight: float = 1.0,
        reranker: Callable[[str, list[str]], Sequence[float]] | None = None,
        minimum: float = 0.0,
    ):
        if not all(
            math.isfinite(w) and w >= 0
            for w in (lexical_weight, vector_weight, minimum)
        ):
            raise ValueError("invalid rank parameters")
        self.weights = (lexical_weight, vector_weight)
        self.reranker = reranker
        self.minimum = minimum

    def rank(
        self,
        text: str,
        lexical: list[Candidate],
        vector: list[Candidate],
        *,
        top_k: int,
    ) -> list[Candidate]:
        items = {}
        for weight, group in zip(self.weights, (lexical, vector)):
            if not weight:
                continue
            seen = set()
            for item in group:
                key = (item.kind, item.id)
                if key in seen:
                    continue
                seen.add(key)
                row = items.setdefault(key, item.model_copy(update={"score": 0.0}))
                row.score += weight / (60 + len(seen))
                if item.similarity is not None:
                    row.similarity = item.similarity
        ordered = sorted(items.values(), key=lambda r: (-r.score, r.kind, r.id))
        if self.reranker and ordered:
            scores = self.reranker(text, [row.text for row in ordered])
            for row, score in zip(ordered, scores, strict=True):
                if not math.isfinite(score):
                    raise ValueError("non-finite rerank score")
                row.score = float(score)
            ordered.sort(key=lambda r: -r.score)
        return [r for r in ordered if r.score >= self.minimum][:top_k]
