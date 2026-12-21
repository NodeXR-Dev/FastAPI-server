"""1시간 합성 시계의 고정 후보 비교. 실제 소켓 지연과 구분한다."""

import json
from datetime import UTC, datetime, timedelta
from statistics import quantiles
from types import SimpleNamespace

from app.service.agent.intervention_policy_service import Context, decide

# 시각(초), 사건 그룹, 중요도, 대화 중 여부
EVENTS = [
    (1, "A", False, False),
    (3, "A", False, False),
    (6, "A", True, False),
    (60, "B", False, True),
    (62, "B", False, True),
    (65, "B", False, True),
    (120, "C", False, True),
    (121, "C", False, True),
    (180, "D", True, True),
    (181, "D", False, False),
]
# 해결 시각과 평가 구간은 정책에 전달하지 않는다. 해결 이후에는 발행을 취소한다.
RESOLVED = {"B": 64}
WINDOWS = [
    ("A", 1, 2, False),
    ("A", 6, 7, True),
    ("C", 123, 130, False),
    ("D", 180, 181, True),
]


def replay(method):
    origin = datetime(2026, 1, 1, tzinfo=UTC)
    pending = {}
    sent = []
    decisions = []

    def flush(at):
        for key, (due, started, critical) in list(pending.items()):
            if due <= at:
                if RESOLVED.get(key, 3601) > due:
                    sent.append((key, due, due - started, critical))
                del pending[key]

    for sec, key, high, busy in EVENTS:
        flush(sec)
        if RESOLVED.get(key, 3601) <= sec:
            continue
        recent = any(k == key and sec - t <= 30 for k, t, _, _ in sent)
        now = origin + timedelta(seconds=sec)
        if method == "context":
            result = decide(
                SimpleNamespace(
                    outcome="violation",
                    confidence=1,
                    basis=True,
                    severity="high" if high else "normal",
                ),
                Context(busy=busy, recent=recent, pending=key in pending),
                now,
            )
            action = result.action
            if action == "defer":
                pending[key] = ((result.due - origin).total_seconds(), sec, high)
        else:
            action = "suppress" if method == "cooldown" and recent else "immediate"
        if action == "immediate":
            sent.append((key, sec, 0, high))
        decisions.append([key, sec, action])
    flush(3600)
    matched = set()
    for key, sec, _, high in sent:
        for idx, (target, start, end, critical) in enumerate(WINDOWS):
            if (
                idx not in matched
                and key == target
                and start <= sec <= end
                and critical == high
            ):
                matched.add(idx)
                break
    return {
        "decisions": decisions,
        "sent": sent,
        "unnecessary_per_hour": len(sent) - len(matched),
        "timely_f1": 2 * len(matched) / (len(sent) + len(WINDOWS)),
        "critical_recall": sum(i in matched for i, row in enumerate(WINDOWS) if row[-1])
        / sum(row[-1] for row in WINDOWS),
        "scheduled_p95_s": quantiles(
            [d for _, _, d, _ in sent], n=100, method="inclusive"
        )[94],
    }


if __name__ == "__main__":
    print(
        json.dumps(
            {k: replay(k) for k in ("immediate", "cooldown", "context")}, indent=2
        )
    )
