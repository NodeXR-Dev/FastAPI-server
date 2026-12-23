"""Local, deterministic Korean speech-act comparator for the opt-in online path."""

import re

from app.agent.schema.realtime_agent_schema import AnnotationDraft


class IntentClassifierService:
    def classify(self, text: str) -> AnnotationDraft:
        text = text.strip()
        stance = "NEUTRAL"
        if re.search(r"(반대|동의하지 않|찬성하지 않|안 돼|안돼|무리야)", text):
            move, stance = "DISAGREE", "AGAINST"
        elif re.search(
            r"(확정할까|할까요|맞나요|인가요|어때|왜|무엇|어떻게|[?]$)", text
        ):
            move = "ASK"
        elif re.search(r"(동의해|찬성|좋습니다|좋아요|좋아$)", text):
            move, stance = "AGREE", "FOR"
        elif re.search(
            r"(확정|결정했|발주|제작해|진행해|주문해|만들어|으로 할게|로 할게)", text
        ):
            move = "DECIDE"
        elif re.search(
            r"(하자|보자|제안|검토|하면 좋|어떨까|바꾸|추가해|추가하죠|합시다|하죠|쓰자|넣자)",
            text,
        ):
            move = "PROPOSE"
        else:
            move = "INFORM"
        # No calibrated confidence is available for this lexical baseline.
        return AnnotationDraft(
            dialogue_move=move,
            stance=stance,
            model_version="ko-rules-v1",
            confidence=0.0,
        )

    async def __call__(self, text: str) -> AnnotationDraft:
        return self.classify(text)
