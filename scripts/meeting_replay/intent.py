"""NX-E01 오프라인 비교용 규칙. 정답과 미래 발화를 읽지 않는다."""

import re

from app.agent.schema.realtime_agent_schema import AnnotationDraft


class RuleIntent:
    def __init__(self):
        self.previous_move = None
        self.target = None
        self.previous_seq = None
        self.seq = 0

    async def __call__(self, text: str) -> AnnotationDraft:
        move, stance = "INFORM", "NEUTRAL"
        self.target = None
        if re.fullmatch(r"(네|예|응|좋아요)[.!]*", text):
            if self.previous_move in {"ASK", "PROPOSE"}:
                move, stance = "AGREE", "FOR"
                self.target = self.previous_seq
            else:
                move = "OTHER"
        elif re.search(r"반대|아니요|안 돼요", text):
            move, stance = "DISAGREE", "AGAINST"
        elif text.endswith("?"):
            move = "ASK"
        elif re.search(r"확정|결정|변경합니다", text):
            move, stance = "DECIDE", "FOR"
        elif re.search(r"하죠|합시다|해보자|하자|쓰자|어때", text):
            move, stance = "PROPOSE", "FOR"
        self.previous_move, self.previous_seq = move, self.seq
        return AnnotationDraft(
            dialogue_move=move, stance=stance, model_version="replay-rules-1"
        )
