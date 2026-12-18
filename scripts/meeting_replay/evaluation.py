"""고정 회의의 실행 경로, 과제 성공, 검수된 근거를 구분해서 집계한다."""

import json
from collections import Counter
from hashlib import sha256
from math import ceil

from scripts.meeting_replay.runner import first_failure


def digest(value) -> str:
    return sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def ratio(count, total):
    return round(count / total, 5) if total else None


def classification(pairs):
    """정답에 등장한 라벨을 동일 가중한다. 미분류도 해당 라벨의 FN이다."""
    if not pairs or all(pred is None for _, pred in pairs):
        return {"n": len(pairs), "classified": 0, "macro_f1": None}
    counts = Counter(pairs)
    scores = {}
    for label in sorted({true for true, _ in pairs}):
        tp = counts[label, label]
        n = sum(y == label for y, _ in pairs)
        predicted = sum(p == label for _, p in pairs)
        scores[label] = {
            "support": n,
            "tp": tp,
            "predicted": predicted,
            "precision": ratio(tp, predicted),
            "recall": ratio(tp, n),
            "f1": ratio(2 * tp, n + predicted),
        }
    return {
        "n": len(pairs),
        "classified": sum(p is not None for _, p in pairs),
        "macro_f1": ratio(sum(s["f1"] for s in scores.values()), len(scores)),
        "classes": scores,
    }


def review_responses(responses, *, dataset, method, reviews, judge=None):
    """판정 대상과 버전을 고정한다. 예비 심사 결과를 사람 승인으로 대체하지 않는다."""
    items = []
    for i, (messages, facts) in responses.items():
        key = digest([dataset, method, i, messages, facts])
        verdict = reviews.get(key)
        if verdict is not None and type(verdict) is not bool:
            raise ValueError("expected a boolean human judgement")
        preliminary = judge(messages, facts) if judge else None
        if preliminary is not None and type(preliminary) is not bool:
            raise ValueError("invalid judge result")
        items.append({"seq": i, "id": key, "judge": preliminary, "human": verdict})
    return items


def score(rows, labels, events, reviews):
    failure = first_failure(rows, labels, events)
    # 모듈 내부의 관측값 누락과 사용자에게 보이는 과제 실패를 분리한다.
    internal = {"move", "stance", "target", "route"}
    task_labels = [
        {k: v for k, v in label.items() if k not in internal} for label in labels
    ]
    task_failure = first_failure(rows, task_labels, events)
    checks = []
    for i, label in enumerate(labels):
        obs = rows[i]["observed"] if i < len(rows) and not rows[i]["error"] else {}
        for name, expected in label.items():
            if name != "at_ms":
                checks.append(
                    (i, name, name in obs and digest(obs[name]) == digest(expected))
                )
    annotated = [(i, l) for i, l in enumerate(labels) if "move" in l]

    def pairs(name):
        return [
            (
                l[name],
                rows[i]["observed"].get(name)
                if i < len(rows) and not rows[i]["error"]
                else None,
            )
            for i, l in annotated
            if name in l
        ]

    routes = [
        (label["route"], rows[i]["observed"].get("route", []) if i < len(rows) else [])
        for i, label in enumerate(labels)
        if "route" in label
    ]
    trigger = {}
    for key in (
        "memory_guard",
        "asset_generation",
        "rationale_recall",
        "conflict_recall",
    ):
        tp = sum(key in exp and key in got for exp, got in routes)
        total = sum(key in exp for exp, _ in routes)
        sent = sum(key in got for _, got in routes)
        trigger[key] = {
            "expected": total,
            "predicted": sent,
            "tp": tp,
            "precision": ratio(tp, sent),
            "recall": ratio(tp, total),
        }

    def matched(fields):
        values = [ok for _, field, ok in checks if field in fields]
        return ratio(sum(values), len(values))

    timings = sorted(r["elapsed_ms"] for r in rows if r["kind"] == "utterance")
    errors = sum(bool(r["error"]) for r in rows)
    reviewed = [v["human"] for v in reviews if v["human"] is not None]
    judged = [v for v in reviews if v["human"] is not None and v["judge"] is not None]
    targets = pairs("target")
    db_fields = {
        "pending",
        "reflected",
        "budget",
        "graph",
        "facts",
        "sources",
        "memory_count",
        "alerts",
        "snapshots",
        "topics",
    }
    final_checks = [
        ok for i, field, ok in checks if i == len(labels) - 1 and field in db_fields
    ]
    return {
        "first_failure": failure,
        "task_failure": task_failure,
        "task_success": task_failure is None,
        "events": len(rows),
        "errors": errors,
        "error_rate": ratio(errors, len(rows)),
        "timeouts": sum(r["error"] == "TimeoutError" for r in rows),
        "utterances": len(timings),
        "p95_ms": timings[ceil(0.95 * len(timings)) - 1] if timings else None,
        "move": classification(pairs("move")),
        "stance": classification(pairs("stance")),
        "target_match": ratio(sum(a == b for a, b in targets), len(targets)),
        "trigger": trigger,
        "route_match": matched({"route"}),
        "state_match": matched(
            {
                "topics",
                "pending",
                "reflected",
                "budget",
                "graph",
                "facts",
                "sources",
                "memory_count",
                "alerts",
                "snapshots",
                "primary",
            }
        ),
        "final_match": len(rows) == len(labels)
        and not rows[-1]["error"]
        and bool(final_checks)
        and all(final_checks),
        "source_match": matched({"cited_steps"}),
        "classifier_and_guard_calls": sum(
            r["observed"].get("classifier_and_guard_calls", 0) for r in rows
        ),
        "missing_responses": sum(
            bool(l.get("guides"))
            and (i >= len(rows) or not rows[i]["observed"].get("guides"))
            for i, l in enumerate(labels)
        ),
        "responses": len(reviews),
        "reviewed": len(reviewed),
        "grounded": sum(reviewed),
        "grounded_rate": ratio(sum(reviewed), len(reviewed)),
        "judge_agreement": ratio(
            sum(v["judge"] == v["human"] for v in judged), len(judged)
        ),
        "judge_overrides": sum(v["judge"] != v["human"] for v in judged)
        if judged
        else None,
    }
