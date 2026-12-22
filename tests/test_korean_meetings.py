import csv
import itertools
import json
from pathlib import Path

import pytest

from scripts.bench_korean_retrieval import (
    load_split,
    metrics,
    retrieve,
    validate_sources,
)
from scripts.korean_meetings import DATA, meeting
from scripts.review_korean_retrieval import export, finalize, source_rows


def test_scenarios_replay_exactly_without_labels_in_input():
    with (DATA / "briefs.tsv").open(encoding="utf8") as f:
        briefs = list(csv.reader(f, delimiter="\t"))[1:]
    assert len({b[1] for b in briefs}) == len(briefs) == 40
    meetings = [*source_rows("dev"), *source_rows("test")]
    assert len(meetings) == 40
    for index, (raw, labels) in enumerate(meetings):
        assert meeting(index, briefs[index]) == (raw, labels)
        assert set(raw) == {"id", "turns"}
        assert raw["id"].startswith("dev-" if index < 20 else "test-")
        turns = raw["turns"]
        assert 50 <= len(turns) <= 100
        assert [t["id"] for t in turns] == list(range(1, len(turns) + 1))
        assert all(set(t) == {"id", "ms", "speaker", "text"} for t in turns)
        assert all(t["ms"] < u["ms"] for t, u in itertools.pairwise(turns))
        assert labels["review"] == "pending"
        assert len(labels["topics_moves"]) == len(turns)
        assert len(labels["queries"]) == 6
        assert sum(not ids for _, ids in labels["queries"]) == 1
        for n, ids in labels["queries"]:
            validate_sources(n, ids, len(turns))
        for n, source, _, _ in labels["guard"]:
            assert 0 < source < n <= len(turns)
        assert all(
            0 < x <= len(turns) and 0 < y <= len(turns)
            for x, y, _ in labels["relations"]
        )


@pytest.mark.parametrize("ids", [[0], [3], [4], [1, 1], [True], ["1"]])
def test_invalid_ids(ids):
    with pytest.raises(ValueError):
        validate_sources(3, ids, 5)


def test_no_future_or_query_in_bm25_passages():
    turns = [{"text": t} for t in ["첫째", "둘째", "질문", "미래"]]

    def scores(passages, q):
        assert q == ["질문"]
        assert len(passages) == 2
        assert all(set(p) <= {"첫째", "둘째"} for p in passages)
        return [1, 0]

    results = retrieve(turns, 3, str.split, scores, None, None)
    assert all(order == [1] for order in results.values())


def test_holdout_cannot_run_with_draft():
    with pytest.raises(ValueError, match="human review"):
        load_split("test")
    with pytest.raises(ValueError, match="pending review"):
        load_split("test", DATA / "test.drafts.jsonl")


def test_review_roundtrip_and_stale_or_incomplete_rows(tmp_path):
    sheet = tmp_path / "review.csv"
    out = tmp_path / "checked.jsonl"
    export("dev", sheet)
    with pytest.raises(ValueError, match="unfinished"):
        finalize("dev", sheet, out, "test")
    assert not out.exists()
    with sheet.open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        row["검수"] = "승인"

    def write():
        with sheet.open("w", encoding="utf8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)

    rows[0].update(검수="수정", 최종번호="없음", 메모="단위 테스트")
    write()
    finalize("dev", sheet, out, "test")
    _, reviews = load_split("dev", out)
    assert reviews[0]["queries"][0][1] == []
    assert "guard" not in reviews[0]
    rows[0]["입력해시"] = "stale"
    write()
    with pytest.raises(ValueError, match="stale"):
        finalize("dev", sheet, tmp_path / "new.jsonl", "test")


def test_saved_dev_report_has_expected_denominators_and_recomputable_scores():
    report = json.loads(
        (
            Path(__file__).parents[1] / "docs/results/nx-korean-retrieval-dev.json"
        ).read_text()
    )
    _, labels = load_split()
    gold = {(row["id"], n): ids for row in labels for n, ids in row["queries"]}
    assert report["answerable"] == sum(bool(ids) for ids in gold.values()) == 100
    for rows in report["rows"].values():
        assert len(rows) == len(gold) == 120
        assert {(r["room"], r["question"]) for r in rows} == set(gold)
        for result in rows:
            n = result["question"]
            validate_sources(n, result["top5"], n)
            expected = metrics(result["top5"], gold[(result["room"], n)])
            assert all(result[k] == v for k, v in expected.items())
