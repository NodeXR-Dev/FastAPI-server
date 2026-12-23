"""격리된 실제 서비스에서 동일 회의를 방법별로 재생한다."""

import csv
import json
import os
import platform
from pathlib import Path
from unittest.mock import patch

from langsmith import tracing_context

from app.core.config import settings
from scripts.meeting_replay.approval import check_approvals, decision_pair
from scripts.meeting_replay.budget import BudgetMeeting
from scripts.meeting_replay.database import FIXED_SETTINGS, isolated_sessions
from scripts.meeting_replay.evaluation import digest, ratio, review_responses, score
from scripts.meeting_replay.intent import RuleIntent
from scripts.meeting_replay.runner import Event, replay

DATA = Path(__file__).resolve().parents[2] / "tests/fixtures/meeting_replay"


class SoftwareEmbedding:
    """고정된 벡터 두 축과 짧은 응답용 축. 의미 유사도 모델 성능은 평가하지 않는다."""

    def __init__(self):
        self.previous = 0

    def embed_text(self, text):
        if "로그인" in text:
            self.previous = 1
        elif "다운로드" in text.replace(" ", ""):
            self.previous = 2
        vector = [0.0] * 768
        vector[self.previous] = 1.0
        return vector


def load_labels(name):
    labels = json.loads((DATA / f"{name}.labels.json").read_bytes())
    if name == "budget":
        # 기존 회귀 정답 파일은 보존한다. 과제 평가는 모델 분류와 경로를 각각 기록한다.
        for key, fields in json.loads(
            (DATA / "budget.intent.json").read_bytes()
        ).items():
            labels[int(key)].update(fields)
    return labels


async def measure(name, method, *, reviews, judge=None, preview=None):
    if name not in {"budget", "software"} or method not in {"fixed", "rules"}:
        raise ValueError("unsupported scenario or method")
    inputs = json.loads((DATA / f"{name}.json").read_bytes())
    events = [Event(**e) for e in inputs]
    classifier = RuleIntent() if method == "rules" else None
    config = {
        **FIXED_SETTINGS,
        "AGENT_GUARD_GATING_MODE": "annotation" if classifier else "llm",
    }
    with (
        patch.multiple(settings, **config),
        tracing_context(enabled=False),
        isolated_sessions() as sessions,
    ):
        meeting = BudgetMeeting(
            sessions,
            intent=classifier,
            embedding=SoftwareEmbedding() if name == "software" else None,
        )
        try:
            rows = await replay(events, meeting.dispatch)
            approvals = await check_approvals(meeting) if name == "budget" else None
        finally:
            await meeting.close()
    # 정답과 검수 데이터는 모든 서비스 호출이 끝난 뒤 연결한다.
    labels = load_labels(name)
    for row in rows:
        obs = row["observed"]
        if "modules" in obs:
            obs["primary"] = obs["modules"]["topic"]["primary"]
    dataset = digest([inputs, labels])
    judgments = review_responses(
        meeting.responses, dataset=dataset, method=method, reviews=reviews, judge=judge
    )
    if preview:
        for item in judgments:
            preview(item, *meeting.responses[item["seq"]])
    return {
        "search_contract": approvals,
        "scenario": name,
        "method": method,
        "dataset": dataset,
        "settings": config,
        "state_hash": digest(
            [{k: v for k, v in r.items() if k != "elapsed_ms"} for r in rows]
        ),
        "metrics": score(rows, labels, events, judgments),
        "reviews": judgments,
        "trace": rows,
    }


async def run_suite(
    directory: Path, repeats: int = 3, *, reviews=None, judge=None, preview=None
):
    if not 1 <= repeats <= 50:
        raise ValueError("repeat count must be between 1 and 50")
    directory.mkdir(parents=True, exist_ok=True)
    runs = []
    for rep in range(repeats):
        for scenario in ("budget", "software"):
            for method in ("fixed", "rules") if rep % 2 == 0 else ("rules", "fixed"):
                run = await measure(
                    scenario,
                    method,
                    reviews=reviews or {},
                    judge=judge,
                    preview=preview,
                )
                run["run"] = rep + 1
                runs.append(run)
                (directory / f"{scenario}-{method}-{rep + 1}.json").write_text(
                    json.dumps(run, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
    with patch.multiple(settings, **FIXED_SETTINGS), tracing_context(enabled=False):
        events = [
            Event(**item) for item in json.loads((DATA / "budget.json").read_bytes())
        ]
        decisions = await decision_pair(isolated_sessions, events)
    (directory / "decisions.json").write_text(
        json.dumps(decisions, indent=2) + "\n", encoding="utf-8"
    )
    from scripts.meeting_replay.barriers import dispatch_probe, race

    with tracing_context(enabled=False):
        probes = {
            "races": [
                await race(a, order) for a in ("2D", "3D") for order in (True, False)
            ],
            "dispatch": [await dispatch_probe(a) for a in ("IMAGE_2D", "MODEL_3D")],
        }
    (directory / "generation.json").write_text(
        json.dumps(probes, indent=2) + "\n", encoding="utf-8"
    )
    from scripts.meeting_replay.legacy import check_garden

    garden = await check_garden()
    (directory / "garden.json").write_text(
        json.dumps(garden, indent=2) + "\n", encoding="utf-8"
    )
    # 생성/검색 어댑터의 실패도 CLI에서 실패로 처리한다. 미구현 기능은 독립 관측값이다.
    contracts_ok = (
        all(
            not item["failed_steps"]
            and item["accepted"] == (item["decision"] == "confirm_limit")
            for item in decisions
        )
        and all(
            not any(
                (
                    item["error"],
                    item["duplicate_finals"],
                    item["late_effects"],
                    item["failed_steps"],
                )
            )
            for item in probes["races"]
        )
        and all(
            item["calls"] == 1 and not item["agent_errors"]
            for item in probes["dispatch"]
        )
        and all(
            r["search_contract"]["error"] is None
            and not any(row["error"] for row in r["search_contract"]["trace"])
            for r in runs
            if r["scenario"] == "budget"
        )
    )
    summary = {}
    for method in ("fixed", "rules"):
        selected = [r for r in runs if r["method"] == method]
        metrics = [r["metrics"] for r in selected]
        summary[method] = {
            "tasks": len(metrics),
            "successes": sum(m["task_success"] for m in metrics),
            "task_success_rate": ratio(
                sum(m["task_success"] for m in metrics), len(metrics)
            ),
            "grounded_rate": ratio(
                sum(m["grounded"] for m in metrics), sum(m["reviewed"] for m in metrics)
            ),
            "errors": sum(m["errors"] for m in metrics),
            "reproducible": all(
                len({r["state_hash"] for r in selected if r["scenario"] == name}) == 1
                for name in ("budget", "software")
            )
            if repeats > 1
            else None,
        }
    if reviews:
        ids = {review["id"] for run in runs for review in run["reviews"]}
        if not set(reviews) <= ids:
            raise ValueError("reviews refer to unknown or stale responses")
    report = {
        "experiment": "NX-E09-suite-v2",
        "split": "synthetic-dev",
        "language": "ko",
        "labels": "pending",
        "contracts_ok": contracts_ok,
        "level": "L2-fixed",
        "repetitions": repeats,
        "python": platform.python_version(),
        "commit": os.environ.get("GITHUB_SHA"),
        "external_agent_calls": 0,
        "agent_tokens": 0,
        "agent_cost_usd": 0,
        "summary": summary,
    }
    report["judge_model"] = getattr(judge, "model", None)
    report["judge_requests"] = getattr(judge, "requests", 0)
    (directory / "summary.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    with (directory / "metrics.csv").open("w", encoding="utf-8", newline="") as f:
        keys = ["scenario", "method", "run", "dataset", "state_hash"]
        fields = [k for k, v in runs[0]["metrics"].items() if not isinstance(v, dict)]
        writer = csv.DictWriter(
            f,
            fieldnames=keys + fields + ["move_macro_f1", "stance_macro_f1"],
            lineterminator="\n",
        )
        writer.writeheader()
        for run in runs:
            values = run["metrics"]
            writer.writerow(
                {
                    **{k: run[k] for k in keys},
                    **{k: values[k] for k in fields},
                    "move_macro_f1": values["move"]["macro_f1"],
                    "stance_macro_f1": values["stance"]["macro_f1"],
                }
            )
    return report, runs
