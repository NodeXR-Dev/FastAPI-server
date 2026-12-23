"""유효한 근거와 실행 의도가 있을 때만 판정한다."""

import asyncio
import operator
import re
from decimal import Decimal

from app.agent.schema.conflict_schema import ConflictCandidate, GuardBasis
from app.agent.schema.realtime_agent_schema import GuardResult

UNITS = {
    "g": ("mass", 1),
    "kg": ("mass", 1000),
    "mm": ("length", 1),
    "cm": ("length", 10),
    "m": ("length", 1000),
    "원": ("cost", 1),
    "만원": ("cost", 10000),
}
QUANTITY = re.compile(
    r"(?<![\d.,+\-])((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(만원|원|kg|g|mm|cm|m)(?![a-zA-Z])",
    re.IGNORECASE,
)
LIMITS = {
    "미만": operator.lt,
    "이하": operator.le,
    "이상": operator.ge,
    "초과": operator.gt,
    "동일": operator.eq,
}
TENTATIVE = re.compile(
    r"검토|대안|제안|반려|취소|인용|라던|예전|지난|승인 요청|어때|말고|말자|하지 않|안 돼|안돼|금지|말아|말라고|하지 마|안 하|부정|안 쓰|였|했었|다면|[?？“”\"]"
)
EXECUTE = re.compile(
    r"제작|발주|주문|결정|확정|사용하|구매|채택|만들|진행하|적용하|바꾸자|설치하|선택하"
)


def quantity(text):
    matches = QUANTITY.findall(text)
    if len(matches) != 1 or re.search(
        r"[~∼]|\d\s*[-–]\s*\d|\d\s*만\s*\d|\d\s*천", text
    ):
        return None
    raw, unit = matches[0]
    family, scale = UNITS[unit.lower()]
    return family, Decimal(raw.replace(",", "")) * scale


def compare_constraints(limit, proposed, comparison):
    """True는 위반, False는 충족, None은 불명확함을 뜻한다."""
    a, b = quantity(limit), quantity(proposed)
    if not a or not b or a[0] != b[0] or comparison not in LIMITS:
        return None
    return not LIMITS[comparison](b[1], a[1])


def select_applicable_facts(query, bases):
    return [
        b
        for b in bases
        if b.room_id == query.room_id
        and b.recorded_at <= query.cutoff
        and b.source_ids
        and query.utterance_id not in b.source_ids
        and b.topic_id in query.topic_context
        and (
            (b.status == "CONFIRMED" and b.action == "approve")
            or (b.kind == "CONSTRAINT" and b.status == "ACTIVE" and b.action == "batch")
        )
    ]


def matches_scope(b, text, budgets):
    if not b.target or not b.dimension or (b.condition and b.condition not in text):
        return False
    # 한 주제에 제작 예산이 하나이고 단가를 명시해 채택한 경우에만 주어 생략 허용.
    if b.dimension in ("제작 예산", "예산") and "원짜리" in text:
        implicit = re.match(
            r"^(?:그럼 |그러면 |이제 )?[0-9.,]+\s*만?원짜리", text.strip()
        )
        # 금액 바로 뒤에 주문 동사가 붙고 다른 대상이 없을 때만 담화 부사를 허용한다.
        order = re.fullmatch(
            r"(?:(?:그냥|바로|일단|우선)\s+)?[0-9.,]+\s*만?원짜리로\s*"
            r"(?:주문|발주)(?:하죠|하자|하세요|해요|할게요|하겠습니다|해 주세요)[.!]?",
            text.strip(),
        )
        return (
            budgets == 1
            and (b.target in text or bool(implicit) or bool(order))
            and not re.search("다른|별도|추가|배송|할인|개당|각각|포함|제외", text)
        )
    return b.target in text and b.dimension in text


class ConflictJudgementService:
    def __init__(self, nli, chain, timeout):
        self.nli, self.chain, self.timeout = nli, chain, timeout

    async def judge(self, query, bases: list[GuardBasis]):
        eligible = select_applicable_facts(query, bases)
        if not eligible:
            return [
                ConflictCandidate(
                    basis=None,
                    judged_at=query.cutoff,
                    outcome="no_evidence",
                    reason="유효한 근거 없음",
                )
            ]
        budgets = sum(b.dimension in ("제작 예산", "예산") for b in eligible)
        return await asyncio.gather(*(self._one(query, b, budgets) for b in eligible))

    async def _one(self, query, b, budgets):
        text = query.text
        limit = b.value + b.unit

        def result(outcome, reason, confidence=0, method="rule"):
            return ConflictCandidate(
                basis=b,
                judged_at=query.cutoff,
                outcome=outcome,
                reason=reason,
                confidence=confidence,
                method=method,
                severity="high"
                if outcome == "violation" and b.kind == "CONSTRAINT"
                else "normal",
            )

        if TENTATIVE.search(text) or not EXECUTE.search(text):
            return result("abstain", "실행 지시 불명확")
        if not matches_scope(b, text, budgets):
            return result("abstain", "대상, 속성 또는 조건 불명확")
        if re.search(r"\d", limit + text):
            bounds = re.findall("이하|미만|이상|초과", limit)
            op = bounds[0] if len(bounds) == 1 else None
            if not bounds and b.kind == "DECISION":
                op = "동일"
            if (
                not bounds
                and b.kind == "CONSTRAINT"
                and b.dimension in ("제작 예산", "예산")
            ):
                op = "이하"
            violation = compare_constraints(limit, text, op)
            if violation is None or re.search("이상|이하|미만|초과|최대|최소", text):
                return result("abstain", "수량, 단위 또는 비교 기준 불명확")
            if violation:
                return result(
                    "violation",
                    f"{b.target} {b.dimension} 기준({limit})과 실행 지시가 충돌합니다.",
                    1,
                )
            return result("clear", "수량 기준 충족", 1)
        fact = f"{b.target} {b.dimension} {b.condition} {limit}"
        try:
            async with asyncio.timeout(self.timeout):
                (score,) = await asyncio.to_thread(
                    self.nli.predict_pairs, [(fact, text)]
                )
                if score.entailment >= 0.9:
                    return result("clear", "기존 결정과 일치", score.entailment, "nli")
                answer = GuardResult.model_validate(
                    await self.chain.ainvoke(
                        {
                            "normalized_text": text,
                            "facts_context": f"- id={b.fact_id}; type={b.kind}; status={b.status}; content={fact}",
                        }
                    )
                )
                if (
                    answer.related_fact_ids != [b.fact_id]
                    or answer.violation_type != b.kind
                    or not answer.violated
                    or answer.confidence < 0.8
                ):
                    return result("abstain", "판정 또는 근거 불일치", method="llm")
                return result(
                    "violation",
                    f"{b.target} {b.dimension}의 기존 기준({limit})을 확인해 주세요.",
                    answer.confidence,
                    "llm",
                )
        except Exception:  # noqa: BLE001 - 모델 장애는 위반 판정으로 전환하지 않는다.
            return result("abstain", "판정 실패 또는 시간 초과", method="model")
