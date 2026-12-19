from scripts.meeting_replay.memory import first_amount, percentile, score


def test_nearest_rank_and_raw_amount_ambiguity():
    assert percentile([], 0.95) is None
    assert percentile(list(range(1, 21)), 0.95) == 19
    assert first_amount("기존 10만원을 12만원으로") == 100000
    assert first_amount("예산을 논의한다") is None


def test_missing_failed_and_wrong_source_are_not_hits():
    labels = {"decisions": [[1000, 10000, 1]], "violations": [2000], "tentative": [], "safe": []}
    rows = [
        {
            "kind": "approval",
            "at_ms": 1000,
            "error": None,
            "observed": {"current": [(10000, 2)], "read_ms": 2, "oldest_s": 0},
        },
        {"kind": "utterance", "at_ms": 2000, "error": "TimeoutError", "observed": {}},
    ]
    metrics = score(rows, labels)
    assert metrics["hits"] == metrics["sources"] == 0
    assert metrics["checks"] == 2 and metrics["errors"] == metrics["misses"] == 1
    assert metrics["current_unseen"] == metrics["durable_unseen"] == 1
