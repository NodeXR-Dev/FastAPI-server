import asyncio
import json
import os
from copy import deepcopy
from pathlib import Path

import pytest

from scripts.meeting_replay.runner import Event, first_failure
from scripts.meeting_replay.suite import DATA, run_suite

pytestmark = pytest.mark.skipif(
    os.getenv("NODEXR_CI_POSTGRES") != "1", reason="requires test pgvector"
)


def test_comparison_and_fault_localization():
    directory = Path("artifacts/meeting-replay/suite")
    report, runs = asyncio.run(run_suite(directory))
    assert report["contracts_ok"]
    assert len(runs) == 12
    assert all(
        s["reproducible"] and s["errors"] == 0 for s in report["summary"].values()
    )
    assert all(r["metrics"]["grounded_rate"] is None for r in runs)
    assert all(r["metrics"]["final_match"] for r in runs)
    assert len({r["dataset"] for r in runs}) == 2
    assert not any(
        "로그인" in f.read_text(encoding="utf-8") for f in directory.glob("*.json")
    )
    assert all(
        r["metrics"]["task_success"] for r in runs if r["scenario"] == "software"
    )
    for run in runs:
        if run["scenario"] == "budget":
            approval = run["search_contract"]
            assert approval["error"] is None
            assert [r["observed"]["searches"] for r in approval["trace"]] == [
                0,
                0,
                0,
                0,
                0,
                1,
                1,
                2,
            ]
            assert approval["trace"][-1]["observed"]["recipients"] == [
                "engineer",
                "designer",
            ]
            # 검수 전 합성 목표와의 차이는 보고하되 기존 결함을 기대값으로 고정하지 않는다.
            if not run["metrics"]["task_success"]:
                assert run["metrics"]["task_failure"] == "7.retrieved_budget"
        if run["method"] == "rules":
            assert run["metrics"]["route_match"] == 1
            assert run["metrics"]["move"]["classified"] == run["metrics"]["utterances"]
    labels = json.loads((DATA / "budget.labels.json").read_bytes())
    events = [Event(**e) for e in json.loads((DATA / "budget.json").read_bytes())]
    cases = []
    for run in runs:
        if run["scenario"] != "budget" or run["method"] != "fixed":
            continue
        trace = run["trace"]
        assert first_failure(trace, labels, events) is None
        for i, key, bad in [
            (0, "kind", "part"),
            (1, "actor", "engineer"),
            (7, "seq", 8),
            (0, "topics", True),
            (2, "graph", [0]),
            (1, "pending", [False, True]),
        ]:
            injected = deepcopy(trace)
            dest = (
                injected[i]
                if key in ("kind", "actor", "seq")
                else injected[i]["observed"]
            )
            dest[key] = bad
            failure = first_failure(injected, labels, events)
            cases.append(
                {"run": run["run"], "injected": f"{i}.{key}", "first": failure}
            )
    (directory / "faults.json").write_text(
        json.dumps(cases, indent=2) + "\n", encoding="utf-8"
    )
    assert len(cases) == 18 and all(c["injected"] == c["first"] for c in cases)
    decisions = json.loads((directory / "decisions.json").read_bytes())
    assert [row["accepted"] for row in decisions] == [True, False]
    assert all(not row["failed_steps"] for row in decisions)
    assert decisions[0]["expected_warnings"] != decisions[1]["expected_warnings"]
    assert decisions[0]["warnings"][0] == []
    for row in decisions:
        assert row["checkpoints"] == [[row["expected_limit"]]] * 2
        assert row["retrieved"] == [[row["expected_limit"]]] * 2
