"""Unity payload에 별도의 전송 제어 필드를 추가하지 않는다."""

from app.model.enum import AlertType


def requester_only(event: dict) -> bool:
    return event.get("event_type") == "AGENT_GUIDE" and event.get("payload", {}).get(
        "guide_type"
    ) in {
        AlertType.CONFLICT_RATIONALE_RECALL.value,
        AlertType.DECISION_RATIONALE_RECALL.value,
        AlertType.CONSTRAINT_RATIONALE_RECALL.value,
    }
